"""hermes-bot-push: observer-only, fail-quiet, ledger read-only, no prompt text for secret kinds.

A throwaway sqlite file stands in for the profile's state.db, a local http.server for the BFF intake. No
Hermes, no network beyond loopback.
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
import threading
import time
from contextvars import ContextVar
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import ModuleType

import pytest

SECRET = "s" * 64
LEDGER_SQL = """
CREATE TABLE human_requests (
    request_id TEXT PRIMARY KEY, kind TEXT NOT NULL, profile TEXT NOT NULL DEFAULT '', bot_key TEXT,
    session_id TEXT, session_key TEXT, call_id TEXT, prompt TEXT, choices_json TEXT, state TEXT NOT NULL,
    outcome TEXT, cancel_reason TEXT, created_at REAL NOT NULL, expires_at REAL, answered_at REAL,
    answered_by_client_id TEXT, answered_by_kind TEXT, answered_by_label TEXT, answered_via TEXT,
    gateway_epoch TEXT, owner_pid INTEGER)
"""


def make_home(tmp_path, rows=()):
    home = tmp_path / "root" / "profiles" / "hermesbot"
    home.mkdir(parents=True)
    conn = sqlite3.connect(home / "state.db")
    conn.execute(LEDGER_SQL)
    for row in rows:
        full = {"profile": "hermesbot", "state": "open", "created_at": time.time(), **row}
        conn.execute(f"INSERT INTO human_requests ({','.join(full)}) VALUES ({','.join('?' * len(full))})", list(full.values()))
    conn.commit()
    conn.close()
    return home


def secret_in(tmp_path, home):
    path = home.parent.parent / "runtime" / "bff" / "push-intake-secret"
    path.parent.mkdir(parents=True)
    path.write_text(SECRET + "\n")
    return path


class Intake:
    """A fake BFF intake: records headers and bodies."""

    def __init__(self, status=200):
        self.seen = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("content-length", 0)))
                outer.seen.append({"headers": {k.lower(): v for k, v in self.headers.items()}, "body": json.loads(body)})
                self.send_response(status)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/bff/internal/push-event"

    def close(self):
        self.server.shutdown()


@pytest.fixture
def intake():
    server = Intake()
    yield server
    server.close()


def wait_for(predicate, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


# ------------------------------------------------------------------ registration and parsing

RUNNING_HOOK_NAMES = ["on_session_end", "on_stream_delta", "on_stream_end", "on_stream_start", "post_tool_call", "pre_llm_call", "pre_tool_call", "subagent_start", "subagent_stop"]


def prompt_hook_names(pkg):
    """The Agent's own approval/clarify prompt hooks, registered only where the Agent has them."""
    return ["on_session_prompt", "on_session_prompt_settled"] if pkg._session_hooks_available() else []


def test_registers_only_observer_hooks(pkg, ctx, monkeypatch):
    monkeypatch.setattr(pkg, "_note", lambda change: None)  # no sender thread in this test
    pkg.register(ctx)
    assert sorted(ctx.hooks) == sorted(["on_human_input_request", "on_human_input_resolved", "post_llm_call",
                                        *prompt_hook_names(pkg), *RUNNING_HOOK_NAMES])
    assert ctx.hooks["on_human_input_request"]() is None, "observers return nothing"
    monkeypatch.setattr(pkg, "_spawn", lambda *a: None)
    assert ctx.hooks["post_llm_call"](platform="cli", turn_id="t", assistant_response="x") is None
    for name in RUNNING_HOOK_NAMES:
        assert ctx.hooks[name](session_id="s", tool_name="terminal") is None, f"{name} returns nothing: it can never block or rewrite"


def test_the_running_hooks_can_be_switched_off(pkg, ctx, monkeypatch):
    monkeypatch.setenv("HERMES_BOT_PUSH_RUNNING", "0")
    pkg.register(ctx)
    assert sorted(ctx.hooks) == sorted(["on_human_input_request", "on_human_input_resolved", "post_llm_call",
                                        *prompt_hook_names(pkg)])


def test_a_running_hook_never_raises_even_when_the_board_breaks(pkg, monkeypatch):
    def broken():
        raise RuntimeError("boom")

    monkeypatch.setattr(pkg, "_get_board", broken)
    assert pkg._on_tool_start(session_id="s", tool_name="terminal") is None


# ------------------------------------------------------------------ the running board (S25)

def test_board_a_turn_with_its_current_tool(core):
    board = core.RunningBoard()
    board.turn_started("s1", 1000.0)
    board.turn_started("s1", 1500.0)  # seen again in the same turn: the start does not move
    board.tool_started("s1", "terminal")
    assert board.rows(1600.0) == [{"kind": "turn", "startedAt": 1000, "tool": "terminal", "phase": "thinking", "since": 1000}]
    board.tool_finished("s1")
    assert board.rows(1600.0) == [{"kind": "turn", "startedAt": 1000, "phase": "thinking", "since": 1000}]
    board.tool_started("s1", "rm -rf /; echo")  # never a raw argument-looking name
    assert board.rows(1600.0) == [{"kind": "turn", "startedAt": 1000, "phase": "thinking", "since": 1000}]
    board.turn_ended("s1")
    assert board.rows(1600.0) == []


