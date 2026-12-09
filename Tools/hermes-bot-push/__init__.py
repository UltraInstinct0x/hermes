"""hermes-bot-push: tell the Hermes Bot BFF when a bot waits on a human, so it can push the owner's iPhone.

Observer only: it observes gateway session prompts and legacy human-input hooks, never answers, approves
or blocks. Daemon threads handle delivery, so the agent never waits on it.

What it sends (loopback, shared secret, see core.py): `request.opened` (the ledger's real request id, the
deadline, the choices of a single-select question, the clipped command or question) and `request.resolved`
(the outcome in the BFF's words). For `sudo` and `secret` requests it sends NO prompt text. Nothing is sent
for messaging-platform prompts (the owner already sees those in that chat).

S25 adds the running-session summary: turn, tool and delegation hooks feed an in-memory board and one sender
thread posts `running.state` snapshots (tool NAMES and a single task's goal only, no message text). See README.
"""
from __future__ import annotations

import logging
import os
import queue
import sqlite3
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_last_failure = ""  # why the last _send failed (path and url only, never the secret): named in the one warning per outage

LOOKUP_ATTEMPTS = 6
LOOKUP_DELAY_S = 0.4
SETTLE_ATTEMPTS = 5
SETTLE_DELAY_S = 0.3

_pending: dict = {}  # hook request_id -> {"ledger_id", "kind"}
_lock = threading.Lock()
_session_events = queue.SimpleQueue()
_session_sender = None
_session_pending: set[tuple] = set()


def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home

        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def _send(event: dict, home: Path, quiet: bool = False) -> bool:
    """Post one event. True when the BFF took it. `quiet` skips the journal line (the running sender logs a
    failure once per outage, not once per snapshot)."""
    from . import core

    global _last_failure
    url = core.intake_url()
    secret_path = core.secret_file(home)
    secret = core.read_secret(secret_path)
    if not secret:
        _last_failure = f"secret not readable at {secret_path}"
        if not quiet:
            logger.warning("hermes-bot-push: the BFF intake secret is not readable; event skipped")
        return False
    try:
        if core.post_event(event, url=url, secret=secret):
            return True
        _last_failure = f"the BFF at {url} did not answer 2xx"
        if not quiet:
            logger.warning("hermes-bot-push: the BFF did not accept the %s event", event.get("type"))
    except Exception as exc:  # a dead BFF is normal (APNs may be off): one line, never a traceback
        _last_failure = f"{type(exc).__name__} posting to {url}"
        if not quiet:
            logger.warning("hermes-bot-push: event not delivered (%s)", type(exc).__name__)
    return False


def _open_ledger(home: Path):
    from . import core

    try:
        return core.open_ledger(home)
    except Exception:
        return None


def _opened_worker(payload: dict, home: Path, started: float) -> None:
    from . import core

    try:
        kind = str(payload.get("kind") or "")
        row = None
        conn = _open_ledger(home)
        if conn is not None:
            try:
                for attempt in range(LOOKUP_ATTEMPTS):
                    row = core.find_open_row(conn, kind, str(payload.get("session_id") or ""), started - 5)
                    if row is not None:
                        break
                    time.sleep(LOOKUP_DELAY_S)
            except sqlite3.Error:
                row = None
            finally:
                conn.close()
        event = core.build_opened(payload, row, core.bot_profile(home))
        if event is None or not event.get("requestId"):
            return
        with _lock:
            _pending[str(payload.get("request_id") or event["requestId"])] = {"ledger_id": event["requestId"], "kind": event["kind"]}
        _send(event, home)
    except Exception:
        logger.warning("hermes-bot-push: could not build the request event", exc_info=False)


def _resolved_worker(payload: dict, home: Path) -> None:
    from . import core

    try:
        with _lock:
            known = _pending.pop(str(payload.get("request_id") or ""), None)
        if known is None:
            return
        row = None
        conn = _open_ledger(home)
        if conn is not None:
            try:
                for attempt in range(SETTLE_ATTEMPTS):
                    row = core.get_row(conn, known["ledger_id"])
                    if row is None or row["state"] != "open":
                        break
                    time.sleep(SETTLE_DELAY_S)
            except sqlite3.Error:
                row = None
            finally:
                conn.close()
        _send(core.build_resolved(known["ledger_id"], known["kind"], str(payload.get("outcome") or ""), row), home)
    except Exception:
        logger.warning("hermes-bot-push: could not build the resolved event", exc_info=False)


def _spawn(target, *args) -> None:
    threading.Thread(target=target, args=args, name="hermes-bot-push", daemon=True).start()


def _on_request(**payload) -> None:
    try:
        _spawn(_opened_worker, dict(payload), _home(), time.time())
    except Exception:
        pass  # an observer must never break the approval flow


def _on_resolved(**payload) -> None:
    try:
        _spawn(_resolved_worker, dict(payload), _home())
    except Exception:
        pass


