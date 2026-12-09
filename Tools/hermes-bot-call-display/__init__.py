"""hermes-bot-call-display: the bot puts something on the owner's call screen.

Two tools, `show_on_screen` and `clear_screen`. Both post one small request to the call hub's loopback route
`POST /call/internal/display` with the hub secret (`x-hermes-hub-secret`, from `runtime/bot-hub/hub-secret`) and
return the hub's decision at once (`shown`, `cleared` or `refused: <why>`). They never raise: a dead hub, a missing
secret or no live call is a refused result and at most one journal line. Titles, text and links are never logged here.
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

DEFAULT_URL = "http://127.0.0.1:8792/call/internal/display"  # the hub unit sets HERMES_BOT_HUB_PORT=8792
SECRET_HEADER = "x-hermes-hub-secret"
DEFAULT_GATEWAY_ID = "oracle"
# Same default as the hub and the desktop (electron/voice-agent-core.mjs DEFAULT_VOICE_AGENTS): bot key -> voice profile.
DEFAULT_VOICE_AGENTS = {"oracle::hermesbot": "hermesvoice"}
KINDS = ("markdown", "url", "image")
TITLE_MAX = 80
BODY_MAX = 8000
URL_MAX = 1000
TIMEOUT_S = 5.0

SHOW_DESCRIPTION = (
    "Put one item on the owner's call screen. Use it ONLY during a call, when the owner asked to see something or "
    "when something is much clearer shown than said: a link, a short table or list in markdown, an image. NEVER use "
    "it for the spoken answer itself: say the answer aloud and show only the extra. One item per request. "
    "`kind` is 'markdown' (`content` is the text, up to 8000 characters), 'url' (a link the owner can open) or "
    "'image' (`content` is the image address). For url and image, `content` is a public https address with no login "
    "in it. `title` is a short label of at most 80 characters in the owner's language. Returns `shown` or "
    "`refused: <why>` (for example there is no live call right now): a refusal is normal, do not retry in a loop."
)
CLEAR_DESCRIPTION = (
    "Clear the owner's call screen. Use it ONLY during a call, when what you showed is no longer needed or the owner "
    "asks you to clear it. Returns `cleared` or `refused: <why>`."
)

# What the model hears for each short code of the hub; the hub never echoes the content.
HUB_CODES = {
    "not_found": "there is no live call with the owner right now",
    "bad_url": "the address must be a public https link with no login in it",
    "bad_title": "the title must be 1 to 80 characters",
    "bad_body": "the text must be 1 to 8000 characters",
    "bad_kind": "the kind must be markdown, url or image",
    "unauthorized": "the call service refused the request",
}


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
    """The hub's secret: `<root>/runtime/bot-hub/hub-secret` (`~/.hermes/runtime/bot-hub/hub-secret` on the box)."""
    env = os.environ if env is None else env
    explicit = (env.get("HERMES_BOT_HUB_SECRET_FILE") or "").strip()
    if explicit:
        return Path(explicit)
    root = _root(home)
    candidates = [root / "runtime" / "bot-hub" / "hub-secret", home / "runtime" / "bot-hub" / "hub-secret"]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


def read_secret(path: Path) -> str:
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return value if len(value) >= 32 else ""


def hub_url(env: Optional[dict] = None) -> str:
    env = os.environ if env is None else env
    return (env.get("HERMES_BOT_CALL_DISPLAY_URL") or "").strip() or DEFAULT_URL