def test_board_phase_is_the_one_state_model(core):
    """turn started -> thinking, first text delta -> speaking, gaps inside the stale window keep it, stream end or a
    tool -> thinking, a stalled stream steps down by itself, turn end -> no row (idle)."""
    board = core.RunningBoard()
    board.turn_started("s1", 1000.0)
    assert board.rows(1000.5)[0]["phase"] == "thinking"
    assert board.text_delta("s1", 1001.0) is True  # the edge: wake the sender
    assert board.text_delta("s1", 1002.0) is False  # mid-stream: no wake per token
    row = board.rows(1003.0)[0]
    assert (row["phase"], row["since"]) == ("speaking", 1001)
    assert board.rows(1001.0 + 1 + core.SPEAK_STALE_S - 0.1)[0]["phase"] == "speaking"  # a token gap is not an end
    assert board.stream_ended("s1", 1004.0) is True
    assert (board.rows(1004.5)[0]["phase"], board.rows(1004.5)[0]["since"]) == ("thinking", 1004)
    board.text_delta("s1", 1010.0)
    board.tool_started("s1", "terminal", 1011.0)
    assert board.rows(1011.5)[0]["phase"] == "thinking"
    board.tool_finished("s1", 1012.0)
    board.text_delta("s1", 1013.0)
    assert board.rows(1013.0 + core.SPEAK_STALE_S + 1)[0]["phase"] == "thinking"  # no end event: still steps down
    board.turn_ended("s1")
    assert board.rows(1100.0) == []


def test_speaking_holds_through_a_long_silence_while_the_stream_is_open(core):
    """The owner's mid-reply drop: text kept coming, the avatar went neutral. A model that thinks for 12 s inside one
    stream is still speaking; only a CLOSED stream (or the stall cap) ends it."""
    board = core.RunningBoard()
    board.turn_started("s1", 1000.0)
    board.stream_started("s1", 1000.5)
    assert board.text_delta("s1", 1001.0) is True
    assert board.rows(1013.0)[0]["phase"] == "speaking"  # 12 s of silence, stream still open
    assert board.text_delta("s1", 1013.5) is False  # continuation: already speaking, no second edge
    assert board.rows(1013.5)[0]["phase"] == "speaking"
    assert board.stream_ended("s1", 1014.0) is True  # the real end: step down at once
    assert board.rows(1014.0)[0]["phase"] == "thinking"
    assert core.SPEAK_STALL_S > 12


def test_speaking_holds_between_two_streams_of_one_turn(core):
    """A tool round trip inside one reply: stream closed, tool ran, second stream writes. Text flowing again must
    speak again, not stay neutral for the rest of the answer."""
    board = core.RunningBoard()
    board.turn_started("s1", 1000.0)
    board.stream_started("s1", 1000.2)
    board.text_delta("s1", 1000.5)
    board.stream_ended("s1", 1001.0)
    board.tool_started("s1", "read_file", 1001.1)
    assert board.rows(1001.2)[0]["phase"] == "thinking"
    board.tool_finished("s1", 1005.0)
    board.stream_started("s1", 1005.2)
    assert board.text_delta("s1", 1005.6) is True  # the edge: back to speaking
    assert board.rows(1005.6)[0]["phase"] == "speaking"
    assert board.rows(1016.0)[0]["phase"] == "speaking"  # a slow second half is still speaking


def test_a_text_delta_naming_another_session_speaks_the_one_live_turn(core):
    """serve can run the model call under an id the start hook never named; the owner then saw text on screen while the
    avatar stayed on working. One live turn: the delta belongs to it. Two live turns: guessing would be worse."""
    board = core.RunningBoard()
    board.turn_started("stored-session", 1000.0)
    assert board.text_delta("model-call-session", 1001.0) is True  # attributed to the one live turn
    assert board.rows(1001.0)[0]["phase"] == "speaking"
    board.turn_started("second", 1001.5)
    assert board.text_delta("unknown", 1002.0) is False  # two live turns: stay silent, never guess


def test_stream_hooks_only_text_deltas_speak(core, monkeypatch):
    import importlib
    plugin = importlib.import_module(core.__name__.rsplit(".", 1)[0])
    calls = []
    monkeypatch.setattr(plugin, "_note_phase", lambda change: calls.append(change))
    plugin._on_stream_delta(session_id="s1", delta="hi", kind="reasoning")
    plugin._on_stream_delta(session_id="s1", delta="", kind="text")
    assert calls == []
    plugin._on_stream_delta(session_id="s1", delta="hi", kind="text")
    assert len(calls) == 1


