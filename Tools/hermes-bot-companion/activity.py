"""Bot Chat activity, read from the profile's state.db (read-only).

The old plugin learned activity from `pre_llm_call` / `post_llm_call` hooks of ONE process. The
Bot Chat is served by hermes-serve while the dispatcher lives in the gateway, so in-memory hook
state is invisible across them. The session store is the one place every process writes, so the
quiet period, the human's last message and "is the bot mid-turn" are all read from it.

The canonical chat is the session titled exactly "Bot Chat" plus its compression continuations
(a `/compact` ends the old row with end_reason='compression' and starts a child row). This is a
raw-SQL approximation of hermes_state.SessionDB.get_compression_lineage, kept dependency-free so
it works in the CLI and under tests; it deliberately ignores explicit-fork nuances.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .core import AUTOMATED_PREFIXES, Activity

CANONICAL_TITLE = "Bot Chat"
_TAIL_ROWS = 40


def _connect(home: Path) -> sqlite3.Connection | None:
    db = Path(home) / "state.db"
    if not db.is_file():
        return None
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def lineage_ids(conn: sqlite3.Connection) -> list[str]:
    """Row ids of the canonical Bot Chat and its compression continuations, oldest first."""
    root = conn.execute("SELECT id, end_reason FROM sessions WHERE title = ? LIMIT 1",
                        (CANONICAL_TITLE,)).fetchone()
    if root is None:
        return []
    ids, current, seen = [root["id"]], root, {root["id"]}
    while current["end_reason"] == "compression":
        child = conn.execute(
            "SELECT id, end_reason FROM sessions WHERE parent_session_id = ? "
            "ORDER BY started_at ASC LIMIT 1", (current["id"],)).fetchone()
        if child is None or child["id"] in seen:
            break
        ids.append(child["id"])
        seen.add(child["id"])
        current = child
    return ids


def bot_chat_exists(home: Path) -> bool:
    conn = _connect(home)
    if conn is None:
        return False
    try:
        return bool(lineage_ids(conn))
    finally:
        conn.close()


def read_activity(home: Path) -> tuple[Activity, list[dict]]:
    """(Activity, recent_chat). `recent_chat` is [{role, text}] oldest first, for the appraisal.

    A missing state.db or Bot Chat gives Activity(exists=False). Read errors propagate to the
    caller, which treats them as "unknown, do not wake".
    """
    conn = _connect(home)
    if conn is None:
        return Activity(exists=False), []
    try:
        ids = lineage_ids(conn)
        if not ids:
            return Activity(exists=False), []
        marks = ",".join("?" * len(ids))
        rows = conn.execute(
            f"SELECT role, content, tool_calls, timestamp FROM messages WHERE session_id IN ({marks}) "
            "AND COALESCE(active, 1) != 0 ORDER BY timestamp DESC, id DESC LIMIT ?",
            (*ids, _TAIL_ROWS)).fetchall()
        # `likes` come from the constant AUTOMATED_PREFIXES, never from data.
        likes = " AND ".join("COALESCE(content, '') NOT LIKE ?" for _ in AUTOMATED_PREFIXES)
        human = conn.execute(
            f"SELECT MAX(timestamp) FROM messages WHERE session_id IN ({marks}) AND role = 'user' "
            f"AND COALESCE(active, 1) != 0 AND {likes}",
            (*ids, *[p + "%" for p in AUTOMATED_PREFIXES])).fetchone()[0]
    finally:
        conn.close()
    if not rows:
        return Activity(last_human_ts=float(human or 0)), []
    newest = rows[0]
    mid_turn = (newest["role"] in ("user", "tool")
                or (newest["role"] == "assistant" and bool(newest["tool_calls"])))
    tail = [{"role": r["role"], "text": (r["content"] or "")[:400]}
            for r in reversed(rows) if r["role"] in ("user", "assistant") and (r["content"] or "").strip()]
    return Activity(last_activity_ts=float(newest["timestamp"]), last_human_ts=float(human or 0),
                    busy=mid_turn, busy_ts=float(newest["timestamp"])), tail
