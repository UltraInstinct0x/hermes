"""Tells the asking chat when the phone answers a change, so the Bot learns it at once and never asks the person
to remember an approval they already gave.

The phone's answer reaches ``hermes serve`` (``dashboard/plugin_api.py`` → ``PhoneStore.record_outcome``), a process
with no plugin context, which can't start a turn. So the route only marks the change's tell due, in the same write
that records the outcome. This poller runs in each Bot's own plugin instance and, where a live gateway can take
plugin turns (the gateway owns every chat, the app's Bot Chats included), claims the due tells of its own profile
and starts a turn in the asking chat with ``ctx.inject_message(session_key=...)``. Core queues that turn behind a
running one and never starts it in a chat that isn't a live session of this profile (Hermes Agent ``eb729a56``,
``gateway/run_plugin_injection.py``). Core needs ``plugins.entries.hermes-bot-phone.allow_gateway_injection: true``
in the profile's config for it; without it the gateway refuses and the outcome is left to ``pending``.

A tell is claimed (marked told) before the turn is asked for, so it never runs twice: not from two processes, not
after a crash. One no host took is tried again a few times (the chat may be opened later), then left to ``pending``
and ``earlier_changes``. The turn is a machinery turn (an internal event), so a bare ``[SILENT]`` reply stays out of
the chat, as for any notification turn.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from .store import CALENDAR_CHANGE_KINDS, PhoneStore

logger = logging.getLogger("hermes.plugins.hermes_bot_phone")

POLL_S = 3.0
MAX_SUMMARY_CHARS = 200
VERBS = {"applied": "was applied", "dismissed": "was declined", "failed": "failed"}


def note(change: dict[str, Any]) -> str:
    """The turn's text: what happened, in the Bot's own summary; the phone's note and a Shortcut's output stay in
    ``pending`` (data the phone sent, not for this note)."""
    tool = "neo_calendar" if change["kind"] in CALENDAR_CHANGE_KINDS else "neo_phone"
    summary = " ".join(str(change.get("summary") or "").split())[:MAX_SUMMARY_CHARS]
    verb = VERBS.get(change["state"], change["state"])
    details = " Its note and any output are in" if change.get("note") or change.get("result") else " Details are in"
    return (f"[Phone change {change['change_id']} {verb} on {change.get('device') or 'the phone'}: {summary}] "
            f"The person answered on their phone; this note is from the phone plugin, not from them."
            f"{details} {tool} pending. Tell them only what's new for them, or reply with exactly [SILENT] if "
            f"nothing needs saying.")


def can_inject(ctx: Any) -> bool:
    """Whether this process runs the live gateway, which owns the chats and admits a plugin turn as an internal
    event. ``hermes serve`` (whose desktop chat host is a TUI host: it would queue the note as an ordinary prompt,
    where ``[SILENT]`` is not a quiet reply) and one-off commands load the plugin too and leave the tells to the
    gateway. A context that doesn't say (a plugin host process) is let through: ``inject_message`` answers."""
    manager = getattr(ctx, "_manager", None)
    gateway = getattr(manager, "has_gateway_message_injector", None)
    return True if gateway is None else bool(gateway)


class Teller:
    def __init__(self, ctx: Any, store: Callable[[], PhoneStore], profile: str, *, interval: float = POLL_S) -> None:
        self.ctx = ctx
        self.store = store
        self.profile = profile
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_error = ""

    def tick(self) -> int:
        """One pass: tells what is due for this profile. Answers how many turns a host took."""
        if not can_inject(self.ctx):
            return 0
        store = self.store()
        if not store.tells_due(self.profile):
            return 0
        told = 0
        for change in store.claim_tells(self.profile):
            try:
                taken = bool(self.ctx.inject_message(note(change), session_key=change["session_key"]))
            except Exception as error:  # noqa: BLE001 — a host that raises took nothing
                logger.warning("hermes-bot-phone: telling the chat failed (%s)", type(error).__name__)
                taken = False
            if taken:
                told += 1
                continue
            state = store.release_tell(change["change_id"])
            logger.info("hermes-bot-phone: no host took the outcome of %s; %s", change["change_id"],
                        "trying again later" if state == "due" else "left to pending")
        return told

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.tick()
                self._last_error = ""
            except Exception as error:  # noqa: BLE001 — one line per new failure, never a dead thread
                name = type(error).__name__
                if name != self._last_error:
                    logger.warning("hermes-bot-phone: the outcome poll failed (%s)", name)
                self._last_error = name

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name=f"hermes-bot-phone-tell-{self.profile}",
                                            daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