def test_board_children_are_one_group_per_delegating_turn_and_never_rows_of_their_own(core):
    board = core.RunningBoard()
    board.turn_started("parent", 1000.0)
    board.child_started("parent", "t1", "c1", "Research the limits: budget and size.", 1010.0)
    board.turn_started("c1", 1011.0)  # the child's own turn
    board.tool_started("c1", "web_search")
    assert board.rows(1020.0) == [
        {"kind": "turn", "startedAt": 1000, "phase": "thinking", "since": 1000},
        {"kind": "tasks", "startedAt": 1010, "working": 1, "done": 0, "failed": 0, "goal": "Research the limits: budget and size."},
    ]
    board.child_started("parent", "t1", "c2", "Second goal", 1012.0)
    rows = board.rows(1020.0)
    assert rows[1] == {"kind": "tasks", "startedAt": 1010, "working": 2, "done": 0, "failed": 0}, "several tasks: counts, no goal"
    board.child_stopped("c1", "completed")
    assert board.rows(1020.0)[1]["done"] == 1
    board.child_stopped("c2", "failed")
    assert board.rows(1020.0) == [{"kind": "turn", "startedAt": 1000, "phase": "thinking", "since": 1000}], "a group with nothing working is gone"
    board.child_stopped("unknown", "completed")  # a stop without a start changes nothing


def test_board_forgets_rows_older_than_the_activity_limit(core):
    board = core.RunningBoard()
    board.turn_started("s1", 0.0)
    board.child_started("p", "t", "c1", "g", 0.0)
    assert board.rows(core.RUNNING_MAX_AGE_S + 1) == []
    board.turn_started("c1", core.RUNNING_MAX_AGE_S + 2)  # the forgotten child is an ordinary session again
    assert len(board.rows(core.RUNNING_MAX_AGE_S + 3)) == 1


def test_board_forgets_a_turn_that_went_silent_without_an_end(core):
    board = core.RunningBoard()
    board.turn_started("s1", 1000.0)
    board.tool_started("s1", "terminal", at=1010.0)
    assert board.rows(1010.0 + core.TOOL_IDLE_S - 1) == [{"kind": "turn", "startedAt": 1000, "tool": "terminal", "phase": "thinking", "since": 1000}], "a long command is still running"
    assert board.rows(1010.0 + core.TOOL_IDLE_S + 1) == [], "a tool that never reported back is not 'running' for ever"
    board.turn_started("s2", 2000.0)
    assert board.rows(2000.0 + core.TURN_IDLE_S - 1) != []
    assert board.rows(2000.0 + core.TURN_IDLE_S + 1) == [], "an idle turn that never ended goes sooner"


def test_board_any_hook_of_the_turn_keeps_it_alive(core):
    board = core.RunningBoard()
    board.turn_started("s1", 1000.0)
    board.tool_started("s1", "terminal", at=1500.0)
    board.tool_finished("s1", at=2500.0)
    board.turn_started("s1", 3000.0)  # the next model call of the same turn
    assert board.rows(3000.0 + core.TURN_IDLE_S - 1) == [{"kind": "turn", "startedAt": 1000, "phase": "thinking", "since": 1000}]


def test_board_a_new_turn_after_a_missed_end_does_not_inherit_the_old_clock(core):
    board = core.RunningBoard()
    board.turn_started("s1", 1000.0)
    board.tool_started("s1", "terminal", at=1010.0)  # the end and the tool's result were never seen
    later = 1010.0 + core.TOOL_IDLE_S + 60
    board.turn_started("s1", later)
    assert board.rows(later + 1) == [{"kind": "turn", "startedAt": int(later), "phase": "thinking", "since": int(later)}], "the new turn starts its own count, with no stale tool"


def test_running_hooks_post_a_coalesced_snapshot_and_a_final_empty_one(tmp_path, pkg, ctx, monkeypatch, intake):
    home = make_home(tmp_path)
    secret_in(tmp_path, home)
    monkeypatch.setenv("HERMES_BOT_PUSH_URL", intake.url)
    monkeypatch.setattr(pkg, "_home", lambda: home)
    monkeypatch.setattr(pkg, "RUNNING_MIN_GAP_S", 0.3)
    monkeypatch.setattr(pkg, "RUNNING_COALESCE_S", 0.2)
    pkg.register(ctx)
    started = time.time()
    ctx.hooks["pre_llm_call"](session_id="s1", platform="tui", user_message="secret words")
    for tool in ("read_file", "web_search", "terminal"):
        ctx.hooks["pre_tool_call"](tool_name=tool, args={"command": "cat /etc/passwd"}, session_id="s1")
    assert time.time() - started < 0.1, "the agent never waits on the summary"
    assert wait_for(lambda: len(intake.seen) >= 1)
    first = intake.seen[0]["body"]
    assert first["type"] == "running.state" and first["profile"] == "hermesbot" and first["source"].startswith("hermesbot:")
    assert [r.get("tool") for r in first["rows"]] == ["terminal"], "a burst of tool calls is one post with the latest tool"
    assert "secret words" not in json.dumps(intake.seen) and "passwd" not in json.dumps(intake.seen)
    ctx.hooks["on_session_end"](session_id="s1", completed=True)
    assert wait_for(lambda: intake.seen[-1]["body"]["rows"] == [])