def _session_sender_loop() -> None:
    from . import core

    while True:
        opened, payload, home, received_at = _session_events.get()
        try:
            if opened:
                row = core.session_prompt_row(home, payload, received_at)
                event = core.build_session_opened(payload, row, core.bot_profile(home), received_at)
            else:
                event = core.build_session_resolved(payload)
            _send(event, home)
        except Exception:
            logger.warning("hermes-bot-push: could not send the session prompt event", exc_info=False)


def _session_prompt_platform(payload: dict) -> str:
    platform = payload.get("platform")
    if not platform:
        try:
            from gateway.session_context import bound_session_env
        except ImportError:
            return ""
        platform = bound_session_env("HERMES_SESSION_PLATFORM") or bound_session_env("HERMES_SESSION_SOURCE")
    return str(platform or "").lower()


def _queue_session_event(opened: bool, payload: dict) -> None:
    from . import core

    global _session_sender
    if payload.get("kind") not in ("approval", "clarify"):
        return
    try:
        if opened and _session_prompt_platform(payload) in core.MESSAGING:
            return
        home = _home()
        key = (home, payload.get("session_id"), payload.get("prompt_id"), payload.get("execution_generation"))
        with _lock:
            if not opened and key not in _session_pending:
                return
            if _session_sender is None:
                _session_sender = threading.Thread(
                    target=_session_sender_loop, name="hermes-bot-push-prompts", daemon=True,
                )
                _session_sender.start()
            if opened:
                _session_pending.add(key)
            else:
                _session_pending.discard(key)
            _session_events.put((opened, payload, home, time.time()))
    except Exception:
        logger.warning("hermes-bot-push: could not queue the session prompt event", exc_info=False)


def _on_session_prompt(**payload) -> None:
    _queue_session_event(True, payload)


def _on_session_prompt_settled(**payload) -> None:
    _queue_session_event(False, payload)


def _non_session_prompt(hook):
    def observe(**payload):
        if payload.get("kind") not in ("approval", "clarify"):
            hook(**payload)

    return observe


def _session_hooks_available() -> bool:
    try:
        from hermes_cli.plugins import VALID_HOOKS
    except ImportError:
        return False
    return {"on_session_prompt", "on_session_prompt_settled"} <= VALID_HOOKS


# --------------------------------------------------------------------------- what runs right now (S25)
#
# The hooks below fire on the agent's own thread, `pre_tool_call` on EVERY tool call and fail-closed on a timeout
# (hermes_cli/plugins_dispatch.py): each one only updates an in-memory board under a lock and wakes one daemon
# sender, and never raises. The sender posts this process's whole snapshot at most every RUNNING_MIN_GAP_S, again
# every RUNNING_HEARTBEAT_S while something runs (so the BFF can drop a dead process), and once more when it empties.

RUNNING_MIN_GAP_S = 5.0
_urgent = False  # set by a phase flip; the sender skips the min gap once
RUNNING_COALESCE_S = 1.0
RUNNING_FLIP_S = 0.15  # a phase flip (thinking <-> speaking) goes out this fast  # after a wake, wait this long so a burst of tool calls is one snapshot
RUNNING_HEARTBEAT_S = 60.0

_board = None
_board_lock = threading.Lock()
_wake = threading.Event()
_sender = None


def running_enabled() -> bool:
    return (os.environ.get("HERMES_BOT_PUSH_RUNNING") or "1").strip().lower() not in ("0", "false", "off", "no")


def _get_board():
    global _board
    if _board is None:
        from . import core

        _board = core.RunningBoard()
    return _board


def _sender_loop(_launch_home: Path) -> None:
    """One snapshot per PROFILE: a multi-profile gateway runs turns for several bots, and each bot's rows must reach
    the BFF under that bot's key (botKey) and its own source, or the app shows them on the wrong bot."""
    from . import core

    last_rows: dict[str, list] = {}
    last_sent: dict[str, float] = {}
    failing = False
    while True:
        try:
            with _board_lock:
                speaking = any(t.get("speaking_since") is not None for t in _get_board().turns.values())
            # while a bot speaks, look again soon: a stream that stopped without on_stream_end must step down
            _wake.wait(timeout=core.SPEAK_STALE_S + 0.5 if speaking else RUNNING_HEARTBEAT_S)
            _wake.clear()
            global _urgent
            # A phase flip (speaking on/off) is what the owner watches: it skips the min gap, keeps the coalesce.
            # A phase flip skips the min gap AND most of the coalesce: the edge is what the owner watches.
            wait = RUNNING_FLIP_S if _urgent else max(RUNNING_MIN_GAP_S - (time.time() - max(last_sent.values(), default=0.0)), RUNNING_COALESCE_S)
            _urgent = False
            time.sleep(wait)  # one post per burst, never more often than the gap
            with _board_lock:
                board = _get_board()
                now = time.time()
                snapshot = {h: board.rows(now, h) for h in board.homes() | set(last_rows)}
            for key, rows in snapshot.items():
                home = Path(key) if key else _launch_home
                heartbeat_due = bool(rows) and now - last_sent.get(key, 0.0) >= RUNNING_HEARTBEAT_S
                if rows == last_rows.get(key) and not heartbeat_due:
                    continue
                if not rows and key not in last_rows:
                    continue  # nothing ever ran for this profile: nothing to clear
                source = f"{home.name}:{os.getpid()}"
                delivered = _send(core.build_running(rows, core.bot_profile(home), source), home, quiet=True)
                last_sent[key] = now
                if rows:
                    last_rows[key] = rows
                else:
                    last_rows.pop(key, None)
                if not delivered and not failing:
                    logger.warning("hermes-bot-push: the BFF did not take the running summary (%s, home %s); retrying quietly", _last_failure or "unknown", home)
                failing = not delivered
        except Exception:
            logger.warning("hermes-bot-push: running summary not sent", exc_info=False)
            time.sleep(RUNNING_HEARTBEAT_S)


