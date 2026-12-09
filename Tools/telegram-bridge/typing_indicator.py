"""Typing indicator for the owner's Telegram chat while a Bot Chat turn runs.

Owner decision: an owner inbound immediately shows "typing…" in their Telegram DM and
keeps it alive for as long as the delivery is in flight. The `pre_gateway_dispatch`
route into the Bot Chat can block for the whole deferred/CLI turn (a `hermes chat`
subprocess), so a single ``sendChatAction`` is not enough — it is re-sent every
``interval_s`` seconds from a daemon thread until the caller calls ``stop()``.

Scheduling is deadline-based (not "sleep then send"): the next send is due at
``start + k*interval``, and the loop waits only for the *remaining* time. A slow
``sendChatAction`` round-trip therefore cannot stretch the visible period past
Telegram's ~5 s clear window (the old fixed-sleep loop could, which is a plausible
cause of the indicator vanishing mid-turn on a high-latency link).

Fail-safe rules (never affect the gateway):
  * start() sends ONE action synchronously (so it appears immediately) and spawns the
    daemon repeater; the thread lives independently of the hook's ``_deliver`` call, so
    it survives the hook returning;
  * the repeater self-terminates after ``cap_s`` (default 120 s) even if ``stop()`` is
    never called, so a leaked indicator can never spin forever;
  * any sender exception — including "no token" / network errors — is swallowed and
    counted, never raised into the hook;
  * exactly ONE summary line per turn is logged, at the END: ``typing: N actions over
    S seconds``. Never one line per action.

The sender is injectable (``sender(chat_id) -> Any``) and the clock/sleep are injectable
so this is unit-testable with no network and no real waiting, and so the production path
can reuse the resolved Bot API token without this module ever holding or logging it.
"""

from __future__ import annotations

import json
import logging
import threading
import time

try:  # loaded as a package submodule by the Hermes plugin loader
    from . import redact
except ImportError:  # imported top-level (unit tests / direct use)
    import redact  # type: ignore[no-redef]

log = logging.getLogger(__name__)

# Telegram clears a typing action after ~5 s; re-send comfortably inside that window.
DEFAULT_INTERVAL_S = 4.0
DEFAULT_JOIN_TIMEOUT_S = 2.0
# Hard ceiling: a repeater that is never stopped still dies here.
DEFAULT_CAP_S = 120.0
TYPING_ACTION = "typing"


def bot_api_sender(token: str, *, timeout: float = 10.0):
    """Build a ``sender(chat_id)`` that calls the Bot API ``sendChatAction``.

    The token is captured in the closure and never logged. A missing token yields a
    sender that raises on use and carries ``has_token = False`` so the indicator can
    report ``TB-TYPING-NOTOKEN`` once and stay a no-op.
    """
    redact.register_secret(token)

    def _send(chat_id):
        if not token:
            raise RuntimeError("no TELEGRAM_BOT_TOKEN for typing action")
        import urllib.request

        url = f"https://api.telegram.org/bot{token}/sendChatAction"
        payload = json.dumps({"chat_id": str(chat_id), "action": TYPING_ACTION}).encode("utf-8")
        req = urllib.request.Request(
            url, data=payload, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    _send.has_token = bool(token)  # type: ignore[attr-defined]
    return _send


class TypingIndicator:
    """Repeating ``sendChatAction`` for one chat; safe to start/stop from any thread."""

    def __init__(self, chat_id, *, sender, interval_s: float = DEFAULT_INTERVAL_S,
                 join_timeout_s: float = DEFAULT_JOIN_TIMEOUT_S,
                 cap_s: float = DEFAULT_CAP_S, clock=time.monotonic,
                 sleep=None, spawn_thread: bool = True):
        self.chat_id = None if chat_id is None else str(chat_id)
        self._sender = sender
        self.interval_s = float(interval_s)
        self.join_timeout_s = float(join_timeout_s)
        self.cap_s = float(cap_s)
        self._clock = clock
        # Default wait: block on the stop event so stop() interrupts promptly.
        self._sleep = sleep if sleep is not None else self._default_sleep
        self._spawn_thread = bool(spawn_thread)

        self._stop = threading.Event()
        self._thread = None
        self._started_at = None
        self._cap_hit = False

        # Per-turn counters (single summary line is emitted from _report()).
        self._actions = 0        # successful sendChatAction calls
        self._failures = 0       # sender exceptions (swallowed)
        self._first_failure = None
        self._reported_end = False

    # ---- internals -------------------------------------------------------

    def _default_sleep(self, seconds: float) -> bool:
        return self._stop.wait(seconds)

    def _send_once(self) -> None:
        """One best-effort action; a failure is counted, never raised."""
        try:
            self._sender(self.chat_id)
            self._actions += 1
        except Exception as exc:  # noqa: BLE001 - indicator must never break the hook
            self._failures += 1
            if self._first_failure is None:
                self._first_failure = exc

    def _elapsed(self) -> float:
        if self._started_at is None:
            return 0.0
        # Clamp at the cap so a late stop() never reports an inflated duration.
        return min(self._clock() - self._started_at, self.cap_s)

    def _report(self) -> None:
        """Emit the single per-turn summary line exactly once, at the turn's END."""
        if self._reported_end:
            return
        self._reported_end = True
        if self._started_at is None:
            return
        detail = ""
        if self._failures:
            first = type(self._first_failure).__name__
            detail = f" (failures={self._failures} code=TB-TYPING-SEND first={first})"
        if self._cap_hit:
            detail += " [cap reached]"
        log.warning(
            "telegram-bridge: typing: %d actions over %.1f seconds%s",
            self._actions, self._elapsed(), detail,
        )

    def _loop(self) -> None:
        """Deadline-based repeater: send at start + k*interval until stop() or cap_s."""
        start = self._started_at
        if start is None:  # defensive: only reachable if called before start()
            return
        k = 1
        while True:
            now = self._clock()
            if now - start >= self.cap_s:
                self._cap_hit = True
                break
            next_at = start + k * self.interval_s
            wait = next_at - now
            if wait > 0:
                # Never overshoot the cap while waiting.
                self._sleep(min(wait, start + self.cap_s - now))
            if self._stop.is_set():
                break
            if self._clock() - start >= self.cap_s:
                self._cap_hit = True
                break
            self._send_once()
            k += 1
        self._report()

    # ---- public API ------------------------------------------------------

    def start(self) -> None:
        """Send once immediately, then repeat every ``interval_s`` until ``stop()``."""
        if not self.chat_id or self._sender is None:
            return
        if getattr(self._sender, "has_token", True) is False:
            redact.log_code(log, "TB-TYPING-NOTOKEN", "no TELEGRAM_BOT_TOKEN; typing indicator is a no-op")
            return
        self._stop.clear()
        self._started_at = self._clock()
        self._send_once()  # immediate: the hook fires before the (possibly long) delivery
        if not self._spawn_thread:
            self._loop()
            return
        self._thread = threading.Thread(
            target=self._loop, name="telegram-bridge-typing", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop repeating, join the daemon thread (bounded), emit the summary; never raises."""
        try:
            self._stop.set()
            thread = self._thread
            if thread is not None and thread.is_alive():
                thread.join(timeout=self.join_timeout_s)
            self._report()
        except Exception as exc:  # noqa: BLE001
            redact.log_code(log, "TB-TYPING-STOP", exc)
        finally:
            self._thread = None
