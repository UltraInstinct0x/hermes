"""Tidy the Bot Chat after a check-in turn settled: stamp the prompt row, hide a silent turn.

The wake lanes (lanes.py) can only send TEXT: neither the live mailbox envelope nor `hermes chat -Q`
lets a plugin choose the `display_kind` of the user row it creates. So the plugin does it afterwards,
through the same public SessionDB writers Hermes' own turn code uses:

- `set_latest_matching_message_display_kind`: stamps `display_kind=proactive_checkin` (+ the wake id
  in `display_metadata`) on the freshly persisted prompt row. Hermes already treats a user row with a
  display_kind as system transport, not human input.
- `deactivate_message`: a [SILENT] turn is `active=0`, the same "never happened" flag the queued-prompt
  drain and rewind use. Display projections (`get_messages`, `display_message_count`) and the model's
  restored context both skip inactive rows; the rows stay in the file, nothing is deleted. Our own
  activity reader already ignores inactive rows, so a hidden turn does not count as chat activity.

Read side is a read-only sqlite query (like activity.py); writes go through `hermes_state.SessionDB`,
imported lazily so the pure tests need no Hermes. Anything unexpected is a retry on a later tick, never
an exception into the observer. A turn is only hidden when it is complete and its final assistant text
is exactly [SILENT]: a reply with any other text, or a still-running turn, is left alone.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from pathlib import Path

from . import core
from .activity import _connect, lineage_ids


@dataclass(frozen=True)
class TidyResult:
    status: str            # done | retry
    detail: str = ""       # short, safe to log
    stamped: bool = False
    hidden: int = 0        # rows deactivated


def locate_turn(home: Path, prompt: str) -> dict | None:
    """The newest active user row whose text is `prompt`, with the rows of its own turn.

    {'session_id', 'user_id', 'rows': [{id, role, content, tool_calls}], 'complete': bool}.
    The turn is every active row after the prompt up to (not including) the next user row, in the
    same session; it is `complete` when its last row is a plain assistant reply."""
    conn = _connect(home)
    if conn is None:
        return None
    try:
        ids = lineage_ids(conn)
        if not ids:
            return None
        marks = ",".join("?" * len(ids))
        head = conn.execute(
            f"SELECT id, session_id FROM messages WHERE session_id IN ({marks}) AND role = 'user' "
            "AND content = ? AND COALESCE(active, 1) != 0 ORDER BY id DESC LIMIT 1",
            (*ids, prompt)).fetchone()
        if head is None:
            return None
        rows = []
        for row in conn.execute(
                "SELECT id, role, content, tool_calls FROM messages WHERE session_id = ? AND id > ? "
                "AND COALESCE(active, 1) != 0 ORDER BY id", (head["session_id"], head["id"])):
            if row["role"] == "user":
                break
            rows.append({"id": row["id"], "role": row["role"], "content": row["content"] or "",
                         "tool_calls": bool(row["tool_calls"])})
    finally:
        conn.close()
    complete = bool(rows) and rows[-1]["role"] == "assistant" and not rows[-1]["tool_calls"]
    return {"session_id": head["session_id"], "user_id": head["id"], "rows": rows, "complete": complete}


def final_reply(turn: dict) -> str:
    """The text the turn ended on ('' when it ended without one)."""
    last = turn["rows"][-1] if turn["rows"] else None
    return last["content"] if last and last["role"] == "assistant" else ""


def open_session_db(home: Path):
    """The profile's SessionDB writer (lazy: Hermes is not importable under the plugin tests)."""
    module = importlib.import_module("hermes_state")
    return module.SessionDB(db_path=Path(home) / "state.db")


def tidy_checkin(home: Path, prompt: str, wake_id: str, *, db_factory=open_session_db) -> TidyResult:
    """Stamp the check-in prompt row; hide the whole turn when it ended in [SILENT]."""
    turn = locate_turn(home, prompt)
    if turn is None:
        return TidyResult("retry", "prompt row not found")
    if not turn["complete"]:
        return TidyResult("retry", "turn not finished")
    silent = core.is_silent_reply(final_reply(turn))
    try:
        db = db_factory(home)
    except Exception as exc:
        return TidyResult("retry", f"cannot open store: {type(exc).__name__}")
    try:
        stamped = bool(db.set_latest_matching_message_display_kind(
            turn["session_id"], role="user", content=prompt, display_kind=core.CHECKIN_DISPLAY_KIND,
            display_metadata={"wake_id": wake_id, "silent": silent}))
        hidden = 0
        if silent:
            # tool and assistant rows first, the prompt row last: a retry after a partial failure
            # finds the prompt still active and finishes the job (deactivation is idempotent)
            for row_id in [r["id"] for r in turn["rows"]] + [turn["user_id"]]:
                hidden += int(db.deactivate_message(turn["session_id"], row_id) > 0)
        return TidyResult("done", "hidden" if silent else "stamped", stamped, hidden)
    except Exception as exc:
        return TidyResult("retry", f"write failed: {type(exc).__name__}")
    finally:
        close = getattr(db, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
