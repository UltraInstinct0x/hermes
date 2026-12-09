"""Appraisal (pure), Bot Chat activity (sqlite), context sources (files)."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pytest

from support import sub


# ---- appraisal ---------------------------------------------------------------------------


def ctx_for(appraisal, **kw):
    base = dict(memory=[{"source": "MEMORY.md", "text": "ship the report by Friday"}],
                schedule=[], tail=[], quiet_seconds=7200, nudges=0, events=0)
    base.update(kw)
    return appraisal.build_context(**base)


def test_request_fences_untrusted_data_and_has_no_overrides():
    ap = sub("appraisal")
    request = ap.build_request(ctx_for(ap))
    assert "UNTRUSTED" in request["system_prompt"] and "UNTRUSTED" in request["input"][0]["text"]
    assert request["json_schema"]["additionalProperties"] is False
    assert not {"model", "provider"} & set(request)
    assert request["temperature"] == 0.0


def test_context_is_clipped_not_expanded():
    ap = sub("appraisal")
    big = "x" * 100000
    context = ap.build_context([{"source": "MEMORY.md", "text": big}] * 5,
                               [{"name": big, "enabled": True, "evil": "x"}] * 40,
                               [{"role": "user", "text": big}] * 20,
                               quiet_seconds=1, nudges=0, events=0)
    assert len(context["memory"]) == 3 and len(context["memory"][0]["text"]) == 3072
    assert len(context["schedule"]) == 12 and "evil" not in context["schedule"][0]
    assert len(context["recent_chat"]) == 6 and len(context["recent_chat"][0]["text"]) == 300
    ap.build_request(context)  # still within the byte cap


def test_oversized_context_is_rejected():
    ap = sub("appraisal")
    with pytest.raises(ValueError):
        ap.build_request({"memory": "y" * 30000})


def test_a_long_multibyte_memory_is_trimmed_to_fit_instead_of_failing_the_review():
    ap = sub("appraisal")
    context = ap.build_context([{"source": "MEMORY.md", "text": "ğ" * 3072}] * 3, [], [],
                               quiet_seconds=1, nudges=0, events=0,
                               routines=[{"name": f"r{i}", "status": "ok", "text": "ş" * 400} for i in range(6)],
                               open_issues=[{"title": "ç" * 160, "status": "open", "detail": "ö" * 240}] * 8)
    request = ap.build_request(context)
    assert len(request["input"][0]["text"].encode()) <= ap.MAX_CONTEXT_BYTES


def test_no_evidence_means_no_model_call():
    ap = sub("appraisal")
    assert ap.has_evidence(ctx_for(ap)) is True
    empty = ap.build_context([{"source": "MEMORY.md", "text": "  "}], [], [],
                             quiet_seconds=1, nudges=0, events=0)
    assert ap.has_evidence(empty) is False
    job = ap.build_context([], [{"name": "daily-audit", "enabled": True}], [],
                           quiet_seconds=1, nudges=0, events=0)
    assert ap.has_evidence(job) is False     # other workers' jobs are not a reason to reach out
    automated = ap.build_context([], [], [
        {"role": "user", "text": '[Cronjob "Good morning" output - scheduled job'},
        {"role": "user", "text": "[Proactive check-in] It has been 2 hours"},
        {"role": "assistant", "text": "good morning"}], quiet_seconds=1, nudges=0, events=0)
    assert [t["role"] for t in automated["recent_chat"]] == ["automated", "automated", "assistant"]
    assert ap.has_evidence(automated) is False
    human = ap.build_context([], [], [{"role": "user", "text": "can we ship the iOS app?"}],
                             quiet_seconds=1, nudges=0, events=0)
    assert ap.has_evidence(human) is True


@pytest.mark.parametrize("content_type,parsed,expected", [
    ("json", {"useful": True, "action": "ask"}, {"useful": True, "action": "ask"}),
    ("json", {"useful": False, "action": "do"}, {"useful": False, "action": "do"}),
    # malformed answers are None (logged as malformed), never a fake "no"
    ("text", {"useful": True, "action": "ask"}, None),
    ("json", {"useful": "true", "action": "ask"}, None),
    ("json", {"useful": True, "action": "hack"}, None),
    ("json", {"useful": True, "action": "ask", "why": "free text"}, None),
    ("json", None, None),
])
def test_only_a_valid_structured_answer_counts(content_type, parsed, expected):
    assert sub("appraisal").parse(content_type, parsed) == expected


# ---- activity ----------------------------------------------------------------------------


@pytest.fixture
def home(tmp_path):
    db = sqlite3.connect(tmp_path / "state.db")
    db.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, end_reason TEXT,
                               parent_session_id TEXT, started_at REAL);
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
                               content TEXT, tool_calls TEXT, timestamp REAL, active INTEGER DEFAULT 1);
    """)
    db.commit()
    db.close()
    return tmp_path


def seed(home, sessions=(), messages=()):
    db = sqlite3.connect(home / "state.db")
    db.executemany("INSERT INTO sessions VALUES (?,?,?,?,?)", sessions)
    db.executemany("INSERT INTO messages (session_id,role,content,tool_calls,timestamp,active)"
                   " VALUES (?,?,?,?,?,?)", messages)
    db.commit()
    db.close()


