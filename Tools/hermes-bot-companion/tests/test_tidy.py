"""tidy.py against a real sqlite file shaped like Hermes' state.db, with a SessionDB fake.

FakeSessionDB runs the same SQL as the two Hermes writers the plugin relies on
(hermes_state_messages.py: set_latest_matching_message_display_kind, deactivate_message). Both were
also run against a copy of the live profile's state.db with the real SessionDB on 2026-10-10: the
stamp lands on the prompt row, and deactivating the turn drops it from get_messages(),
display_message_count() and the restored model context (see DESIGN.md section 6).
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from support import sub

PROMPT = "[Proactive check-in] It has been 2 hours since your last exchange with the user; it is Saturday 10:01."
SID = "20261006_141128_d2c225"


@pytest.fixture
def home(tmp_path):
    db = sqlite3.connect(tmp_path / "state.db")
    db.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, end_reason TEXT,
                               parent_session_id TEXT, started_at REAL);
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
                               content TEXT, tool_calls TEXT, timestamp REAL, active INTEGER DEFAULT 1,
                               display_kind TEXT, display_metadata TEXT);
    """)
    db.execute("INSERT INTO sessions VALUES (?, 'Bot Chat', NULL, NULL, 1.0)", (SID,))
    db.commit()
    db.close()
    return tmp_path


def add(home, rows):
    db = sqlite3.connect(home / "state.db")
    for i, (role, content, tool_calls) in enumerate(rows):
        db.execute("INSERT INTO messages (session_id, role, content, tool_calls, timestamp) VALUES (?,?,?,?,?)",
                   (SID, role, content, tool_calls, 100.0 + i))
    db.commit()
    db.close()


def table(home):
    db = sqlite3.connect(home / "state.db")
    db.row_factory = sqlite3.Row
    out = [dict(r) for r in db.execute("SELECT * FROM messages ORDER BY id")]
    db.close()
    return out


class FakeSessionDB:
    def __init__(self, home, fail_on=None):
        self.conn = sqlite3.connect(home / "state.db")
        self.fail_on, self.closed = fail_on, False

    def set_latest_matching_message_display_kind(self, session_id, *, role, content, display_kind,
                                                 display_metadata=None):
        row = self.conn.execute("SELECT id FROM messages WHERE session_id = ? AND role = ? AND content = ? "
                                "AND active = 1 ORDER BY id DESC LIMIT 1", (session_id, role, content)).fetchone()
        if row is None:
            return False
        self.conn.execute("UPDATE messages SET display_kind = ?, display_metadata = ? WHERE id = ?",
                          (display_kind, json.dumps(display_metadata), row[0]))
        self.conn.commit()
        return True

    def deactivate_message(self, session_id, row_id):
        if row_id == self.fail_on:
            raise OSError("database is locked")
        cur = self.conn.execute("UPDATE messages SET active = 0 WHERE id = ? AND session_id = ?",
                                (row_id, session_id))
        self.conn.commit()
        return cur.rowcount

    def close(self):
        self.closed = True
        self.conn.close()


def run(home, **kw):
    made = []

    def factory(h):
        made.append(FakeSessionDB(h, **kw))
        return made[-1]
    result = sub("tidy").tidy_checkin(home, PROMPT, "w" * 32, db_factory=factory)
    return result, made


def test_a_silent_turn_is_stamped_and_hidden_whole(home):
    add(home, [("user", "bence ios uygulamasini yapabiliriz", None), ("assistant", "tamam", None),
               ("user", PROMPT, None), ("assistant", "", '[{"id":"1"}]'), ("tool", "ok", None),
               ("assistant", "[SILENT]", None), ("user", "later human message", None)])
    result, made = run(home)
    assert (result.status, result.detail, result.stamped, result.hidden) == ("done", "hidden", True, 4)
    rows = table(home)
    assert [r["active"] for r in rows] == [1, 1, 0, 0, 0, 0, 1]      # only the check-in turn is gone
    prompt_row = rows[2]
    assert prompt_row["display_kind"] == "proactive_checkin"
    assert json.loads(prompt_row["display_metadata"]) == {"wake_id": "w" * 32, "silent": True}
    assert made[0].closed


def test_a_real_reply_is_stamped_but_stays_visible(home):
    add(home, [("user", PROMPT, None), ("assistant", "Report is due Friday, want a draft?", None)])
    result, _ = run(home)
    assert (result.status, result.detail, result.hidden) == ("done", "stamped", 0)
    rows = table(home)
    assert [r["active"] for r in rows] == [1, 1]
    assert rows[0]["display_kind"] == "proactive_checkin"
    assert json.loads(rows[0]["display_metadata"])["silent"] is False


def test_silent_token_inside_a_longer_reply_is_not_silence(home):
    add(home, [("user", PROMPT, None), ("assistant", "[SILENT] but also: your backup is stale", None)])
    result, _ = run(home)
    assert result.detail == "stamped" and [r["active"] for r in table(home)] == [1, 1]


def test_a_turn_that_is_still_running_is_left_alone_and_retried(home):
    add(home, [("user", PROMPT, None), ("assistant", "", '[{"id":"1"}]')])
    result, made = run(home)
    assert (result.status, result.detail) == ("retry", "turn not finished") and made == []
    add(home, [("tool", "ok", None)])
    assert run(home)[0].status == "retry"


def test_a_missing_prompt_row_is_a_retry(home):
    add(home, [("user", "something else", None)])
    assert run(home)[0].status == "retry"


def test_the_next_human_message_bounds_the_turn(home):
    """The owner typed right after: that row and everything after it must survive."""
    add(home, [("user", PROMPT, None), ("assistant", "[SILENT]", None),
               ("user", "good morning", None), ("assistant", "[SILENT]", None)])
    result, _ = run(home)
    assert result.hidden == 2 and [r["active"] for r in table(home)] == [0, 0, 1, 1]


def test_an_older_identical_prompt_is_not_touched(home):
    add(home, [("user", PROMPT, None), ("assistant", "an older real reply", None),
               ("user", PROMPT, None), ("assistant", "[SILENT]", None)])
    run(home)
    assert [r["active"] for r in table(home)] == [1, 1, 0, 0]


def test_a_partial_failure_retries_and_finishes_idempotently(home):
    add(home, [("user", PROMPT, None), ("assistant", "[SILENT]", None)])
    result, _ = run(home, fail_on=2)
    assert result.status == "retry" and "OSError" in result.detail
    assert table(home)[0]["active"] == 1                  # prompt row last: it is still findable
    result, _ = run(home)
    assert result.status == "done" and [r["active"] for r in table(home)] == [0, 0]


def test_unopenable_store_is_a_retry_not_an_exception(home):
    add(home, [("user", PROMPT, None), ("assistant", "[SILENT]", None)])

    def broken(h):
        raise ImportError("no hermes_state")
    result = sub("tidy").tidy_checkin(home, PROMPT, "w" * 32, db_factory=broken)
    assert result.status == "retry" and "ImportError" in result.detail
    assert [r["active"] for r in table(home)] == [1, 1]


def test_hidden_turn_stops_counting_as_chat_activity(home):
    """activity.py skips inactive rows, so a hidden check-in does not look like a conversation."""
    add(home, [("user", "real owner message", None), ("assistant", "ok", None),
               ("user", PROMPT, None), ("assistant", "[SILENT]", None)])
    activity, _ = sub("activity").read_activity(home)
    assert activity.last_activity_ts == 103.0
    run(home)
    activity, tail = sub("activity").read_activity(home)
    assert activity.last_activity_ts == 101.0
    assert [t["text"] for t in tail] == ["real owner message", "ok"]