@pytest.mark.parametrize(
    "raw, expected",
    [
        (None, {"choices": [], "questionId": None, "needsApp": False}),
        ("[]", {"choices": [], "questionId": None, "needsApp": False}),
        ("not json", {"choices": [], "questionId": None, "needsApp": True}),
        (json.dumps([{"id": "q1", "question": "Which?", "choices": ["main", "dev"]}]), {"choices": ["main", "dev"], "questionId": "q1", "needsApp": False}),
        (json.dumps([{"id": "q1", "question": "Which?", "options": [{"label": "A"}, {"value": "B"}]}]), {"choices": ["A", "B"], "questionId": "q1", "needsApp": False}),
        (json.dumps([{"id": "q1", "question": "Which?", "choices": ["a", "b"], "multi": True}]), {"choices": [], "questionId": None, "needsApp": True}),
        (json.dumps([{"id": "q1", "question": "Free text?"}]), {"choices": [], "questionId": "q1", "needsApp": True}),
        (json.dumps([{"question": "a"}, {"question": "b"}]), {"choices": [], "questionId": None, "needsApp": True}),
    ],
)
def test_parse_question(core, raw, expected):
    assert core.parse_question(raw) == expected


def test_open_event_uses_the_ledger_row_and_clips_nothing_secret(tmp_path, core):
    home = make_home(tmp_path, [{"request_id": "L1", "kind": "approval", "session_id": "s1", "prompt": "rm -rf build", "bot_key": "oracle::hermesbot", "expires_at": time.time() + 90}])
    conn = core.open_ledger(home)
    row = core.find_open_row(conn, "approval", "s1", time.time() - 60)
    event = core.build_opened({"kind": "approval", "request_id": "hook1", "platform": "tui", "prompt": "rm -rf build"}, row, "hermesbot")
    assert event["requestId"] == "L1", "the ledger id, so a lock screen answer names the real request"
    assert event["botKey"] == "oracle::hermesbot"
    assert event["prompt"] == "rm -rf build"
    assert event["expiresAt"] > time.time()


def test_sudo_and_secret_never_carry_prompt_text(core):
    for kind in ("sudo", "secret"):
        event = core.build_opened({"kind": kind, "request_id": "h", "platform": "tui", "prompt": "echo hunter2 | sudo -S ls"}, None, "hermesbot")
        assert "prompt" not in event and "choices" not in event
        assert "hunter2" not in json.dumps(event)


def test_messaging_platform_prompts_are_not_pushed(core):
    assert core.build_opened({"kind": "approval", "request_id": "h", "platform": "Telegram", "prompt": "ls"}, None, "p") is None


def test_the_hook_id_is_the_fallback_when_there_is_no_ledger_row(core):
    event = core.build_opened({"kind": "approval", "request_id": "hook1", "platform": "cli", "prompt": "ls"}, None, "hermesbot")
    assert event["requestId"] == "hook1"
    assert "botKey" not in event and event["profile"] == "hermesbot"


@pytest.mark.parametrize(
    "state, outcome, hook, by_label, by_kind, expected",
    [
        ("answered", "once", "approved", None, None, ("allowedOnce", None)),
        ("answered", "session", "", None, None, ("allowedForSession", None)),
        ("answered", "always", "", None, None, ("allowedAlways", None)),
        ("answered", "deny", "", None, None, ("denied", None)),
        ("expired", None, "timeout", None, None, ("expired", None)),
        ("open", None, "timed_out", None, None, ("expired", None)),
        ("withdrawn", None, "", None, None, ("noLongerWaiting", None)),
        ("open", None, "cancelled", None, None, ("noLongerWaiting", None)),
        ("open", None, "transport_unavailable", None, None, ("noLongerWaiting", None)),
        ("answered", "once", "", "Owner's Mac", "desktop", ("answeredElsewhere", "Owner's Mac")),
        ("answered", "once", "", "My iPhone", "ios", ("allowedOnce", None)),
    ],
)
def test_outcome_words(tmp_path, core, state, outcome, hook, by_label, by_kind, expected):
    home = make_home(tmp_path, [{"request_id": "L1", "kind": "approval", "state": state, "outcome": outcome, "answered_by_label": by_label, "answered_by_kind": by_kind}])
    conn = core.open_ledger(home)
    assert core.map_outcome("approval", hook, core.get_row(conn, "L1")) == expected


