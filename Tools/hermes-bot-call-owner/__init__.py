"""hermes-bot-call-owner: the bot can call the owner's phone and hang up (S27 R9).

Tools: `call_owner`, `end_call` and `go_standby`. In a voice profile (the profile that speaks on the call, `hermesvoice`)
only `end_call` and `go_standby` are registered, filed under the bot the hub keeps the call under; a bot profile gets
`call_owner` and `end_call`. They post one small request to the Hermes Bot BFF over loopback with the
shared intake secret and return the BFF's decision at once (`ringing`, `ended`, `standby` or `refused: <why>`). They never
wait for the owner to answer, never depend on a chat session (a cron or routine turn works the same), and are
fail-quiet: a dead BFF, a missing secret or a switched-off feature is a refused result, never an exception.

The reason text is only sent to the BFF; it is never written to a log line here. `set_alarm` is a later slice
(it needs iOS AlarmKit) and is deliberately not registered.
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

# The BFF listens on 8791; `hermes serve` does not load the profile .env, so this default is what really runs.
DEFAULT_URL = "http://127.0.0.1:8791/bff/internal/call-owner"
SECRET_HEADER = "x-hermes-push-secret"  # the same intake secret as hermes-bot-push (S22)
DEFAULT_GATEWAY_ID = "oracle"
# Same default as the hub and hermes-bot-call-display: bot key -> voice profile.
DEFAULT_VOICE_AGENTS = {"oracle::hermesbot": "hermesvoice"}
REASON_MAX = 300
BRIEFING_MAX = 1200
TIMEOUT_S = 5.0
URGENCIES = ("checkin", "urgent")

CALL_OWNER_DESCRIPTION = (
    "Ring the owner's phone so he can talk with you by voice. Use it ONLY when (1) the owner asked to be called or "
    "woken, (2) a routine or schedule he set up says to call him, or (3) something is time-critical and needs him "
    "right now (for example a server about to fail or a decision that cannot wait). NEVER use it for progress "
    "updates, finished tasks, routine status or anything a chat message can carry: a call interrupts him. "
    "`reason` is one short plain sentence in the owner's language that you will say first when he answers (no "
    "secrets). `briefing` is optional and is what you owe him once he answers: the facts you just gathered, plain "
    "sentences in his language, up to about 1200 characters, no secrets. The voice friend who takes the call cannot "
    "see the chat message you write after this call starts, so put the findings in `briefing`; it tells them in its "
    "own words. `urgency` is 'checkin' (default) or 'urgent' (only for the time-critical case). It returns at once "
    "with `ringing` or `refused: <why>` (for example a limit of one call per 10 minutes and eight per day, or "
    "`refused: outside the hours you allow calls`: the owner only allows calls in certain hours, and only an urgent "
    "call may break them); it does not wait for him to answer, and a refusal is normal, not an error: it is final "
    "for now, so do not retry in a loop, send a chat message instead."
)
END_CALL_DESCRIPTION = (
    "Hang up the phone call you are on with the owner. Call it ONLY when the owner explicitly asks you to hang up or "
    "clearly says goodbye (for example 'kapat', 'gorusuruz', 'bye'), after saying a short goodbye aloud in the same "
    "turn. NEVER call it because the owner is silent, quiet or thinking, or because the topic seems done: he may "
    "still want to speak, and hanging up stays his decision. When in doubt, use go_standby, not end_call. Returns "
    "`ended` or `refused: <why>` (for example when there is no call)."
)
GO_STANDBY_DESCRIPTION = (
    "Go to standby: say one short line aloud first (for example that you are here and the owner can say your name "
    "to continue), then call this. Use it when the owner goes quiet, asks you to be quiet, or the conversation "
    "pauses. The call stays open."
)


# --------------------------------------------------------------------------- configuration

def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home

        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def _root(home: Path) -> Path:
    return home.parent.parent if home.parent.name == "profiles" else home


def secret_file(home: Path, env: Optional[dict] = None) -> Path:
    """The BFF's intake secret (the S22 push secret). Same lookup as hermes-bot-push: the profile home, the shared
    root, then any profile that has one, so a cron or routine process finds it wherever it was launched."""
    env = os.environ if env is None else env
    explicit = (env.get("HERMES_BOT_PUSH_SECRET_FILE") or "").strip()
    if explicit:
        return Path(explicit)
    root = _root(home)
    candidates = [home / "runtime" / "bff" / "push-intake-secret", root / "runtime" / "bff" / "push-intake-secret"]
    candidates += sorted((root / "profiles").glob("*/runtime/bff/push-intake-secret"))
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return root / "runtime" / "bff" / "push-intake-secret"


def read_secret(path: Path) -> str:
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return value if len(value) >= 32 else ""


def intake_url(env: Optional[dict] = None) -> str:
    env = os.environ if env is None else env
    return (env.get("HERMES_BOT_CALL_OWNER_URL") or "").strip() or DEFAULT_URL


def is_loopback_url(url: str) -> bool:
    return bool(re.match(r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)", url))


def voice_agents(env: Optional[dict] = None) -> dict:
    """bot key -> voice profile, from `HERMES_BOT_VOICE_AGENTS` (the JSON map the hub reads) or the default."""
    env = os.environ if env is None else env
    raw = (env.get("HERMES_BOT_VOICE_AGENTS") or "").strip()
    if not raw:
        return dict(DEFAULT_VOICE_AGENTS)
    try:
        parsed = json.loads(raw)
    except ValueError:
        return dict(DEFAULT_VOICE_AGENTS)
    if not isinstance(parsed, dict):
        return dict(DEFAULT_VOICE_AGENTS)
    return {str(k).strip(): str(v).strip() for k, v in parsed.items() if isinstance(v, str) and v.strip() and "::" in str(k)}


def voice_bot_key(home: Path, env: Optional[dict] = None) -> Optional[str]:
    """The bot key the hub files this profile's call under, when this home is a voice profile; else None."""
    env = os.environ if env is None else env
    if home.parent.name != "profiles":
        return None
    for key, voice in voice_agents(env).items():
        if voice == home.name:
            return key
    return None


