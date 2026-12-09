"""StateDb.messages(): what a session note may and may not be built from."""
from __future__ import annotations

import sqlite3

from support import make_db, sub

adapters = sub("adapters")


def _rich_db(home, rows):
    """A state.db shaped like Hermes' real one for the columns that matter here."""
    conn = sqlite3.connect(home / "state.db")
    conn.executescript(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT NOT NULL);"
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL,"
        " content TEXT, timestamp REAL NOT NULL DEFAULT 0, _compressed_summary INTEGER NOT NULL DEFAULT 0,"
        " active INTEGER NOT NULL DEFAULT 1, display_kind TEXT);")
    conn.execute("INSERT INTO sessions (id, source) VALUES ('s1', 'desktop')")
    for role, content, active, kind in rows:
        conn.execute("INSERT INTO messages (session_id, role, content, active, display_kind) VALUES ('s1', ?, ?, ?, ?)",
                     (role, content, active, kind))
    conn.commit()
    conn.close()


def _texts(home):
    return [r["content"] for r in sorted(adapters.StateDb(home).messages("s1", after_id=0, limit=50), key=lambda r: r["id"])]


def test_only_what_the_person_and_the_agent_said_reaches_the_note(tmp_path):
    _rich_db(tmp_path, [
        ("user", "bunu yapalim mi?", 1, None),
        ("assistant", "evet, yapalim", 1, None),
        ("user", '[Cronjob "Good morning" output — scheduled job, not the user. Review it.] hello', 1, None),
        ("user", "[Proactive check-in] It has been 2 hours since your last exchange", 1, "proactive_checkin"),
        ("assistant", "[SILENT]", 0, None),
        ("user", '[IMPORTANT: The user has invoked the "fabric-doctor" skill, indicating...', 1, None),
        ("user", "[ASYNC DELEGATION BATCH COMPLETE — deleg_x] done", 1, None),
        ("user", "[IMPORTANT: Background process proc_1 completed]", 1, None),
        ("assistant", "gece notu", 1, "cron_notice"),
        ("user", "tamam, devam", 1, None),
    ])
    assert _texts(tmp_path) == ["bunu yapalim mi?", "evet, yapalim", "tamam, devam"]


def test_a_hidden_row_is_not_read_even_when_it_looks_normal(tmp_path):
    _rich_db(tmp_path, [("user", "gizli ama normal gorunuyor", 0, None), ("assistant", "gorunur", 1, None)])
    assert _texts(tmp_path) == ["gorunur"]


def test_a_database_without_the_newer_columns_still_works(tmp_path):
    make_db(tmp_path, [("s1", "cli")], [
        ("s1", "user", "merhaba"),
        ("s1", "assistant", "selam"),
        ("s1", "user", '[Cronjob "x" output — scheduled job, not the user.] y'),
    ])
    assert _texts(tmp_path) == ["merhaba", "selam"]