def test_the_ledger_is_opened_read_only(tmp_path, core):
    home = make_home(tmp_path, [{"request_id": "L1", "kind": "approval"}])
    conn = core.open_ledger(home)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("UPDATE human_requests SET state = 'answered'")


# ------------------------------------------------------------------ the post

def test_post_sends_the_secret_header_and_refuses_anything_but_loopback(core, intake):
    assert core.post_event({"type": "request.resolved"}, url=intake.url, secret=SECRET) is True
    assert intake.seen[0]["headers"]["x-hermes-push-secret"] == SECRET
    assert core.post_event({"x": 1}, url="http://example.com/x", secret=SECRET) is False
    assert core.post_event({"x": 1}, url="https://127.0.0.1/x", secret=SECRET) is False
    assert core.post_event({"x": 1}, url=intake.url, secret="") is False
    assert len(intake.seen) == 1


def test_secret_file_resolution(tmp_path, core):
    home = tmp_path / "root" / "profiles" / "hermesbot"
    assert core.secret_file(home, {}) == tmp_path / "root" / "runtime" / "bff" / "push-intake-secret"
    assert str(core.secret_file(home, {"HERMES_BOT_PUSH_SECRET_FILE": "/x/s"})) == "/x/s"
    assert core.hermes_root(tmp_path / "root") == tmp_path / "root"


def test_a_process_without_the_profile_env_still_finds_the_bff(tmp_path, core):
    """`hermes serve` runs the turns but never loads the profile .env: the defaults must reach the real BFF."""
    assert core.intake_url({}).endswith(":8791/bff/internal/push-event")
    home = tmp_path / "root" / "profiles" / "hermesbot"
    secret = home / "runtime" / "bff" / "push-intake-secret"
    secret.parent.mkdir(parents=True)
    secret.write_text("s" * 40)
    assert core.secret_file(home, {}) == secret


def test_the_launch_profile_finds_the_secret_and_names_the_bot_of_the_profile_that_has_it(tmp_path, core):
    """`hermes serve` runs under the shared root, the BFF secret lives in the bot profile: use it, and name that bot."""
    root = tmp_path / "root"
    secret = root / "profiles" / "hermesbot" / "runtime" / "bff" / "push-intake-secret"
    secret.parent.mkdir(parents=True)
    secret.write_text("s" * 40)
    assert core.secret_file(root, {}) == secret
    assert core.bot_profile(root, {}) == "hermesbot"
    assert core.bot_profile(root / "profiles" / "hermesbot", {}) == "hermesbot"
    assert core.bot_profile(tmp_path / "lonely", {}) == "lonely", "no profile has the secret: the home names itself"


# ------------------------------------------------------------------ end to end through the hooks

def run_hooks(pkg, ctx, monkeypatch, home, intake_url, payload, outcome=None):
    monkeypatch.setenv("HERMES_BOT_PUSH_URL", intake_url)
    monkeypatch.setattr(pkg, "_home", lambda: home)
    monkeypatch.setattr(pkg, "LOOKUP_DELAY_S", 0.01)
    monkeypatch.setattr(pkg, "SETTLE_DELAY_S", 0.01)
    # These tests drive the legacy on_human_input_request path. An Agent with its own session
    # prompt hooks sends approvals and clarifies through those instead (register()).
    monkeypatch.setattr(pkg, "_session_hooks_available", lambda: False)
    pkg.register(ctx)
    started = time.time()
    ctx.hooks["on_human_input_request"](**payload)
    returned_in = time.time() - started
    return returned_in


def test_hooks_post_opened_then_resolved_and_return_at_once(tmp_path, pkg, ctx, monkeypatch, intake):
    home = make_home(tmp_path, [{"request_id": "L1", "kind": "approval", "session_id": "s1", "prompt": "ls -la", "bot_key": "oracle::hermesbot", "expires_at": time.time() + 90}])
    secret_in(tmp_path, home)
    payload = {"kind": "approval", "request_id": "hook1", "session_id": "s1", "platform": "tui", "prompt": "ls -la"}
    assert run_hooks(pkg, ctx, monkeypatch, home, intake.url, payload) < 0.2, "the agent never waits on the push"
    assert wait_for(lambda: len(intake.seen) == 1)
    assert intake.seen[0]["body"]["requestId"] == "L1"
    conn = sqlite3.connect(home / "state.db")
    conn.execute("UPDATE human_requests SET state='answered', outcome='once' WHERE request_id='L1'")
    conn.commit()
    conn.close()
    ctx.hooks["on_human_input_resolved"](**{**payload, "outcome": "approved"})
    assert wait_for(lambda: len(intake.seen) == 2)
    assert intake.seen[1]["body"] == {"type": "request.resolved", "requestId": "L1", "outcome": "allowedOnce"}