def is_loopback_url(url: str) -> bool:
    return bool(re.match(r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)", url))


def voice_agents(env: Optional[dict] = None) -> dict:
    """bot key -> voice profile, from `HERMES_BOT_VOICE_AGENTS` (the same JSON map the hub reads) or the default."""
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


def bot_key(home: Path, env: Optional[dict] = None) -> str:
    """The key the hub files the live call under: `gatewayId::profileId` of the BOT.

    The hub files a call under the bot's key, never the voice profile's (`oracle::hermesbot`, voice profile
    `hermesvoice`). So when this runs in a voice profile, the bot it speaks for is looked up in the voice-agent map.
    `HERMES_BOT_CALL_DISPLAY_BOT` names the key outright."""
    env = os.environ if env is None else env
    explicit = (env.get("HERMES_BOT_CALL_DISPLAY_BOT") or "").strip()
    if explicit:
        return explicit
    profile = home.name if home.parent.name == "profiles" else (env.get("HERMES_BOT_PROFILE") or "").strip() or home.name
    gateway = (env.get("HERMES_BOT_GATEWAY_ID") or "").strip() or DEFAULT_GATEWAY_ID
    for key, voice in voice_agents(env).items():
        if voice == profile:
            return key
    return f"{gateway}::{profile}"


# --------------------------------------------------------------------------- the post

def _post(url: str, body: dict, secret: str, timeout: float = TIMEOUT_S, opener: Optional[Callable] = None) -> dict:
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


def _ask(request: dict, ok_word: str) -> str:
    """Send `request` to the hub and return the tool result. Never raises; never logs the request body."""
    try:
        home = _home()
        url = hub_url()
        if not is_loopback_url(url):
            return _refused("the call service address is not local")
        secret = read_secret(secret_file(home))
        if not secret:
            return _refused("the call service is not set up on this machine")
        answer = _post(url, {**request, "bot_key": bot_key(home)}, secret)
        if answer.get("ok") is True:
            return json.dumps({"decision": ok_word}, ensure_ascii=False)
        return _refused(HUB_CODES.get(str(answer.get("code")), "the call service did not accept it"))
    except urllib.error.HTTPError as exc:
        body: Any = {}
        try:
            body = json.loads(exc.read().decode("utf-8") or "null")
        except Exception:
            pass
        code = body.get("code") if isinstance(body, dict) else None
        if code in HUB_CODES:
            return _refused(HUB_CODES[code])
        logger.warning("hermes-bot-call-display: the hub answered %s", exc.code)
        return _refused("the call service refused the request")
    except Exception as exc:  # a dead hub is normal: one journal line, a refused result, never an exception in the turn
        logger.warning("hermes-bot-call-display: request not delivered (%s)", type(exc).__name__)
        return _refused("the call service is not reachable")


# --------------------------------------------------------------------------- the tools

def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def show_on_screen(args: Any = None, **_kw: Any) -> str:
    args = args if isinstance(args, dict) else {}
    kind = _text(args.get("kind")).strip().lower()
    title = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", _text(args.get("title")))).strip()
    content = _text(args.get("content"))
    if kind not in KINDS:
        return _refused("the kind must be markdown, url or image")
    if not title or len(title) > TITLE_MAX:
        return _refused("the title must be 1 to 80 characters")
    if not content.strip():
        return _refused("there is nothing to show")
    item: dict = {"id": str(uuid.uuid4()), "kind": kind, "title": title}
    if kind == "markdown":
        if len(content) > BODY_MAX:
            return _refused("the text is too long: at most 8000 characters")
        item["body"] = content
    else:
        content = content.strip()
        if len(content) > URL_MAX:
            return _refused("the address is too long")
        item["url"] = content
    return _ask({"op": "show", "item": item}, "shown")


def clear_screen(args: Any = None, **_kw: Any) -> str:
    return _ask({"op": "clear"}, "cleared")


SHOW_SCHEMA = {
    "name": "show_on_screen",
    "description": SHOW_DESCRIPTION,
    "parameters": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": list(KINDS), "description": "'markdown' for text, 'url' for a link, 'image' for a picture."},
            "title": {"type": "string", "description": "A short label, at most 80 characters."},
            "content": {
                "type": "string",
                "description": "For markdown: the text (up to 8000 characters). For url and image: a public https address.",
            },
        },
        "required": ["kind", "title", "content"],
    },
}

CLEAR_SCHEMA = {
    "name": "clear_screen",
    "description": CLEAR_DESCRIPTION,
    "parameters": {"type": "object", "properties": {}, "required": []},
}


def register(ctx: Any) -> None:
    ctx.register_tool(name="show_on_screen", toolset="call_display", schema=SHOW_SCHEMA, handler=show_on_screen, emoji="\U0001F4FA")
    ctx.register_tool(name="clear_screen", toolset="call_display", schema=CLEAR_SCHEMA, handler=clear_screen, emoji="\U0001F9F9")