def test_missing_database_or_chat_means_no_bot_chat(tmp_path, home):
    act = sub("activity")
    assert act.read_activity(tmp_path / "nowhere")[0].exists is False
    assert act.read_activity(home)[0].exists is False
    assert act.bot_chat_exists(home) is False
    seed(home, [("s1", "Some other chat", None, None, 1.0)])
    assert act.bot_chat_exists(home) is False


def test_reads_last_activity_last_human_and_tail(home):
    act, core = sub("activity"), sub("core")
    seed(home, [("s1", "Bot Chat", None, None, 1.0)], [
        ("s1", "user", "hello bot", None, 100.0, 1),
        ("s1", "assistant", "hi there", None, 110.0, 1),
        ("s1", "user", f"{core.MARKER} It has been 2 hours", None, 7300.0, 1),
        ("s1", "assistant", "[SILENT]", None, 7310.0, 1),
        ("s1", "user", '[Cronjob "audit" output]', None, 7400.0, 1),
        ("s1", "assistant", "noted the audit", None, 7410.0, 1),
    ])
    activity, tail = act.read_activity(home)
    assert activity.exists and activity.last_activity_ts == 7410.0
    assert activity.last_human_ts == 100.0           # marker and cron rows are not the human
    assert activity.busy is False
    assert tail[0] == {"role": "user", "text": "hello bot"} and tail[-1]["role"] == "assistant"


@pytest.mark.parametrize("rows,busy", [
    ([("user", "question", None)], True),
    ([("user", "q", None), ("assistant", "", '[{"id": 1}]')], True),
    ([("user", "q", None), ("assistant", "", '[{"id": 1}]'), ("tool", "result", None)], True),
    ([("user", "q", None), ("assistant", "answer", None)], False),
])
def test_mid_turn_evidence_comes_from_the_newest_row(home, rows, busy):
    seed(home, [("s1", "Bot Chat", None, None, 1.0)],
         [("s1", r, c, t, 100.0 + i, 1) for i, (r, c, t) in enumerate(rows)])
    assert sub("activity").read_activity(home)[0].busy is busy


def test_compaction_chain_and_inactive_rows(home):
    seed(home, [("s1", "Bot Chat", "compression", None, 1.0), ("s2", None, None, "s1", 2.0),
                ("s3", "Bot Chat #2", None, None, 3.0)], [
        ("s1", "user", "old human", None, 50.0, 1),
        ("s2", "assistant", "after compact", None, 200.0, 1),
        ("s2", "user", "ghost", None, 900.0, 0),       # compacted away: ignored
        ("s3", "user", "other chat", None, 999.0, 1),  # a numbered sibling is not the Bot Chat
    ])
    activity, _ = sub("activity").read_activity(home)
    assert activity.last_activity_ts == 200.0 and activity.last_human_ts == 50.0


# ---- sources -----------------------------------------------------------------------------


def test_sources_hash_memory_only_and_never_cron_jobs(tmp_path):
    src = sub("sources")
    (tmp_path / "memories").mkdir()
    (tmp_path / "cron").mkdir()
    (tmp_path / "memories" / "MEMORY.md").write_text("likes tea")
    jobs = {"jobs": [{"name": "audit", "enabled": True, "schedule": "0 9 * * *", "next_run": "a",
                      "status": "ok"}]}
    (tmp_path / "cron" / "jobs.json").write_text(json.dumps(jobs))
    first = src.collect(tmp_path)
    assert set(first["digests"]) == {"memories/MEMORY.md"}
    assert first["memory"] == [{"source": "MEMORY.md", "text": "likes tea"}]
    assert first["schedule"] == [{"name": "audit", "enabled": True, "schedule": "0 9 * * *"}]
    # the exact live fingerprint scenario: other workers rename, add and toggle jobs, a run rewrites status
    jobs["jobs"][0].update(name="audit-v2", enabled=False, status="running", next_run="b")
    jobs["jobs"].append({"name": "fabric-doctor", "enabled": True, "schedule": "*/30 * * * *"})
    (tmp_path / "cron" / "jobs.json").write_text(json.dumps(jobs))
    second = src.collect(tmp_path)
    assert second["digests"] == first["digests"]
    assert second["schedule"] != first["schedule"]          # still visible as appraisal colour
    (tmp_path / "memories" / "MEMORY.md").write_text("likes coffee now")
    assert src.collect(tmp_path)["digests"]["memories/MEMORY.md"] != first["digests"]["memories/MEMORY.md"]


def test_sources_refuse_symlinks_oversize_and_control_characters(tmp_path):
    src = sub("sources")
    (tmp_path / "memories").mkdir()
    real = tmp_path / "elsewhere.md"
    real.write_text("secret")
    (tmp_path / "memories" / "MEMORY.md").symlink_to(real)
    (tmp_path / "memories" / "USER.md").write_text("x" * 70000)
    assert src.collect(tmp_path)["digests"] == {}
    (tmp_path / "memories" / "USER.md").write_text("bad \x00 byte")
    assert src.read_source(tmp_path, "memories/USER.md") is None
    with pytest.raises(ValueError):
        src.read_source(tmp_path, "../etc/passwd")


def test_request_passes_the_aux_task_only_when_one_is_set():
    ap = sub("appraisal")
    assert "task" not in ap.build_request(ctx_for(ap))
    assert "task" not in ap.build_request(ctx_for(ap), "")
    assert ap.build_request(ctx_for(ap), "approval")["task"] == "approval"
    assert not {"model", "provider"} & set(ap.build_request(ctx_for(ap), "approval"))