@pytest.mark.parametrize("ledger_state", ["present", "broken", "absent"])
def test_official_prompt_hooks_send_native_ids_and_choices_in_order(tmp_path, pkg, ctx, monkeypatch, intake, ledger_state):
    home = tmp_path / "root" / "profiles" / "hermesbot"
    home.mkdir(parents=True)
    with sqlite3.connect(home / "state.db") as conn:
        conn.execute("CREATE TABLE sessions (id TEXT)")
    secret_in(tmp_path, home)
    monkeypatch.setenv("HERMES_BOT_PUSH_URL", intake.url)
    monkeypatch.setattr(pkg, "_home", lambda: home)
    monkeypatch.setattr(pkg, "_session_hooks_available", lambda: True)
    pkg.register(ctx)

    shared = {"session_id": "s1", "kind": "clarify", "execution_generation": None}
    request_id = "srq-123456789abc"
    request = {**shared, "prompt_id": request_id}
    params = {"questions": [{"qid": "q1", "question": "Which region?", "choices": ["US", "EU"], "multi_select": False}]}
    created_at = None
    db = home / "approvals-ledger.sqlite3"
    if ledger_state == "present":
        ledger_path = Path(__file__).resolve().parents[2] / "hermes-bot-ledger" / "ledger.py"
        spec = importlib.util.spec_from_file_location("test_push_ledger", ledger_path)
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        ledger = plugin.Ledger(home)
        ledger.opened(**request, params=params)
        ledger.opened(**{**request, "prompt_id": "srq-223456789abc"}, params=params)
        [row] = [row for row in ledger.snapshot({}, session_id=None)["open"] if row["request_id"] == request_id]
        assert row["ledger_id"] != request_id
        created_at = row["created_at"]
    elif ledger_state == "broken":
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE unrelated (id TEXT)")
    before = db.read_bytes() if db.exists() else None

    human = {**shared, "request_id": "random-hook-id", "platform": "api_server"}
    ctx.hooks["on_human_input_request"](**human)
    ctx.hooks["on_session_prompt"](**request, params=params)
    ctx.hooks["on_session_prompt_settled"](**request, reason="resolved")
    ctx.hooks["on_human_input_resolved"](**human, outcome="submitted")

    assert wait_for(lambda: len(intake.seen) == 2)
    opened, resolved = (event["body"] for event in intake.seen)
    assert opened == {
        "type": "request.opened", "profile": "hermesbot", "kind": "clarify", "requestId": request_id,
        "sessionId": "s1",
        "createdAt": created_at if created_at is not None else opened["createdAt"],
        "prompt": "Which region?", "choices": ["US", "EU"], "questionId": "q1", "needsApp": False,
    }
    assert resolved == {"type": "request.resolved", "requestId": request_id, "outcome": "answered"}
    assert (db.read_bytes() if db.exists() else None) == before


@pytest.mark.parametrize("choices", [["once", "deny"], ["once", "deny", "session", "always"]])
def test_native_approval_keeps_its_identity_and_unclipped_display_but_is_restricted(pkg, choices):
    command = "printf 'a line\\na second line' " + "x" * 700
    payload = {"kind": "approval", "session_id": "s1", "prompt_id": "native-id", "execution_generation": 0,
               "params": {"command": command, "choices": choices}}
    event = pkg.core.build_session_opened(payload, None, "hermesbot", 123)
    assert (event["sessionId"], event["executionGeneration"], event["requestId"]) == ("s1", 0, "native-id")
    assert (event["approvalKind"], event["command"]) == ("restricted", command)

    payload["params"]["command"] = "x" * 4097
    assert "command" not in pkg.core.build_session_opened(payload, None, "hermesbot", 123)


def test_legacy_hook_uses_fallback_when_state_db_has_no_request_table(tmp_path, pkg, ctx, monkeypatch, intake):
    home = make_home(tmp_path)
    with sqlite3.connect(home / "state.db") as conn:
        conn.execute("DROP TABLE human_requests")
    secret_in(tmp_path, home)
    payload = {"kind": "approval", "request_id": "hook1", "session_id": "s1", "platform": "tui", "prompt": "ls"}
    run_hooks(pkg, ctx, monkeypatch, home, intake.url, payload)
    assert wait_for(lambda: len(intake.seen) == 1)
    assert intake.seen[0]["body"]["requestId"] == "hook1"
    ctx.hooks["on_human_input_resolved"](**payload, outcome="once")
    assert wait_for(lambda: len(intake.seen) == 2)
    assert intake.seen[1]["body"] == {"type": "request.resolved", "requestId": "hook1", "outcome": "allowedOnce"}


