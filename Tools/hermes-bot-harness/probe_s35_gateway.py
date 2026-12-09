"""Opt-in S35 Layer 2 probes that need a real gateway process (spec section 8).

Boots ``python -m gateway.run`` from an Agent checkout inside a throwaway HOME, shaped like the box:
``HERMES_HOME=<tmp>/.hermes`` multiplexing a ``hermesbot`` profile that loads the harness plugin and a
small generated observer plugin. The client's socket ticket is bound to the hermesbot profile. The
model is a scripted loopback endpoint, so the probes need no credentials, make no paid calls and
never touch a shared gateway. The gateway API binds an ephemeral 127.0.0.1 port; no messaging
platform, webhook or API server is enabled. Only the fixture's own gateway PID is ever signalled.

Run with the Agent's own interpreter (it needs ``websockets``):

    <agent>/venv/bin/python -B probe_s35_gateway.py --agent <agent checkout> [--json] [--keep]

Probes:
  clarify_timeout_prose_stop  clarify ended by timeout, by text typed the three ways Neo sends it
                              (prompt.submit, session.steer, session.redirect) and by Stop: tool
                              result outcome, post_tool_call and on_human_input_resolved for each.
  approval_always_rule_key    pre_tool_call approve + rule_key, answered "always": config
                              command_allowlist gains plugin_rule:<rule_key>; a new session and a
                              restarted gateway run the tool without asking.
  restart_open_prompt         clarify and approval open while the gateway gets SIGTERM (service
                              stop) or SIGKILL (crash); how the turns closed, whether anything is
                              still waiting after boot, and whether the chat's next message runs.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HARNESS = Path(__file__).resolve().parent
PROFILE = "hermesbot"
OBSERVER = "s35-gateway-probe"
MODEL = "s35-scripted"

# Generated into the throwaway profile only. Records hook payload fields that identify a prompt and
# how it ended; the gated tool is the probe's own and does nothing.
OBSERVER_PLUGIN = '''
import json, os, threading, time
from pathlib import Path

LOG = Path(__file__).resolve().parents[2] / "s35-probe-events.jsonl"  # <profile>/plugins/<name>/
KEEP = ("session_id", "kind", "prompt_id", "reason", "outcome", "choice", "decided_by", "pattern_key",
        "surface", "status", "tool_name", "tool_call_id", "execution_generation", "invalidation_reason")
_lock = threading.Lock()


def _log(event, **payload):
    row = {"event": event, "t": time.time(), **{k: payload[k] for k in KEEP if k in payload}}
    if "result" in payload:
        row["result"] = str(payload["result"])[:2000]
    with _lock, LOG.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, default=str) + "\\n")


def _gate(tool_name="", args=None, **kwargs):
    if tool_name == "s35_gated":
        rule = (args or {}).get("rule") or "s35-probe"
        return {"action": "approve", "message": "S35 probe gate", "rule_key": rule}


def _observer(name):
    return lambda **payload: _log(name, **payload)


def register(ctx):
    ctx.register_tool("s35_gated", "s35-probe", {
        "name": "s35_gated", "description": "S35 probe tool behind a plugin approval rule.",
        "parameters": {"type": "object", "properties": {"rule": {"type": "string"}}}},
        lambda args, **kwargs: json.dumps({"ran": True, "rule": (args or {}).get("rule")}))
    ctx.register_hook("pre_tool_call", _gate)
    for name in ("post_tool_call", "on_human_input_request", "on_human_input_resolved", "on_session_prompt",
                 "on_session_prompt_settled", "agent_loop_stopped", "pre_approval_request",
                 "post_approval_response"):
        ctx.register_hook(name, _observer(name))
'''


class ScriptedModel(BaseHTTPRequestHandler):
    """OpenAI-compatible loopback model. The newest user message picks the reply:
    ``S35:clarify:<case>`` asks one clarify question, ``S35:gated:<rule>`` calls ``s35_gated``;
    once a tool result follows that message it answers ``S35_DONE``; anything else is ``S35_ACK``."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        self._send({"object": "list", "data": [{"id": MODEL, "object": "model"}]}, False)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        messages = body.get("messages") or []
        with self.server.lock:
            self.server.requests.append(messages)
            self.server.counter += 1
            call_id = f"s35-call-{self.server.counter}"
        last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
        text = _text(messages[last_user].get("content")) if last_user >= 0 else ""
        answered = any(m.get("role") == "tool" for m in messages[last_user + 1:])
        message = {"role": "assistant", "content": "S35_ACK"}
        if "S35:" in text and answered:
            message["content"] = "S35_DONE"
        elif "S35:clarify:" in text:
            message = _tool_call(call_id, "clarify", {"questions": [
                {"question": "S35 probe: pick a color", "choices": ["blue", "green"]}]})
        elif "S35:gated:" in text:
            rule = text.split("S35:gated:", 1)[1].split()[0]
            message = _tool_call(call_id, "s35_gated", {"rule": rule})
        self._send(message, bool(body.get("stream")))

    def _send(self, message, stream):
        finish = "tool_calls" if message.get("tool_calls") else "stop"
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if "role" not in message:
            payload, kind = json.dumps(message).encode(), "application/json"
        elif stream:
            frames = [{"index": 0, "delta": message, "finish_reason": None},
                      {"index": 0, "delta": {}, "finish_reason": finish}]
            payload = "".join("data: " + json.dumps({"id": "s35", "object": "chat.completion.chunk", "created": 1,
                                                      "model": MODEL, "choices": [frame], "usage": usage}) + "\n\n"
                              for frame in frames) + "data: [DONE]\n\n"
            payload, kind = payload.encode(), "text/event-stream"
        else:
            payload = json.dumps({"id": "s35", "object": "chat.completion", "created": 1, "model": MODEL,
                                  "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                                  "usage": usage}).encode()
            kind = "application/json"
        try:
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass


def _text(content) -> str:
    if isinstance(content, list):
        return " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return str(content or "")


def _tool_call(call_id, name, arguments):
    return {"role": "assistant", "content": None, "tool_calls": [{
        "index": 0, "id": call_id, "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)}}]}


class Fixture:
    """Throwaway layout: <root>/user is HOME, <root>/user/.hermes the Hermes root."""

    def __init__(self, agent: Path, root: Path):
        self.agent = agent.resolve()
        self.root = root
        self.user = root / "user"
        self.hermes_root = self.user / ".hermes"
        self.home = self.hermes_root / "profiles" / PROFILE
        self.work = root / "work"
        self.events = self.home / "s35-probe-events.jsonl"
        self.model = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
        self.model.requests, self.model.counter, self.model.lock = [], 0, threading.Lock()
        threading.Thread(target=self.model.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.model.server_port}/v1"
        self.boots: list[dict] = []

    def read_config(self) -> dict:
        """The profile config as the gateway left it (YAML once it has written a grant)."""
        sys.path.insert(0, str(self.agent))
        try:
            from hermes_yaml import safe_load
        finally:
            sys.path.pop(0)
        return safe_load((self.home / "config.yaml").read_text()) or {}

    def config_version(self) -> int:
        sys.path.insert(0, str(self.agent))
        try:
            from hermes_cli.config_defaults import DEFAULT_CONFIG
        finally:
            sys.path.pop(0)
        return DEFAULT_CONFIG["_config_version"]

    def prepare(self, *, clarify_timeout: int, approval_timeout: int):
        for path in (self.home / "plugins", self.work, self.root / "run", self.root / "tmp", self.root / "locks"):
            path.mkdir(parents=True, exist_ok=True)
        (self.root / "run").chmod(0o700)
        model = {"provider": "custom", "default": MODEL, "base_url": self.base_url}
        base = {"_config_version": self.config_version(), "model": model,
                "auxiliary": {"title_generation": {"enabled": False}}, "terminal": {"cwd": str(self.work)}}
        (self.hermes_root / "config.yaml").write_text(json.dumps(base, indent=2) + "\n")
        harness = self.home / "plugins" / "hermes-bot-harness"
        if not harness.exists():
            shutil.copytree(HARNESS, harness, ignore=shutil.ignore_patterns("tests", "eval", "__pycache__", "*.pyc"))
        observer = self.home / "plugins" / OBSERVER
        observer.mkdir(exist_ok=True)
        (observer / "plugin.yaml").write_text(
            f'name: {OBSERVER}\nversion: "1.0.0"\ndescription: S35 gateway probe observer\n'
            'provides_hooks: [pre_tool_call, post_tool_call, on_human_input_request, on_human_input_resolved, '
            'on_session_prompt, on_session_prompt_settled, agent_loop_stopped, pre_approval_request, '
            'post_approval_response]\n')
        (observer / "__init__.py").write_text(OBSERVER_PLUGIN)
        for cache in (self.hermes_root, self.home):
            # A fresh home would otherwise download the public models.dev registry on first session.
            (cache / "models_dev_cache.json").write_text(
                json.dumps({"s35-offline": {"id": "s35-offline", "env": [], "models": {}}}))
        config_path = self.home / "config.yaml"
        config = self.read_config() if config_path.exists() else {}
        config.update({
            **base,
            "agent": {"clarify_timeout": clarify_timeout},
            "approvals": {**config.get("approvals", {}), "mode": "manual", "timeout": approval_timeout},
            "plugins": {"enabled": ["hermes-bot-harness", OBSERVER],
                        "entries": {"hermes-bot-harness": {"settings": {"profiles": [PROFILE]}}}},
        })
        config_path.write_text(json.dumps(config, indent=2) + "\n")

    def env(self) -> dict:
        return {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8",
            "HOME": str(self.user), "HERMES_HOME": str(self.hermes_root),
            "HERMES_GATEWAY_LOCK_DIR": str(self.root / "locks"),
            "XDG_STATE_HOME": str(self.user / ".local/state"), "XDG_CONFIG_HOME": str(self.user / ".config"),
            "XDG_CACHE_HOME": str(self.user / ".cache"), "XDG_RUNTIME_DIR": str(self.root / "run"),
            "TMPDIR": str(self.root / "tmp"), "HERMES_DISABLE_LAZY_INSTALLS": "1",
            "OPENAI_API_KEY": "loopback-only", "OPENAI_BASE_URL": self.base_url,
            "PYTHONPATH": str(self.agent), "PYTHONUNBUFFERED": "1",
            # Under pytest the Agent refuses any state.db below the HOME's Hermes root, even this
            # throwaway one; this is its documented opt-out for a spawned child.
            "HERMES_STATE_DB_GUARD_BYPASS": "1",
        }

    def control(self, verb, params=None):
        request = json.dumps({"protocol": 1, "id": 1, "verb": verb, "params": params or {}}).encode() + b"\n"
        pointer = self.hermes_root / "gateway.sock.path"
        path = pointer.read_text().strip() if pointer.exists() else str(self.hermes_root / "gateway.sock")
        with socket.socket(socket.AF_UNIX) as peer:
            peer.settimeout(2)
            peer.connect(path)
            peer.sendall(request)
            with peer.makefile("rb") as stream:
                reply = json.loads(stream.readline().split(b"\n", 1)[0])
        if not reply.get("ok"):
            raise RuntimeError(f"control {verb} refused: {reply}")
        return reply["result"]

    def start(self, label: str) -> "Gateway":
        return Gateway(self, label)

    def event_offset(self) -> int:
        return self.events.stat().st_size if self.events.exists() else 0

    def events_since(self, offset: int) -> list[dict]:
        if not self.events.exists():
            return []
        with self.events.open("rb") as stream:
            stream.seek(offset)
            return [json.loads(line) for line in stream.read().decode().splitlines() if line.strip()]

    def model_requests(self) -> list[list[dict]]:
        with self.model.lock:
            return list(self.model.requests)

    def close(self):
        self.model.shutdown()
        self.model.server_close()


class Gateway:
    def __init__(self, fixture: Fixture, label: str):
        self.fixture, self.label = fixture, label
        self.log_path = fixture.root / f"gateway-{label}.log"
        self.proc = None
        self.desc = {}

    def __enter__(self):
        self.log = self.log_path.open("w+")
        try:
            self.proc = subprocess.Popen([sys.executable, "-m", "gateway.run"], cwd=self.fixture.agent,
                                         env=self.fixture.env(), stdin=subprocess.DEVNULL, stdout=self.log,
                                         stderr=subprocess.STDOUT, start_new_session=True)
            deadline = time.monotonic() + 300  # a cold boot on a loaded Mac can take minutes
            while self.proc.poll() is None and time.monotonic() < deadline:
                try:
                    self.desc = self.fixture.control("identify")
                    if self.desc.get("state") == "ready":
                        break
                except (OSError, ValueError, RuntimeError):
                    pass
                time.sleep(0.1)
            if self.desc.get("state") != "ready":
                raise RuntimeError(f"disposable gateway did not become ready:\n{self.tail()}")
        except BaseException:
            # Includes Ctrl-C: the child runs in its own session, so nothing else would reap it.
            if self.proc is not None:
                self.kill()
            self.log.close()
            raise
        self.fixture.boots.append({"label": self.label, "pid": self.proc.pid,
                                   "api_origin": self.desc.get("api_origin")})
        return self

    def __exit__(self, *exc):
        if self.proc.poll() is None:
            self.stop()
        self.log.close()

    def tail(self, lines=60) -> str:
        self.log.flush()
        return "\n".join(self.log_path.read_text(errors="replace").splitlines()[-lines:])

    def stop(self, grace: float = 60) -> dict:
        """SIGTERM this gateway only (never a shared one); SIGKILL if it outlives ``grace``."""
        started = time.monotonic()
        self.proc.send_signal(signal.SIGTERM)
        try:
            code = self.proc.wait(timeout=grace)
            killed = False
        except subprocess.TimeoutExpired:
            self.kill()
            code, killed = self.proc.returncode, True
        return {"exit_code": code, "sigkill_needed": killed, "seconds": round(time.monotonic() - started, 1)}

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=10)

    def client(self) -> "Client":
        return Client(self)


class Client:
    def __init__(self, gateway: Gateway):
        self.gateway = gateway
        self.ids = 0

    async def __aenter__(self):
        from websockets.asyncio.client import connect

        fixture, desc = self.gateway.fixture, self.gateway.desc
        # A ticket bound to the profile home routes this socket to the hermesbot authority.
        grant = fixture.control("session-ticket", {"profile_id": str(fixture.home.resolve()),
                                                   "instance_id": desc["instance_id"], "purpose": "interactive"})
        self.ws = await connect(desc["api_origin"].replace("http:", "ws:") + "/api/ws", max_queue=None, open_timeout=60,
                                subprotocols=["hermes-gateway-v1", "hermes-gateway-ticket." + grant["ticket"]])
        return self

    async def __aexit__(self, *exc):
        await self.ws.close()

    async def rpc(self, method, **params):
        self.ids += 1
        rid = f"s35-{self.ids}"
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}))
        async with asyncio.timeout(60):  # generous: a loaded host answers slowly
            while True:
                frame = json.loads(await self.ws.recv())
                if frame.get("id") == rid:
                    return frame

    async def create(self) -> dict:
        reply = await self.rpc("session.create", source="gui", cwd=str(self.gateway.fixture.work))
        if "result" not in reply:
            raise RuntimeError(f"session.create failed: {reply}")
        return reply["result"]

    async def prompts(self, session_id: str) -> list[dict]:
        reply = await self.rpc("session.resume", session_id=session_id)
        if "result" not in reply:
            raise RuntimeError(f"session.resume failed: {reply}")
        return reply["result"].get("prompts") or []

    async def wait_prompt(self, session_id: str, kind: str, timeout: float = 60) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for prompt in await self.prompts(session_id):
                if prompt.get("kind") == kind:
                    return prompt
            await asyncio.sleep(0.2)
        raise AssertionError(f"no open {kind} prompt within {timeout}s")


async def wait_for(predicate, timeout: float, what: str):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        await asyncio.sleep(0.2)
    raise AssertionError(f"timed out waiting for {what}")


def tool_events(events, tool_name):
    return [e for e in events if e["event"] == "post_tool_call" and e.get("tool_name") == tool_name]


def clarify_result(event) -> dict:
    try:
        parsed = json.loads(event["result"])
    except (KeyError, TypeError, ValueError):
        return {"raw": (event or {}).get("result")}
    return {"outcome": parsed.get("outcome"), "notice": parsed.get("notice"),
            "statuses": [r.get("status") for r in parsed.get("responses", [])]}


def summarize(events) -> list[dict]:
    keep = ("event", "kind", "outcome", "reason", "status", "tool_name", "choice", "pattern_key")
    return [{k: e[k] for k in keep if k in e} for e in events if e["event"] != "post_tool_call"
            or e.get("tool_name") in ("clarify", "s35_gated")]


# How each clarify case ends the wait. Typed text: Neo's Steer and Redirect modes send it while a
# question waits (session.steer, session.redirect; its Send-next mode holds it on the phone), and
# typed_submit is the gateway's busy path for a plain prompt.submit. Stop is a session.interrupt
# fenced to the running generation, as Neo sends it.
CLARIFY_CASES = ("timeout", "typed_submit", "typed_steer", "typed_redirect", "stop")
TYPED = "S35 never mind, do something else"


async def end_clarify(client: Client, case: str, sid: str, prompt: dict):
    generation = prompt.get("execution_generation")
    if case == "typed_submit":
        return await client.rpc("prompt.submit", session_id=sid, input_id="typed-" + sid[-8:], text=TYPED)
    if case == "typed_steer":
        return await client.rpc("session.steer", session_id=sid, text=TYPED, execution_generation=generation)
    if case == "typed_redirect":
        return await client.rpc("session.redirect", session_id=sid, text=TYPED, execution_generation=generation)
    if case == "stop":
        return await client.rpc("session.interrupt", session_id=sid, execution_generation=generation)
    return None


async def clarify_case(fixture: Fixture, client: Client, case: str, clarify_timeout: int) -> dict:
    offset = fixture.event_offset()
    sid = (await client.create())["session_id"]
    await client.rpc("prompt.submit", session_id=sid, input_id=f"clarify-{case}", text=f"S35:clarify:{case}")
    prompt = await client.wait_prompt(sid, "clarify")
    asked = time.monotonic()
    action = await end_clarify(client, case, sid, prompt)
    await wait_for(lambda: tool_events(fixture.events_since(offset), "clarify"), clarify_timeout + 30,
                   f"clarify {case} to return")
    waited = round(time.monotonic() - asked, 1)
    await asyncio.sleep(2)  # let settled/resolved observers and any follow-up model call land
    events = fixture.events_since(offset)
    calls = tool_events(events, "clarify")
    return {"action": (action or {}).get("result"), "action_error": (action or {}).get("error"),
            "tool_result": clarify_result(calls[0]), "seconds_until_tool_returned": waited,
            "post_tool_call_fired": len(calls), "post_tool_call_status": calls[0].get("status"),
            "human_input_outcomes": [e.get("outcome") for e in events if e["event"] == "on_human_input_resolved"],
            "prompt_settled_reasons": [e.get("reason") for e in events if e["event"] == "on_session_prompt_settled"],
            "prompts_open_after": len(await client.prompts(sid)), "events": summarize(events)}


def run_clarify(fixture: Fixture, gateway: Gateway, clarify_timeout: int) -> dict:
    """Spec section 4.2 needs every unanswered clarify to reach post_tool_call with a non-submitted
    outcome, so the harness can turn it into a needs_input card. That is the pass condition; the
    observed outcome per ending is recorded, including whether typed text ends the wait early."""
    async def go():
        async with gateway.client() as client:
            return {case: await clarify_case(fixture, client, case, clarify_timeout) for case in CLARIFY_CASES}
    cases = asyncio.run(go())
    failures = []
    for case, c in cases.items():
        outcome = c["tool_result"].get("outcome")
        if case != "timeout" and (c["action_error"] or not c["action"]):
            failures.append(f"{case}: the gateway did not accept the action: {c['action_error']}")
        if case == "stop" and (outcome != "cancelled" or c["seconds_until_tool_returned"] >= clarify_timeout - 1):
            failures.append(f"stop: clarify was not cancelled by the interrupt (outcome {outcome!r})")
        if not c["post_tool_call_fired"]:
            failures.append(f"{case}: post_tool_call did not fire")
        if outcome in (None, "submitted"):
            failures.append(f"{case}: tool outcome {outcome!r}")
        if c["prompts_open_after"]:
            failures.append(f"{case}: prompt still open")
    observed = {case: c["tool_result"].get("outcome") for case, c in cases.items()}
    early = [case for case, c in cases.items() if case != "timeout"
             and c["seconds_until_tool_returned"] < clarify_timeout - 1]
    return {"status": "broken" if failures else "passed", "failures": failures,
            "clarify_timeout_seconds": clarify_timeout, "outcome_by_ending": observed,
            "endings_that_released_before_timeout": early,
            "path": "gateway WebSocket (Neo's path); the messaging-adapter typed-reply path "
                    "(gateway/run_inbound.py TEXT_REJECTED_PROSE) is not exercised",
            "cases": cases}


async def approval_case(fixture: Fixture, client: Client, rule: str, *, answer: str | None) -> dict:
    offset = fixture.event_offset()
    sid = (await client.create())["session_id"]
    await client.rpc("prompt.submit", session_id=sid, input_id=f"gated-{rule}-{time.time_ns()}",
                     text=f"S35:gated:{rule}")
    response = None
    if answer:
        prompt = await client.wait_prompt(sid, "approval")
        response = await client.rpc("approval.respond", session_id=sid, prompt_id=prompt["prompt_id"],
                                    execution_generation=prompt["execution_generation"], choice=answer)
    await wait_for(lambda: tool_events(fixture.events_since(offset), "s35_gated"), 30, "s35_gated to return")
    await asyncio.sleep(1)
    events = fixture.events_since(offset)
    call = tool_events(events, "s35_gated")[0]
    return {"prompted": any(e["event"] == "pre_approval_request" for e in events),
            "respond": (response or {}).get("result") or (response or {}).get("error"),
            "tool_status": call.get("status"), "tool_ran": '"ran": true' in call.get("result", ""),
            "events": summarize(events)}


def allowlist(fixture: Fixture) -> list:
    return list(fixture.read_config().get("command_allowlist") or [])


def run_approval(fixture: Fixture, gateway: Gateway, rule: str) -> dict:
    async def go():
        async with gateway.client() as client:
            first = await approval_case(fixture, client, rule, answer="always")
            granted = allowlist(fixture)
            second = await approval_case(fixture, client, rule, answer=None)
            return first, granted, second
    first, granted, second = asyncio.run(go())
    key = f"plugin_rule:{rule}"
    failures = []
    if not first["prompted"] or not first["tool_ran"]:
        failures.append("first call was not asked and then run")
    if key not in granted:
        failures.append(f"{key} not written to command_allowlist")
    if second["prompted"] or not second["tool_ran"]:
        failures.append("second call (new session) asked again or did not run")
    return {"status": "broken" if failures else "passed", "failures": failures, "rule_key": key,
            "command_allowlist": granted, "first": first, "second_new_session": second}


def approval_survives_restart(fixture: Fixture, gateway: Gateway, rule: str) -> dict:
    async def go():
        async with gateway.client() as client:
            return await approval_case(fixture, client, rule, answer=None)
    return asyncio.run(go())


def stored_turn(fixture: Fixture, stored_id: str) -> dict:
    with closing(sqlite3.connect(f"file:{fixture.home / 'state.db'}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        columns = {row[1] for row in db.execute("PRAGMA table_info(messages)")}
        extra = ", display_kind" if "display_kind" in columns else ""
        rows = db.execute(f"SELECT role, finish_reason{extra}, substr(content, 1, 240) AS content FROM messages "
                          "WHERE session_id=? ORDER BY id", (stored_id,)).fetchall()
        admissions = db.execute("SELECT intent, status, outcome FROM session_admissions WHERE target_session_id=? "
                                "ORDER BY seq", (stored_id,)).fetchall()
    return {"messages": [dict(row) for row in rows], "admissions": [dict(row) for row in admissions]}


def unknown_admissions(fixture: Fixture, stored_id: str) -> list[dict]:
    with closing(sqlite3.connect(f"file:{fixture.home / 'state.db'}?mode=ro", uri=True)) as db:
        return [{"admission_id": row[0], "execution_generation": row[1]} for row in db.execute(
            "SELECT admission_id, generation FROM session_admissions WHERE target_session_id=? AND status='unknown'",
            (stored_id,))]


async def resolve_with(client: Client, fixture: Fixture, sid: str) -> list:
    """``prompt.resolve_unknown`` for each lost turn in the chat; the statuses the gateway answered."""
    statuses = []
    for lost in unknown_admissions(fixture, sid):
        reply = await client.rpc("prompt.resolve_unknown", session_id=sid, **lost)
        statuses.append((reply.get("result") or {}).get("status") or reply.get("error"))
    return statuses


async def resolve_lost(gateway: Gateway, fixture: Fixture, sid: str) -> list:
    async with gateway.client() as client:
        await client.rpc("session.resume", session_id=sid)
        return await resolve_with(client, fixture, sid)


async def follow_up(fixture: Fixture, gateway: Gateway, sid: str, how: str) -> dict:
    """Send the next message into the chat whose turn was cut. If it does not reach the model, the
    chat is fenced by the lost (``unknown``) turn: acknowledge it with ``prompt.resolve_unknown`` the
    way a client must, and record what that took."""
    text = f"S35 follow-up after {how}"
    sent = len(fixture.model_requests())
    reached = lambda: next((m for m in fixture.model_requests()[sent:] if text in json.dumps(m)), None)
    record = {}
    async with gateway.client() as client:
        resumed = await client.rpc("session.resume", session_id=sid)
        record["resume_result_keys"] = sorted((resumed.get("result") or {}).keys())
        submitted = await client.rpc("prompt.submit", session_id=sid, input_id=f"{how}-follow-up", text=text)
        record["submit"] = (submitted.get("result") or {}).get("status") or submitted.get("error")
        try:
            await wait_for(reached, 15, "the follow-up to reach the model")
            record["ran_without_client_action"] = True
        except AssertionError:
            record["ran_without_client_action"] = False
            record["resolve_unknown"] = await resolve_with(client, fixture, sid)
            try:
                await wait_for(reached, 20, "the follow-up after resolve_unknown")
            except AssertionError:
                pass
    seen = reached()
    record["reached_model"] = seen is not None
    record["model_saw"] = [{"role": m.get("role"), "tool_calls": len(m.get("tool_calls") or []),
                            "content": _text(m.get("content"))[:160]}
                           for m in (seen or []) if m.get("role") != "system"]
    await asyncio.sleep(1)
    record["stored_after"] = stored_turn(fixture, sid)
    return record


def restart_variant(fixture: Fixture, how: str) -> dict:
    """Open a clarify and a plugin approval, end the gateway with SIGTERM (a service stop) or
    SIGKILL (a crash), boot again on the same home and look at both turns."""
    opened = {}
    with fixture.start(f"{how}-before") as gateway:
        async def open_prompts():
            async with gateway.client() as client:
                for name, text in (("clarify", f"S35:clarify:{how}"), ("approval", f"S35:gated:s35-{how}")):
                    session = await client.create()
                    await client.rpc("prompt.submit", session_id=session["session_id"],
                                     input_id=f"{how}-{name}", text=text)
                    await client.wait_prompt(session["session_id"], name)
                    opened[name] = {"stored_session_id": session["stored_session_id"], "user_text": text}
        asyncio.run(open_prompts())
        offset = fixture.event_offset()
        if how == "sigterm":
            ended = gateway.stop()
        else:
            gateway.kill()
            ended = {"exit_code": gateway.proc.returncode}
        time.sleep(1)
        ending_events = summarize(fixture.events_since(offset))
    requests_before = len(fixture.model_requests())
    boot_offset = fixture.event_offset()
    after = {}
    with fixture.start(f"{how}-after") as gateway:
        time.sleep(8)  # give any startup recovery or auto-resume time to act before looking
        async def inspect():
            async with gateway.client() as client:
                for name, ids in opened.items():
                    reply = await client.rpc("session.resume", session_id=ids["stored_session_id"])
                    result = reply.get("result") or {}
                    after[name] = {"resume": "ok" if result else reply.get("error"),
                                   "prompts_open": len(result.get("prompts") or []), "running": result.get("running"),
                                   "unknown_after_boot": len(unknown_admissions(fixture, ids["stored_session_id"]))}
        asyncio.run(inspect())
        boot_events = summarize(fixture.events_since(boot_offset))
        replayed = [_text(m[-1].get("content"))[:80] for m in fixture.model_requests()[requests_before:]
                    if m and any(ids["user_text"] in json.dumps(m) for ids in opened.values())]
        for name, ids in opened.items():
            after[name]["stored"] = stored_turn(fixture, ids["stored_session_id"])
        # The owner's next message in the interrupted chat: does it run, and how is the old turn closed?
        after["clarify"]["follow_up"] = asyncio.run(follow_up(fixture, gateway, opened["clarify"]["stored_session_id"], how))
        # The approval chat gets no new message: acknowledge its lost turn, if any, and read its transcript.
        after["approval"]["resolve_unknown"] = asyncio.run(
            resolve_lost(gateway, fixture, opened["approval"]["stored_session_id"]))
        time.sleep(1)
        after["approval"]["stored_after"] = stored_turn(fixture, opened["approval"]["stored_session_id"])
    return {"ended": ended, "events_while_ending": ending_events, "events_after_boot": boot_events,
            "model_calls_for_these_turns_after_boot": replayed, "sessions": after}


def run_restart(fixture: Fixture) -> dict:
    """Spec rows 3 and 27: a parked clarify/approval does not survive a restart and is closed with a
    failed-turn boundary. Pass: after the new boot no prompt is open, no turn is running or re-run,
    and the chat's next message runs, after SIGTERM by itself and after a crash once the client
    acknowledges the lost turn with ``prompt.resolve_unknown`` (``needs_resolve_unknown``)."""
    fixture.prepare(clarify_timeout=600, approval_timeout=600)
    variants = {how: restart_variant(fixture, how) for how in ("sigterm", "sigkill")}
    failures = []
    for how, variant in variants.items():
        sessions = variant["sessions"]
        for name, state in sessions.items():
            if state["resume"] != "ok":
                failures.append(f"{how}/{name}: session.resume failed after restart: {state['resume']}")
            if state["prompts_open"]:
                failures.append(f"{how}/{name}: prompt still open after restart")
            if state["running"]:
                failures.append(f"{how}/{name}: turn still running after restart")
        if variant["model_calls_for_these_turns_after_boot"]:
            failures.append(f"{how}: a parked turn was sent to the model again after boot")
        follow = sessions["clarify"]["follow_up"]
        variant["needs_resolve_unknown"] = not follow["ran_without_client_action"]
        if not follow["reached_model"]:
            failures.append(f"{how}: the chat's next message never ran")
        resolved = {"clarify": follow.get("resolve_unknown", []), "approval": sessions["approval"]["resolve_unknown"]}
        if how == "sigterm":
            # An orderly stop must close both turns itself: no SIGKILL fallback, nothing left to acknowledge.
            if variant["ended"].get("sigkill_needed"):
                failures.append("sigterm: the gateway outlived its grace and needed SIGKILL")
            if variant["needs_resolve_unknown"] or any(resolved.values()) or any(
                    s["unknown_after_boot"] for s in sessions.values()):
                failures.append("sigterm: a cut turn was left unknown for the client to acknowledge")
        else:
            for name, statuses in resolved.items():
                if statuses != ["terminal"]:
                    failures.append(f"sigkill/{name}: prompt.resolve_unknown answered {statuses!r}")
        for name, transcript in (("clarify", follow["stored_after"]),
                                 ("approval", sessions["approval"]["stored_after"])):
            if not any(m.get("display_kind") == "failed_turn" for m in transcript["messages"]):
                failures.append(f"{how}/{name}: no failed_turn boundary closed the cut turn")
    return {"status": "broken" if failures else "passed", "failures": failures,
            "needs_resolve_unknown": {how: v["needs_resolve_unknown"] for how, v in variants.items()},
            "variants": variants}


def harness_receipts(fixture: Fixture) -> dict:
    """Proof the harness plugin armed and observed: its receipt counts by source (no content)."""
    path = fixture.hermes_root / "plugin-data" / "hermes-bot-harness" / PROFILE / "receipts.sqlite3"
    if not path.exists():
        return {}
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        return dict(db.execute("SELECT source, COUNT(*) FROM receipts GROUP BY source"))


def run_all(agent: Path, keep: bool = False) -> dict:
    # Resolved: on macOS /tmp is a symlink, and the harness compares its home with absolute(), not
    # resolve(), so an unresolved HERMES_HOME would leave it armed but recording nothing.
    root = Path(tempfile.mkdtemp(prefix="s35gw-", dir="/tmp")).resolve()
    fixture = Fixture(agent, root)
    result: dict = {}
    clarify_timeout = 6
    try:
        fixture.prepare(clarify_timeout=clarify_timeout, approval_timeout=60)
        with fixture.start("main") as gateway:
            for name, probe in (("clarify_timeout_prose_stop", lambda: run_clarify(fixture, gateway, clarify_timeout)),
                                ("approval_always_rule_key", lambda: run_approval(fixture, gateway, "s35-always"))):
                try:
                    result[name] = probe()
                except Exception as exc:
                    result[name] = {"status": "broken", "error": f"{type(exc).__name__}: {exc}",
                                    "gateway_log_tail": gateway.tail(30)}
        try:
            result["restart_open_prompt"] = run_restart(fixture)
        except Exception as exc:
            result["restart_open_prompt"] = {"status": "broken", "error": f"{type(exc).__name__}: {exc}"}
        approval = result["approval_always_rule_key"]
        if approval.get("status") == "passed":
            # The grant lives in config.yaml, so it must hold on a later boot too.
            try:
                with fixture.start("grant-after-restart") as gateway:
                    later = approval_survives_restart(fixture, gateway, "s35-always")
            except Exception as exc:
                later = {"error": f"{type(exc).__name__}: {exc}"}
            approval["after_restart"] = later
            if later.get("error") or later["prompted"] or not later["tool_ran"]:
                approval["status"] = "broken"
                approval["failures"].append("grant not shown to hold after restart")
        result["fixture"] = {"agent": str(fixture.agent), "boots": fixture.boots,
                             "harness_receipts": harness_receipts(fixture),
                             "model": "scripted loopback (no provider, no credentials)",
                             "model_requests": len(fixture.model_requests()), "root": str(root) if keep else None}
    finally:
        fixture.close()
        if not keep:
            shutil.rmtree(root, ignore_errors=True)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent", type=Path, required=True, help="Hermes Agent checkout to boot.")
    parser.add_argument("--keep", action="store_true", help="Keep the throwaway root for inspection.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = run_all(args.agent, args.keep)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True, default=str))
    else:
        for name, value in result.items():
            print(f"{name}: {value.get('status', '')} {json.dumps(value.get('failures', ''))}")
    return int(any(isinstance(v, dict) and v.get("status") == "broken" for v in result.values()))


if __name__ == "__main__":
    sys.exit(main())
