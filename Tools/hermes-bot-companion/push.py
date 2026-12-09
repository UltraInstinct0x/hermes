"""Tell the BFF that the bot wrote on its own, so the owner's phone can show it (S22 intake).

One `message.proactive` event per message, posted to the BFF's loopback intake with the shared secret,
the same door and secret `hermes-bot-push` uses for approvals. The BFF decides whether to alert: only when
no Hermes surface is in front of the owner and the phone allowed notifications (push-planner.mjs). The
desktop raises its own notification from the transcript (electron/runtime-core.mjs newProactiveMessages).

Fail quiet: no secret yet (APNs not configured), BFF down or a 404 intake is one `push` line in
decisions.log, never an exception into the tick. Only http://127.0.0.1 / localhost / [::1] is accepted.
The text goes to the owner's own phone (the alert body, clipped by the BFF) and is never logged here.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_URL = "http://127.0.0.1:8791/bff/internal/push-event"
SECRET_HEADER = "x-hermes-push-secret"
TEXT_MAX = 600
TIMEOUT_SECONDS = 3.0


def intake_url(env=None) -> str:
    env = os.environ if env is None else env
    return (env.get("HERMES_BOT_PUSH_URL") or "").strip() or DEFAULT_URL


def is_loopback_url(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost", "::1")


def secret_candidates(home: Path, env=None) -> list[Path]:
    """Where the BFF keeps the intake secret: an explicit file, the profile's runtime, the Hermes root."""
    env = os.environ if env is None else env
    explicit = (env.get("HERMES_BOT_PUSH_SECRET_FILE") or "").strip()
    home = Path(home)
    root = home.parent.parent if home.parent.name == "profiles" else home
    paths = [Path(explicit)] if explicit else []
    return paths + [home / "runtime" / "bff" / "push-intake-secret", root / "runtime" / "bff" / "push-intake-secret"]


def read_secret(home: Path, env=None) -> str:
    for path in secret_candidates(home, env):
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if len(value) >= 32:
            return value
    return ""


def build_event(profile: str, message_id: str, text: str) -> dict:
    return {"type": "message.proactive", "profile": profile, "messageId": message_id,
            "text": " ".join(str(text).split())[:TEXT_MAX]}


def send(home: Path, message_id: str, text: str, *, env=None, opener=None) -> tuple[str, str]:
    """(status, detail): sent | skipped | failed. Never raises; `detail` holds no text and no secret."""
    try:
        url = intake_url(env)
        if not is_loopback_url(url):
            return "skipped", "intake url is not loopback"
        secret = read_secret(home, env)
        if not secret:
            return "skipped", "no intake secret (push not configured)"
        event = build_event(Path(home).name, message_id, text)
        request = urllib.request.Request(url, data=json.dumps(event).encode("utf-8"), method="POST",
                                         headers={"content-type": "application/json", SECRET_HEADER: secret})
        with (opener or urllib.request.urlopen)(request, timeout=TIMEOUT_SECONDS) as response:
            status = int(getattr(response, "status", 200))
        return ("sent", "") if 200 <= status < 300 else ("failed", f"http {status}")
    except urllib.error.HTTPError as exc:
        return "failed", f"http {exc.code}"
    except Exception as exc:
        return "failed", type(exc).__name__