def test_official_hooks_publish_only_prompts_opened_outside_messaging_turns(tmp_path, pkg, ctx, monkeypatch, intake):
    home = make_home(tmp_path)
    secret_in(tmp_path, home)
    monkeypatch.setenv("HERMES_BOT_PUSH_URL", intake.url)
    monkeypatch.setattr(pkg, "_home", lambda: home)
    monkeypatch.setattr(pkg, "_session_hooks_available", lambda: True)
    platform = ContextVar("platform", default="")
    session_context = ModuleType("gateway.session_context")
    session_context.bound_session_env = lambda name: platform.get() if name == "HERMES_SESSION_PLATFORM" else ""
    monkeypatch.setitem(sys.modules, session_context.__name__, session_context)
    pkg.register(ctx)

    local = {"session_id": "local", "kind": "approval", "execution_generation": 1, "prompt_id": "local-id"}
    chat = {**local, "session_id": "telegram", "prompt_id": "chat-id"}
    params = {"command": "ls"}
    ctx.hooks["on_session_prompt"](**local, params=params)
    token = platform.set("telegram")
    try:
        ctx.hooks["on_session_prompt"](**chat, params=params)
        ctx.hooks["on_session_prompt_settled"](**local, reason="settled")
    finally:
        platform.reset(token)
    ctx.hooks["on_session_prompt_settled"](**chat, reason="settled")
    ctx.hooks["on_session_prompt"](**{**local, "prompt_id": "next-local-id"}, params=params)
    ctx.hooks["on_session_prompt_settled"](**{**local, "prompt_id": "next-local-id"}, reason="settled")

    assert wait_for(lambda: any(event["body"]["requestId"] == "next-local-id" for event in intake.seen))
    assert [(event["body"]["type"], event["body"]["requestId"]) for event in intake.seen
            if event["body"]["requestId"] != "next-local-id"] == [
        ("request.opened", "local-id"), ("request.resolved", "local-id"),
    ]


def test_official_approval_keeps_native_control_id_and_deadline(core):
    prompt = {"kind": "approval", "prompt_id": "0123456789abcdef0123456789abcdef",
              "params": {"command": "ls", "timeout_s": 90}}
    event = core.build_session_opened(prompt, None, "hermesbot", 1234)
    assert event == {"type": "request.opened", "kind": "approval", "profile": "hermesbot",
                     "requestId": prompt["prompt_id"], "createdAt": 1234, "expiresAt": 1324,
                     "prompt": "ls", "approvalKind": "restricted", "command": "ls"}
    assert core.build_session_resolved({**prompt, "reason": "settled"})["outcome"] == "noLongerWaiting"


def test_official_clarify_control_carries_choices_but_does_not_invent_a_question_id(core):
    prompt = {"kind": "clarify", "prompt_id": "abcdef0123",
              "params": {"question": "Which region?", "choices": ["US", "EU"], "multi_select": False}}
    event = core.build_session_opened(prompt, None, "hermesbot", 1234)
    assert event["requestId"] == "abcdef0123"
    assert (event["choices"], event["questionId"], event["needsApp"]) == (["US", "EU"], None, True)


def test_a_resolved_hook_without_an_opened_one_sends_nothing(tmp_path, pkg, ctx, monkeypatch, intake):
    home = make_home(tmp_path)
    secret_in(tmp_path, home)
    run_hooks(pkg, ctx, monkeypatch, home, intake.url, {"kind": "approval", "request_id": "x", "platform": "cli", "prompt": ""})
    ctx.hooks["on_human_input_resolved"](kind="approval", request_id="never-opened", outcome="approved")
    time.sleep(0.3)
    assert all(e["body"]["requestId"] != "never-opened" for e in intake.seen)


def test_fail_quiet_when_the_bff_is_down_the_secret_is_missing_or_the_ledger_is_absent(tmp_path, pkg, ctx, monkeypatch, caplog):
    home = tmp_path / "root" / "profiles" / "hermesbot"
    home.mkdir(parents=True)  # no state.db at all
    caplog.set_level("WARNING")
    # secret missing: one journal line, no exception
    run_hooks(pkg, ctx, monkeypatch, home, "http://127.0.0.1:9/x", {"kind": "approval", "request_id": "h", "platform": "cli", "prompt": "ls"})
    assert wait_for(lambda: any("secret is not readable" in r.message for r in caplog.records))
    # BFF down: a refused connection is a journal line too, and never carries the secret
    secret_in(tmp_path, home)
    run_hooks(pkg, ctx, monkeypatch, home, "http://127.0.0.1:9/x", {"kind": "approval", "request_id": "h2", "platform": "cli", "prompt": "ls"})
    assert wait_for(lambda: any("not delivered" in r.message for r in caplog.records))
    assert SECRET not in caplog.text