def bot_key(home: Path, env: Optional[dict] = None) -> str:
    """`gatewayId::profileId`. In a voice profile it is the BOT the hub files the call under (the reverse of the
    voice-agents map), never the voice profile itself. `HERMES_BOT_CALL_OWNER_BOT` names it outright; otherwise the gateway id is
    `HERMES_BOT_GATEWAY_ID` (default `oracle`) and the profile is the one that keeps the BFF secret (a launch
    process under the shared root runs turns for that bot)."""
    env = os.environ if env is None else env
    explicit = (env.get("HERMES_BOT_CALL_OWNER_BOT") or "").strip()
    if explicit:
        return explicit
    voiced = voice_bot_key(home, env)
    if voiced:
        return voiced
    gateway = (env.get("HERMES_BOT_GATEWAY_ID") or "").strip() or DEFAULT_GATEWAY_ID
    if home.parent.name == "profiles":
        profile = home.name
    else:
        owner = secret_file(home, env).parent.parent.parent
        profile = owner.name if owner.parent.name == "profiles" else home.name
    return f"{gateway}::{profile}"


# --------------------------------------------------------------------------- the post

def _post(url: str, body: dict, secret: str, timeout: float = TIMEOUT_S, opener: Optional[Callable] = None) -> dict:
    """POST one request; returns the parsed JSON answer. Raises what urllib raises: the caller turns it into a refusal."""
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"content-type": "application/json", SECRET_HEADER: secret},
        method="POST",
    )
    with (opener or urllib.request.urlopen)(req, timeout=timeout) as res:
        raw = res.read()
    parsed = json.loads(raw.decode("utf-8") or "null")
    return parsed if isinstance(parsed, dict) else {}


def _refused(why: str) -> str:
    return json.dumps({"decision": f"refused: {why}"}, ensure_ascii=False)


