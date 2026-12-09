"""human-input-notify: make sure a blocking prompt REACHES the owner.

Hermes blocks on a person for sudo passwords, `clarify` questions and dangerous-command approvals. The
prompt lives in a terminal or an app card the owner is often not looking at, and after the approval
timeout the command is simply refused. This plugin turns every such prompt into a push the owner cannot
miss, and tells them when one expired:

  1. immediately: a Telegram message through the poke bot (relay `notify-owner` on the Oracle box; on a
     Mac it is reached over ssh), plus a macOS banner with a sound when running on a Mac;
  2. while it is still unanswered: reminders after 20s, 90s and 180s;
  3. when the wait ends: if it timed out or failed, one message saying nothing was approved.

Observer only: it never answers, approves or blocks anything. The prompt text Hermes hands to
`on_human_input_request` is already secret-redacted; it is clipped and long token-like runs are masked
again here. Messaging-platform prompts are skipped (the owner already sees them in that chat).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time

REMIND_AFTER_S = (20, 90, 180)
# The box as the Mac reaches it over ssh: an ssh alias or user@host. The real value stays in the Mac's
# ssh config or env (see env.example).
ORACLE = os.environ.get("HUMAN_INPUT_NOTIFY_SSH", "oracle")
RELAY_REMOTE = "/home/ubuntu/.local/bin/notify-owner"
# Already delivered to the owner inside that very chat: do not double-ping.
MESSAGING = {"telegram", "discord", "photon", "slack", "whatsapp", "signal", "matrix", "sms", "email", "imessage"}

_timers: dict[str, list[threading.Timer]] = {}
_started: dict[str, float] = {}
_lock = threading.Lock()


def _where() -> str:
    try:
        from hermes_constants import get_hermes_home

        profile = get_hermes_home().name
    except Exception:
        profile = "?"
    host = "Mac" if sys.platform == "darwin" else "Oracle"
    return "%s/%s" % (host, profile)


def _clip(text: str, limit: int = 170) -> str:
    flat = " ".join(str(text or "").split())
    flat = re.sub(r"[A-Za-z0-9_\-+/=]{28,}", "***", flat)
    return flat if len(flat) <= limit else flat[: limit - 3].rstrip() + "..."


def _mac_banner(title: str, body: str) -> None:
    if sys.platform != "darwin":
        return
    try:
        subprocess.run(
            ["osascript", "-e", "on run argv", "-e",
             'display notification (item 2 of argv) with title (item 1 of argv) sound name "Glass"',
             "-e", "end run", title, body],
            timeout=8, capture_output=True,
        )
    except Exception:
        pass


def _telegram(text: str) -> None:
    local = shutil.which("notify-owner") or os.path.expanduser("~/.local/bin/notify-owner")
    if sys.platform != "darwin" and os.path.exists(local):
        cmd = [local]
    else:
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", ORACLE, RELAY_REMOTE]
    try:
        subprocess.run(cmd, input=text.encode("utf-8"), timeout=25, capture_output=True)
    except Exception:
        pass


def _push(title: str, body: str) -> None:
    """Fire every channel without ever blocking the prompt that triggered it."""
    def run() -> None:
        _mac_banner(title, body)
        _telegram("%s\n%s" % (title, body))

    threading.Thread(target=run, name="human-input-notify", daemon=True).start()


def _on_request(kind: str = "", request_id: str = "", platform: str = "", prompt: str = "", **_kw) -> None:
    try:
        if str(platform or "").lower() in MESSAGING:
            return
        label = {"approval": "approval", "clarify": "question", "sudo": "sudo password"}.get(kind, kind or "input")
        what = _clip(prompt)
        where = _where()
        _push("Hermes is waiting on you (%s)" % label, "%s\n%s" % (where, what))
        with _lock:
            _started[request_id] = time.time()
            timers = []
            for delay in REMIND_AFTER_S:
                t = threading.Timer(delay, _remind, args=(request_id, label, where, what, delay))
                t.daemon = True
                t.start()
                timers.append(t)
            _timers[request_id] = timers
    except Exception:
        pass  # a notifier must never break the approval flow


def _remind(request_id: str, label: str, where: str, what: str, delay: int) -> None:
    with _lock:
        if request_id not in _timers:
            return
    _push("Still waiting on you (%s, %ss)" % (label, delay), "%s\n%s" % (where, what))


def _on_resolved(kind: str = "", request_id: str = "", outcome: str = "", **_kw) -> None:
    try:
        with _lock:
            timers = _timers.pop(request_id, None)
            started = _started.pop(request_id, None)
        if timers is None:
            return
        for t in timers:
            t.cancel()
        o = str(outcome or "").lower()
        if "time" in o or "fail" in o or "withdraw" in o:
            waited = int(time.time() - started) if started else 0
            _push("Hermes gave up waiting (%s)" % (outcome or "expired"),
                  "%s\nNo answer after %ss, so nothing was approved. Ask again when you are back." % (_where(), waited))
    except Exception:
        pass


def register(ctx) -> None:
    ctx.register_hook("on_human_input_request", _on_request)
    ctx.register_hook("on_human_input_resolved", _on_resolved)