def test_a_bff_that_answers_with_an_error_is_a_journal_line(tmp_path, pkg, ctx, monkeypatch, caplog):
    bad = Intake(status=403)
    try:
        home = make_home(tmp_path)
        secret_in(tmp_path, home)
        caplog.set_level("WARNING")
        run_hooks(pkg, ctx, monkeypatch, home, bad.url, {"kind": "sudo", "request_id": "h", "platform": "cli", "prompt": "secret thing"})
        assert wait_for(lambda: len(bad.seen) == 1)
        assert "secret thing" not in json.dumps(bad.seen[0]["body"])
    finally:
        bad.close()


def test_the_plugin_never_answers_or_writes(tmp_path, pkg, ctx, monkeypatch, intake):
    home = make_home(tmp_path, [{"request_id": "L1", "kind": "approval", "session_id": "s1", "prompt": "ls"}])
    secret_in(tmp_path, home)
    before = (home / "state.db").read_bytes()
    run_hooks(pkg, ctx, monkeypatch, home, intake.url, {"kind": "approval", "request_id": "hook1", "session_id": "s1", "platform": "tui", "prompt": "ls"})
    assert wait_for(lambda: len(intake.seen) == 1)
    assert (home / "state.db").read_bytes() == before


# ------------------------------------------------------------------ chat replies (post_llm_call)

def test_reply_becomes_proactive_event_for_app_chats(core):
    ev = core.build_reply({"platform": "api_server", "turn_id": "t/1 2", "assistant_response": "done\n  ok"}, "appdev")
    assert ev == {"type": "message.proactive", "profile": "appdev", "messageId": "turn-t12", "text": "done ok"}


@pytest.mark.parametrize("payload", [
    {"platform": "telegram", "turn_id": "t1", "assistant_response": "hi"},
    {"platform": "cron", "turn_id": "t1", "assistant_response": "hi"},
    {"platform": "cli", "turn_id": "t1", "assistant_response": "   "},
    {"platform": "cli", "turn_id": "", "assistant_response": "hi"},
])
def test_reply_skips_messaging_cron_empty_and_idless(core, payload):
    assert core.build_reply(payload, "appdev") is None


def test_register_hooks_post_llm_call(pkg):
    names = []
    class Ctx:
        def register_hook(self, name, fn):
            names.append(name)
    pkg.register(Ctx())
    assert "post_llm_call" in names


# ------------------------------------------------------------------ one snapshot per profile (multi-profile gateway)

def test_board_keeps_each_profiles_rows_apart(core):
    board = core.RunningBoard()
    board.turn_started("a", 1000.0, "/h/profiles/appdev")
    board.turn_started("b", 1001.0, "/h/profiles/health")
    board.child_started("b", "t1", "c1", "goal", 1002.0, "/h/profiles/health")
    assert board.homes() == {"/h/profiles/appdev", "/h/profiles/health"}
    assert board.rows(1010.0, "/h/profiles/appdev") == [{"kind": "turn", "startedAt": 1000, "phase": "thinking", "since": 1000}]
    assert [r["kind"] for r in board.rows(1010.0, "/h/profiles/health")] == ["turn", "tasks"]
    assert len(board.rows(1010.0)) == 3, "no filter: the whole process"


def test_sender_posts_each_profile_under_its_own_bot_and_clears_it(pkg, monkeypatch, tmp_path):
    import threading
    sent = []
    monkeypatch.setattr(pkg, "_send", lambda event, home, quiet=False: sent.append(event) or True)
    monkeypatch.setattr(pkg, "RUNNING_MIN_GAP_S", 0.0)
    monkeypatch.setattr(pkg, "RUNNING_COALESCE_S", 0.01)
    monkeypatch.setattr(pkg, "_board", None)
    appdev, health = tmp_path / "profiles" / "appdev", tmp_path / "profiles" / "health"
    with pkg._board_lock:
        pkg._get_board().turn_started("a", time.time(), str(appdev))
        pkg._get_board().turn_started("b", time.time(), str(health))
    threading.Thread(target=pkg._sender_loop, args=(tmp_path,), daemon=True).start()
    pkg._wake.set()
    deadline = time.time() + 3
    while time.time() < deadline and len({e["profile"] for e in sent}) < 2:
        time.sleep(0.02)
    assert {e["profile"] for e in sent} == {"appdev", "health"}
    assert all(e["source"].startswith(e["profile"] + ":") for e in sent)
    with pkg._board_lock:
        pkg._get_board().turn_ended("a")
    pkg._wake.set()
    deadline = time.time() + 3
    while time.time() < deadline and not any(e["profile"] == "appdev" and e["rows"] == [] for e in sent):
        time.sleep(0.02)
    assert any(e["profile"] == "appdev" and e["rows"] == [] for e in sent), "an idle profile is cleared once"
    assert not any(e["profile"] == "health" and e["rows"] == [] for e in sent), "the other bot keeps running"