def _ask(request: dict) -> str:
    """Send `request` to the BFF and return the tool result. Never raises; never logs the request body."""
    try:
        home = _home()
        url = intake_url()
        if not is_loopback_url(url):
            return _refused("the call service address is not local")
        secret = read_secret(secret_file(home))
        if not secret:
            return _refused("the call service is not set up on this machine")
        answer = _post(url, {**request, "bot_key": bot_key(home)}, secret)
        decision = answer.get("decision")
        if isinstance(decision, str) and decision:
            return json.dumps({"decision": decision[:200]}, ensure_ascii=False)
        return _refused("the call service gave no answer")
    except urllib.error.HTTPError as exc:
        # 404: call-owner is switched off on the box; 403: the secret is stale. Neither is the model's problem.
        logger.warning("hermes-bot-call-owner: the BFF answered %s", exc.code)
        return _refused("calls are switched off" if exc.code == 404 else "the call service refused the request")
    except Exception as exc:  # a dead BFF is normal: one journal line, a refused result, never an exception in the turn
        logger.warning("hermes-bot-call-owner: request not delivered (%s)", type(exc).__name__)
        return _refused("the call service is not reachable")


# --------------------------------------------------------------------------- the tools

def _clean_reason(value: Any) -> str:
    text = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()[:REASON_MAX]


def _clean_briefing(value: Any) -> str:
    text = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", str(value or ""))
    text = re.sub(r"\s*[–—]\s*", ", ", text)  # the hub refuses en and em dashes in anything spoken
    return re.sub(r"\s+", " ", text).strip()[:BRIEFING_MAX]


def call_owner(args: Any = None, **_kw: Any) -> str:
    args = args if isinstance(args, dict) else {}
    reason = _clean_reason(args.get("reason"))
    if not reason:
        return _refused("a reason is needed")
    urgency = str(args.get("urgency") or "checkin").strip().lower()
    if urgency not in URGENCIES:
        urgency = "checkin"
    payload = {"kind": "call_owner", "reason": reason, "urgency": urgency}
    briefing = _clean_briefing(args.get("briefing"))
    if briefing:
        payload["briefing"] = briefing
    return _ask(payload)


def end_call(args: Any = None, **_kw: Any) -> str:
    return _ask({"kind": "end_call"})


def go_standby(args: Any = None, **_kw: Any) -> str:
    return _ask({"kind": "standby"})


CALL_OWNER_SCHEMA = {
    "name": "call_owner",
    "description": CALL_OWNER_DESCRIPTION,
    "parameters": {
        "type": "object",
        "properties": {
            "reason": {
                "type": "string",
                "description": "One short plain sentence you will say first when the owner answers. No secrets.",
            },
            "briefing": {
                "type": "string",
                "description": "Optional. What you owe him once he answers: the facts you gathered, plain sentences in his language, at most about 1200 characters. The voice friend tells it in its own words. No secrets.",
            },
            "urgency": {
                "type": "string",
                "enum": list(URGENCIES),
                "default": "checkin",
                "description": "'urgent' only when something is time-critical; otherwise 'checkin'.",
            },
        },
        "required": ["reason"],
    },
}

END_CALL_SCHEMA = {
    "name": "end_call",
    "description": END_CALL_DESCRIPTION,
    "parameters": {"type": "object", "properties": {}, "required": []},
}


GO_STANDBY_SCHEMA = {
    "name": "go_standby",
    "description": GO_STANDBY_DESCRIPTION,
    "parameters": {"type": "object", "properties": {}, "required": []},
}


def register(ctx: Any) -> None:
    if voice_bot_key(_home()):
        # the voice agent never rings the owner (he is already on the call): it can hang up (only when asked) or go to standby
        ctx.register_tool(name="end_call", toolset="call_owner", schema=END_CALL_SCHEMA, handler=end_call, emoji="\U0001F4F4")
        ctx.register_tool(name="go_standby", toolset="call_owner", schema=GO_STANDBY_SCHEMA, handler=go_standby, emoji="\U0001F910")
        return
    ctx.register_tool(name="call_owner", toolset="call_owner", schema=CALL_OWNER_SCHEMA, handler=call_owner, emoji="\U0001F4DE")
    ctx.register_tool(name="end_call", toolset="call_owner", schema=END_CALL_SCHEMA, handler=end_call, emoji="\U0001F4F4")