def _note_phase(change) -> None:
    """A per-token change: wake the sender (urgently, past the min gap) only when the phase flipped."""
    global _urgent
    try:
        with _board_lock:
            changed = bool(change(_get_board()))
        if changed:
            _urgent = True
            _note(lambda b: None)
    except Exception:
        pass  # an observer must never break the stream


def _note(change) -> None:
    """Apply one change to the board and wake the sender. Never raises, never blocks on I/O."""
    global _sender
    try:
        with _board_lock:
            change(_get_board())
            if _sender is None:
                _sender = threading.Thread(target=_sender_loop, args=(_home(),), name="hermes-bot-push-running", daemon=True)
                _sender.start()
        _wake.set()
    except Exception:
        pass  # an observer must never break a turn or a tool call


def _on_turn_start(**kw) -> None:
    home = str(_home())  # read on the turn's own thread: a multi-profile gateway scopes HERMES_HOME per turn
    _note(lambda b: b.turn_started(str(kw.get("session_id") or ""), time.time(), home))


def _on_tool_start(**kw) -> None:
    _note(lambda b: b.tool_started(str(kw.get("session_id") or ""), kw.get("tool_name")))


def _on_tool_end(**kw) -> None:
    _note(lambda b: b.tool_finished(str(kw.get("session_id") or "")))


def _on_stream_delta(**kw) -> None:
    """on_stream_delta: only TEXT deltas make a bot speak (reasoning deltas are thinking)."""
    if kw.get("kind", "text") != "text" or not kw.get("delta"):
        return
    sid = str(kw.get("session_id") or "")
    _note_phase(lambda b: b.text_delta(sid, time.time()))


def _on_stream_start(**kw) -> None:
    """on_stream_start: the model started writing. Speak-hold widens for this stream, so a slow model that pauses
    mid-sentence is still speaking (only on_stream_end or the stall cap ends it)."""
    sid = str(kw.get("session_id") or "")
    _note_phase(lambda b: b.stream_started(sid, time.time()))


def _on_stream_end(**kw) -> None:
    sid = str(kw.get("session_id") or "")
    _note_phase(lambda b: b.stream_ended(sid, time.time()))


def _on_turn_end(**kw) -> None:
    global _urgent
    _urgent = True  # the end is an edge too: the card rests at once
    _note(lambda b: b.turn_ended(str(kw.get("session_id") or "")))


def _on_child_start(**kw) -> None:
    home = str(_home())
    _note(
        lambda b: b.child_started(
            str(kw.get("parent_session_id") or ""), str(kw.get("parent_turn_id") or ""),
            str(kw.get("child_session_id") or ""), str(kw.get("child_goal") or ""), time.time(), home,
        )
    )


def _on_child_stop(**kw) -> None:
    _note(lambda b: b.child_stopped(str(kw.get("child_session_id") or ""), str(kw.get("child_status") or "")))


RUNNING_HOOKS = {
    "pre_llm_call": _on_turn_start,
    "pre_tool_call": _on_tool_start,
    "post_tool_call": _on_tool_end,
    "on_session_end": _on_turn_end,
    "on_stream_delta": _on_stream_delta,
    "on_stream_start": _on_stream_start,
    "on_stream_end": _on_stream_end,
    "subagent_start": _on_child_start,
    "subagent_stop": _on_child_stop,
}


def _reply_worker(payload: dict, home: Path) -> None:
    from . import core
    try:
        event = core.build_reply(payload, core.bot_profile(home))
        if event is not None:
            _send(event, home)
    except Exception:
        logger.warning("hermes-bot-push: could not build the reply event", exc_info=False)


def _on_reply(**payload) -> None:
    """post_llm_call: the bot answered. The phone gets an alert when nobody is looking (BFF rule)."""
    try:
        _spawn(_reply_worker, dict(payload), _home())
    except Exception:
        pass  # an observer must never break the turn


def register(ctx) -> None:
    native = _session_hooks_available()
    if native:
        ctx.register_hook("on_session_prompt", _on_session_prompt)
        ctx.register_hook("on_session_prompt_settled", _on_session_prompt_settled)
    ctx.register_hook("on_human_input_request", _non_session_prompt(_on_request) if native else _on_request)
    ctx.register_hook("post_llm_call", _on_reply)
    ctx.register_hook("on_human_input_resolved", _non_session_prompt(_on_resolved) if native else _on_resolved)
    if running_enabled():
        for name, fn in RUNNING_HOOKS.items():
            ctx.register_hook(name, fn)
