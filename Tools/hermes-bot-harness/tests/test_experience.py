from __future__ import annotations

import importlib
import importlib.util
import json
import os
import stat
import sqlite3
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

PR1_HOOKS = {"post_gateway_admission", "pre_llm_call", "pre_tool_call", "post_tool_call",
             "transform_tool_result", "post_compaction"}
EXPERIENCE_HOOKS = {"post_api_request", "post_auxiliary_call", "post_approval_response",
                    "on_kanban_task_updated", "kanban_task_completed", "kanban_task_blocked"}

BODY = "Synthetic task body: prove the fixture works. private-body-marker-7f3a"
CONTRIBUTION = "Synthetic turn context injected by the test: private-contrib-marker-91be"
RESULT_TEXT = '{"exit_code": 0, "output": "private-result-marker-c24d tests passed"}'
SUMMARY = "Verified with fixtures; private-summary-marker-55aa"
JUDGE_REASON = "private-judge-reason-marker-0e11"
# Built by concatenation so the literal token shape never sits in the repo or transcript.
FAKE_SK = "sk-" + "1234567890abcdef"
FAKE_GHP = "ghp_" + "1234567890abcdefghijklmnop"


@pytest.fixture
def exp(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "__init__.py"
    spec = importlib.util.spec_from_file_location("harness_exp_test", path,
                                                  submodule_search_locations=[str(path.parent)])
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return importlib.import_module("harness_exp_test.experience")


def _board_path(root: Path, board: str) -> Path:
    return root / "kanban.db" if board == "default" else root / "kanban" / "boards" / board / "kanban.db"


def _make_board(root: Path, board: str = "neo", task_id: str = "t_synth", body: str = BODY) -> Path:
    path = _board_path(root, board)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, body TEXT, assignee TEXT, "
                   "status TEXT, block_kind TEXT, current_run_id INTEGER)")
        db.execute("CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, profile TEXT, "
                   "status TEXT, outcome TEXT)")
        db.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, run_id INTEGER, "
                   "kind TEXT, created_at REAL, payload TEXT)")
        db.execute("INSERT INTO tasks VALUES (?, 'Synthetic', ?, 'hermesbot', 'running', NULL, 2)",
                   (task_id, body))
        db.execute("INSERT INTO task_runs VALUES (1, ?, 'hermesbot', 'failed', 'blocked')", (task_id,))
        db.execute("INSERT INTO task_runs VALUES (2, ?, 'hermesbot', 'running', NULL)", (task_id,))
        db.execute("INSERT INTO task_events VALUES (10, ?, 1, 'owner_admitted', 1000.0, ?)",
                   (task_id, json.dumps({"session_id": "sess-one", "request_id": "req-1"})))
        db.execute("INSERT INTO task_events VALUES (11, ?, 1, 'blocked', 1100.0, ?)",
                   (task_id, json.dumps({"reason": "Goal-mode judge ruled the goal unachievable: "
                                                   "private-block-reason-marker"})))
        db.execute("INSERT INTO task_events VALUES (20, ?, 2, 'owner_admitted', 2000.0, ?)",
                   (task_id, json.dumps({"session_id": "sess-two", "request_id": "req-2"})))
        db.execute("INSERT INTO task_events VALUES (21, ?, 2, 'edited', 2100.0, ?)",
                   (task_id, json.dumps({"fields": ["body"]})))
    return path


def _capture(exp, tmp_path: Path, *, board="neo", boards=None, env_overrides=None, root=None,
             **kwargs):
    root = root or tmp_path / "hermes"
    root.mkdir(parents=True, exist_ok=True)
    if not _board_path(root, board).exists():
        _make_board(root, board)
    env = {"HERMES_KANBAN_BOARD": board, "HERMES_KANBAN_TASK": "t_synth", "HERMES_KANBAN_RUN_ID": "2",
           "HERMES_KANBAN_DB": str(_board_path(root, board))}
    if env_overrides is not None:
        env = dict(env_overrides)
    base = tmp_path / "store"
    capture = exp.ExperienceCapture(profile="hermesbot", store_path=base / "experience.sqlite3",
                                    key_path=base / "experience.key", root=root,
                                    boards=boards or [board], settings={"retention_days": 180,
                                                                        "max_bytes": 10_000_000},
                                    env=env, **kwargs)
    return capture, env, root


def _finish(capture):
    capture.flush()
    capture.close()
    capture.thread.join(timeout=3)


def _bytes(path: Path) -> str:
    return path.read_bytes().decode("utf-8", "replace")


def _event(events, event_type, **match):
    found = [event for event in events if event["event_type"] == event_type
             and all(event.get(key) == value for key, value in match.items())]
    return found


# -- contract and idempotent ingest --------------------------------------------------------------

def test_event_contract_defaults_and_idempotent_ingest(exp, tmp_path):
    store = exp.ExperienceStore(tmp_path / "experience.sqlite3", "hermesbot")
    first = exp.make_event("tool.observed", source="post_tool_call", source_event_ref="neo:t_synth:2:s:c1",
                           profile_ref="hermesbot", board_ref="neo", task_ref="t_synth", run_ref="2",
                           session_ref="sess-two", turn_ref="turn-1", tool_call_ref="call-1",
                           metadata={"tool": "terminal", "result_class": "ok", "result_chars": 12})
    assert store.ingest(first) == exp.IngestResult("stored")
    assert store.ingest(first) == exp.IngestResult("duplicate")
    rows = store.read_events()
    assert len(rows) == 1
    row = rows[0]
    for field in exp.EVENT_FIELDS:
        assert field in row
    assert row["schema_version"] == 1
    assert row["learning_eligibility"] == "excluded"
    assert row["permissions"] == {"capture": "allowed", "evaluation": "unknown",
                                  "training_capability": "unknown", "training_personal": "unknown",
                                  "export": "denied"}
    for purpose in ("evaluation", "training_capability", "training_personal", "export"):
        assert exp.eligible(row, purpose) is False
    assert exp.eligible(row, "capture") is True
    # A distinct native event carrying otherwise identical data is a second, genuine attempt.
    second = exp.make_event("tool.observed", source="post_tool_call", source_event_ref="neo:t_synth:3:s:c1",
                           profile_ref="hermesbot", board_ref="neo", task_ref="t_synth", run_ref="3",
                           session_ref="sess-three", turn_ref="turn-1", tool_call_ref="call-1",
                           metadata={"tool": "terminal", "result_class": "ok", "result_chars": 12})
    assert store.ingest(second).status == "stored"
    assert store.ingest(second).status == "duplicate"
    assert len(store.read_events()) == 2
    health = store.health()
    assert health["events"] == 2 and health["stored"] == 2 and health["deduped"] == 2


# -- one synthetic execution followed by refs, repeated attempts, no content --------------------

def test_synthetic_execution_followed_by_refs_and_attempts_stay_distinct(exp, tmp_path):
    capture, env, root = _capture(exp, tmp_path)
    capture.turn(session_id="sess-two", turn_id="turn-2", contribution=CONTRIBUTION)
    capture.turn(session_id="sess-two", turn_id="turn-2", contribution=None)
    capture.tool(tool_name="terminal", args={"command": "pytest -q", "api_key": FAKE_SK},
                 result=RESULT_TEXT, session_id="sess-two", turn_id="turn-2", tool_call_id="call-1",
                 status="ok", duration_ms=12)
    capture.tool_transformed(tool_name="clarify", result='{"outcome":"undelivered","responses":[]}',
                             replacement='{"outcome":"undelivered","responses":[],"next_step":"decide"}',
                             session_id="sess-two", turn_id="turn-2", tool_call_id="call-2")
    capture.rule(rule="clarify_unanswered", provenance="clarify_unanswered:shadow:undelivered",
                 session_id="sess-two", turn_id="turn-2", tool_call_id="call-2")
    capture.compaction(session_id="sess-two", kind="compression", reason="threshold",
                       before_tokens=1000, after_tokens=400, messages_removed=5)
    capture.api_call(session_id="sess-two", turn_id="turn-2", api_request_id="turn-2:api:1",
                     usage={"input_tokens": 100, "output_tokens": 20}, context_length=5000,
                     message_count=7, finish_reason="stop", api_duration=1.25, started_at=2050.0,
                     provider="test-provider", model="small-model", assistant_content_chars=42,
                     assistant_tool_call_count=1)
    capture.aux_call(aux_task="goal_judge", session_id="sess-two", turn_id="turn-2",
                     api_request_id="aux:judge:1", retry_count=0, api_call_count=1,
                     response={"assistant_message": {"content": json.dumps(
                         {"verdict": "continue", "reason": JUDGE_REASON})}},
                     usage={"input_tokens": 50, "output_tokens": 4}, model="small-model")
    capture.aux_call(aux_task="goal_judge", session_id="sess-two", turn_id="turn-2",
                     api_request_id="aux:judge:1", retry_count=1, api_call_count=2,
                     response={"assistant_message": {"content": json.dumps(
                         {"verdict": "blocked", "reason": JUDGE_REASON})}},
                     usage={"input_tokens": 52, "output_tokens": 5}, model="small-model")
    capture.aux_call(aux_task="other_task", session_id="sess-two", turn_id="turn-2",
                     api_request_id="aux:other:1", response={"assistant_message": {"content": "x"}})
    capture.approval_response(choice="allow_session", decided_by="owner", surface="app:card",
                              pattern_key="terminal:rm", request_id="req-approval-1",
                              session_id="sess-two", turn_id="turn-2", tool_call_id="call-1")
    capture.task_completed(task_id="t_synth", board="neo", run_id=2, summary=SUMMARY)
    capture.flush()

    store = capture.store
    events = store.read_events()
    types = {event["event_type"] for event in events}
    assert {"run.bound", "task.body.revision", "context.injected", "tool.observed",
            "tool.result.transformed", "intervention.shadow", "context.compaction", "llm.call",
            "goal.verdict", "decision.approval", "verification"} <= types
    assert "intervention.enforce" not in types
    assert "goal.verdict" in types

    # Re-ingesting the same events adds nothing.
    before = store.health()
    for event in events:
        assert store.ingest(event).status == "duplicate"
    assert store.health()["events"] == before["events"]

    run_events = [event for event in events if event["run_ref"] == "2"]
    assert {event["task_ref"] for event in run_events} == {"t_synth"}
    assert {event["board_ref"] for event in run_events} == {"neo"}
    bound = _event(events, "run.bound", run_ref="2")[0]
    assert bound["session_ref"] == "sess-two"
    assert bound["source"] == "task_events.owner_admitted"
    assert bound["occurred_at"] == 2000.0
    body_event = _event(events, "task.body.revision", run_ref="2")[0]
    assert body_event["occurred_at"] == 2100.0
    assert body_event["metadata"]["body_chars"] == len(BODY)
    assert len(body_event["metadata"]["body_fp"]) == 64
    injected = _event(events, "context.injected")[0]
    assert injected["session_ref"] == "sess-two" and injected["turn_ref"] == "turn-2"
    assert injected["metadata"]["chars"] == len(CONTRIBUTION)
    assert injected["metadata"]["source_id"] == "hermes-bot-harness:turn-view"

    tool = _event(events, "tool.observed", tool_call_ref="call-1")[0]
    assert tool["session_ref"] == "sess-two" and tool["turn_ref"] == "turn-2"
    assert tool["metadata"]["tool"] == "terminal" and tool["metadata"]["side_effect"] == "exec"
    assert tool["metadata"]["result_class"] == "ok"
    assert tool["metadata"]["result_chars"] == len(RESULT_TEXT)
    assert len(tool["metadata"]["result_fp"]) == 64 and len(tool["metadata"]["args_fp"]) == 64
    assert tool["metadata"]["duration_ms"] == 12

    transform = _event(events, "tool.result.transformed")[0]
    assert transform["tool_call_ref"] == "call-2"
    assert transform["metadata"]["changed"] is True
    assert transform["metadata"]["before_chars"] > 0 and transform["metadata"]["after_chars"] > 0

    shadow = _event(events, "intervention.shadow")[0]
    assert shadow["metadata"] == {"rule": "clarify_unanswered", "mode": "shadow",
                                  "verdict": "undelivered", "applied": False}
    assert shadow["tool_call_ref"] == "call-2"

    compaction = _event(events, "context.compaction")[0]
    assert compaction["metadata"]["kind"] == "compression"
    assert compaction["metadata"]["before_tokens"] == 1000 and compaction["metadata"]["after_tokens"] == 400

    call = _event(events, "llm.call")[0]
    assert call["metadata"]["model"] == "small-model"
    assert call["metadata"]["usage"] == {"input_tokens": 100, "output_tokens": 20}
    assert call["metadata"]["context_length"] == 5000 and call["metadata"]["message_count"] == 7
    assert call["metadata"]["finish_reason"] == "stop" and call["occurred_at"] == 2050.0

    verdicts = _event(events, "goal.verdict")
    assert len(verdicts) == 2
    assert {event["metadata"]["verdict"] for event in verdicts} == {"continue", "blocked"}
    assert {event["metadata"]["attempt"] for event in verdicts} == {1, 2}
    assert len({event["source_event_ref"] for event in verdicts}) == 2
    verdict = verdicts[0]
    assert verdict["metadata"]["parse_ok"] is True
    assert verdict["metadata"]["turns_used"] is None and verdict["metadata"]["turns_used_state"] == "unknown"

    approval = _event(events, "decision.approval")[0]
    assert approval["metadata"]["choice"] == "allow_session"
    assert approval["metadata"]["decided_by"] == "owner" and approval["metadata"]["inferred"] is False
    assert len(approval["metadata"]["pattern_fp"]) == 64
    assert len(approval["metadata"]["request_fp"]) == 64

    verification = _event(events, "verification")[0]
    assert verification["metadata"]["kind"] == "self_report"
    assert verification["metadata"]["verifier_class"] == "worker"
    assert verification["metadata"]["evidence"] == "unknown"
    assert verification["evidence_refs"] == []
    assert verification["metadata"]["summary_chars"] == len(SUMMARY)

    blob = _bytes(store.path)
    for forbidden in (BODY, CONTRIBUTION, RESULT_TEXT, "private-result-marker-c24d", SUMMARY,
                      JUDGE_REASON, FAKE_SK, "pytest -q", "terminal:rm",
                      "private-block-reason-marker"):
        assert forbidden not in blob
    assert "echo hi" not in blob

    # A repeated attempt of the same tool (run 1 failed, run 2 ran again) stays a distinct event.
    env["HERMES_KANBAN_RUN_ID"] = "1"
    capture.env = env
    capture.turn(session_id="sess-one", turn_id="turn-1")
    capture.tool(tool_name="terminal", args={"command": "pytest -q"}, result=RESULT_TEXT,
                 session_id="sess-one", turn_id="turn-1", tool_call_id="call-1", status="error")
    capture.flush()
    rows = store.read_events()
    tool_calls = _event(rows, "tool.observed", tool_call_ref="call-1")
    assert len(tool_calls) == 2
    assert {row["run_ref"] for row in tool_calls} == {"1", "2"}
    assert len({row["source_event_ref"] for row in tool_calls}) == 2
    assert len({row["event_id"] for row in tool_calls}) == 2
    attempts = [row for row in rows if row["event_type"] == "run.bound" and row["run_ref"] == "1"]
    assert attempts and attempts[0]["session_ref"] == "sess-one" and attempts[0]["occurred_at"] == 1000.0
    capture.close()
    capture.thread.join(timeout=3)


# -- flag off is identical; flag on changes only additive hooks ---------------------------------

def _load_plugin(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "__init__.py"
    spec = importlib.util.spec_from_file_location("harness_exp_plugin", path,
                                                  submodule_search_locations=[str(path.parent)])
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def _plugin_ctx(monkeypatch, root: Path, settings: dict):
    home = root / "profiles" / "hermesbot"
    home.mkdir(parents=True, exist_ok=True)
    for key in list(os.environ):
        if key.startswith("HERMES_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(root))
    monkeypatch.setenv("HERMES_PROFILE", "hermesbot")
    hooks, tools, skills, unload = {}, {}, {}, []

    def register_tool(name, toolset, schema, handler, **kwargs):
        tools[name] = handler

    def register_skill(name, path, description="", frontmatter=None):
        skills[name] = {"path": str(path)}

    ctx = SimpleNamespace(profile_name="hermesbot", get_config=settings.get,
                          register_hook=lambda name, cb: hooks.__setitem__(name, cb),
                          register_tool=register_tool, register_skill=register_skill,
                          on_unload=unload.append, register_system_prompt_section=lambda *a: None)
    return {"ctx": ctx, "hooks": hooks, "tools": tools, "skills": skills, "unload": unload,
            "home": home, "root": root}


def test_flag_off_registers_identical_hooks_and_writes_no_store(monkeypatch, tmp_path):
    env = _plugin_ctx(monkeypatch, tmp_path / "off", {"experience": {"enabled": False},
                                                      "kanban_board": "neo"})
    plugin = _load_plugin(monkeypatch)
    writer = plugin.register(env["ctx"])
    try:
        assert set(env["hooks"]) == PR1_HOOKS
        assert env["tools"] == {}
        base = env["root"] / "plugin-data" / "hermes-bot-harness" / "hermesbot"
        assert writer.experience is None
        assert not (base / "experience.sqlite3").exists()
        assert not (base / "experience.key").exists()
    finally:
        env["unload"][0]()
        writer.thread.join(timeout=2)


def test_flag_on_adds_capture_hooks_and_records_through_plugin_wiring(monkeypatch, tmp_path):
    root = tmp_path / "on"
    env = _plugin_ctx(monkeypatch, root, {
        "experience": {"enabled": True, "boards": ["neo"]}, "kanban_board": "neo"})
    board_db = _board_path(root, "neo")
    board_db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(board_db) as db:
        db.execute("CREATE TABLE tasks (id TEXT, body TEXT)")
        db.execute("CREATE TABLE task_events (id INTEGER, task_id TEXT, run_id INTEGER, kind TEXT, "
                   "created_at REAL, payload TEXT)")
    db_path = _board_path(root, "neo")
    monkeypatch.setenv("HERMES_KANBAN_BOARD", "neo")
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_synth")
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", "2")
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db_path))
    plugin = _load_plugin(monkeypatch)
    writer = plugin.register(env["ctx"])
    try:
        assert set(env["hooks"]) == PR1_HOOKS | EXPERIENCE_HOOKS
        assert env["tools"] == {}
        experience = writer.experience
        assert experience is not None
        base = env["root"] / "plugin-data" / "hermes-bot-harness" / "hermesbot"
        assert not (base / "experience.sqlite3").exists()  # lazy: nothing until an event arrives
        env["hooks"]["post_tool_call"](tool_name="terminal", args={"command": "echo hi"},
                                       result="echo hi", session_id="sess-two", turn_id="turn-2",
                                       tool_call_id="call-1", status="ok")
        experience.flush()
        assert (base / "experience.sqlite3").exists()
        rows = experience.store.read_events()
        assert len(rows) == 1 and rows[0]["event_type"] == "tool.observed"
        assert rows[0]["run_ref"] == "2" and rows[0]["session_ref"] == "sess-two"
        assert "echo hi" not in _bytes(base / "experience.sqlite3")
        assert stat.S_IMODE((base / "experience.sqlite3").stat().st_mode) & 0o077 == 0
        assert stat.S_IMODE((base / "experience.key").stat().st_mode) & 0o077 == 0
    finally:
        env["unload"][0]()
        writer.thread.join(timeout=2)
        if writer.experience is not None:
            writer.experience.thread.join(timeout=2)


# -- capture failure never stops the task; loss, drops and saturation are visible ----------------

class _BlockingStore:
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.events = []

    def ingest(self, event):
        self.entered.set()
        self.release.wait(3)
        self.events.append(event)
        return _RESULT("stored")

    def prune(self, **kwargs):
        return {}

    def health(self):
        return {"events": len(self.events), "bytes": 0}

    def persist_worker_counters(self, **kwargs):
        pass


class _Result:
    def __init__(self, status):
        self.status = status
        self.reason = None


def _RESULT(status):
    return _Result(status)


def test_capture_failure_is_counted_and_never_raises(exp, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    env = {"HERMES_KANBAN_BOARD": "neo", "HERMES_KANBAN_TASK": "t_synth", "HERMES_KANBAN_RUN_ID": "2"}
    capture = exp.ExperienceCapture(profile="hermesbot", store_path=blocker / "experience.sqlite3",
                                    key_path=blocker / "experience.key", root=tmp_path / "hermes",
                                    boards=["neo"], env=env, queue_size=4)
    try:
        capture.tool(tool_name="terminal", args={}, result="ok", session_id="sess-two",
                     turn_id="turn-2", tool_call_id="call-1", status="ok")
        capture.tool(tool_name="terminal", args={}, result="ok", session_id="sess-two",
                     turn_id="turn-2", tool_call_id="call-2", status="ok")
        capture.task_completed(task_id="t_synth", board="neo", run_id=2, summary=SUMMARY)
        capture.flush()
        health = capture.health()
        assert health["failed"] >= 3
        assert health["stored"] == 0
        assert health["store"]["events"] == 0
        # The task path still finishes: no hook call raised, and health stays readable.
        assert capture.health()["profile"] == "hermesbot"
    finally:
        capture.close()


def test_queue_saturation_drops_are_counted_and_task_continues(exp, tmp_path):
    store = _BlockingStore()
    env = {"HERMES_KANBAN_BOARD": "neo", "HERMES_KANBAN_TASK": "t_synth", "HERMES_KANBAN_RUN_ID": "2"}
    capture = exp.ExperienceCapture(profile="hermesbot", store_path=tmp_path / "unused.sqlite3",
                                    key_path=tmp_path / "unused.key", root=tmp_path / "hermes",
                                    boards=["neo"], env=env, store=store,
                                    fps=exp.KeyedFingerprints(key=b"k" * 32), queue_size=1)
    try:
        capture.tool(tool_name="terminal", args={}, result="one", session_id="sess-two",
                     turn_id="turn-2", tool_call_id="call-1", status="ok")
        assert store.entered.wait(2)
        for index in range(2, 6):
            capture.tool(tool_name="terminal", args={}, result="more", session_id="sess-two",
                         turn_id="turn-2", tool_call_id=f"call-{index}", status="ok")
        health = capture.health()
        assert health["dropped"] >= 1 and health["saturated"] is True
        store.release.set()
        capture.flush()
        assert capture.counters["stored"] >= 1
        assert capture.health()["dropped"] >= 1
    finally:
        store.release.set()
        capture.close()


# -- missing evidence is an explicit unknown ----------------------------------------------------

def test_missing_evidence_is_explicit_unknown(exp, tmp_path):
    store = exp.ExperienceStore(tmp_path / "experience.sqlite3", "hermesbot")
    event = exp.make_event("verification", source="kanban_task_completed", source_event_ref="task:done:1",
                           profile_ref="hermesbot", board_ref="neo", task_ref="t_synth", run_ref="2",
                           metadata={"kind": "self_report", "verifier_class": "worker"},
                           evidence_refs=[])
    assert store.ingest(event).status == "stored"
    row = store.read_events()[0]
    assert row["evidence_refs"] == []
    assert row["metadata"]["evidence"] == "unknown"
    with pytest.raises(ValueError):
        store.delete_events()


# -- cross-profile source fixture: class, keyed refs, sizes, taint, no content ------------------

def test_cross_profile_session_search_records_class_refs_taints_run_and_stores_no_content(exp, tmp_path):
    capture, env, root = _capture(exp, tmp_path)
    try:
        capture.turn(session_id="sess-two", turn_id="turn-2", contribution=CONTRIBUTION)
        cross_result = json.dumps({"success": True, "results": [{
            "session_id": "default-session-123", "link": "@session:default/default-session-123",
            "source": "telegram", "title": "Private title text", "snippet": "private snippet content",
            "content": "private full content body"}]})
        capture.tool(tool_name="session_search", args={"query": "private query words",
                                                       "profile": "default"}, result=cross_result,
                     session_id="sess-two", turn_id="turn-2", tool_call_id="call-search-1", status="ok")
        capture.flush()
        # A later record in the same run inherits the taint.
        capture.turn(session_id="sess-two", turn_id="turn-2", contribution="second synthetic contribution")
        capture.flush()
        # Another attempt (run 1) without touching the cross-profile source stays untainted.
        env["HERMES_KANBAN_RUN_ID"] = "1"
        capture.env = env
        capture.tool(tool_name="terminal", args={"command": "pwd"}, result="/tmp",
                     session_id="sess-one", turn_id="turn-1", tool_call_id="call-1", status="ok")
        capture.flush()
    finally:
        capture.close()
    capture.thread.join(timeout=3)

    store = capture.store
    events = store.read_events()
    used = _event(events, "source.used")
    assert len(used) == 1
    used = used[0]
    assert used["source_class"] == "cross_profile_session"
    assert used["derived_from_classes"] == ["cross_profile_session"]
    assert used["permissions"] == {"capture": "allowed", "evaluation": "denied",
                                   "training_capability": "denied", "training_personal": "denied",
                                   "export": "denied"}
    assert used["learning_eligibility"] == "excluded"
    assert all(exp.eligible(used, purpose) is False for purpose in
               ("evaluation", "training_capability", "training_personal", "export"))
    assert used["board_ref"] == "neo" and used["task_ref"] == "t_synth" and used["run_ref"] == "2"
    assert used["tool_call_ref"] == "call-search-1"
    metadata = used["metadata"]
    assert metadata["method"] == "session_search" and metadata["classes"] == ["cross_profile_session"]
    assert metadata["hit_count"] == 1 and metadata["result_chars"] == len(cross_result)
    assert len(metadata["hits"]) == 1
    hit = metadata["hits"][0]
    assert hit["class"] == "cross_profile_session"
    assert hit["chars"] == len("private snippet content") + len("private full content body")
    fps = capture.fps
    assert hit["profile_fp"] == fps.fp("source_profile", "default")
    assert hit["session_fp"] == fps.fp("source_session", "default", "default-session-123")
    assert hit["tool_call_fp"] == fps.fp("source_tool_call", "sess-two", "turn-2", "call-search-1")
    for key in ("profile_fp", "session_fp", "tool_call_fp"):
        assert len(hit[key]) == 64

    # The run's records captured before and after the source hit carry the class.
    run2 = [event for event in events if event["run_ref"] == "2"]
    assert len(run2) >= 5
    for event in run2:
        assert "cross_profile_session" in event["derived_from_classes"]
    assert _event(events, "tool.observed", tool_call_ref="call-search-1")[0]["derived_from_classes"] == [
        "cross_profile_session"]
    # Run 1's record is not tainted by run 2.
    run1 = [event for event in events if event["run_ref"] == "1"]
    assert run1 and all(event["derived_from_classes"] == [] for event in run1)

    blob = _bytes(store.path)
    for forbidden in ("default-session-123", "private snippet content", "private full content body",
                      "Private title text", "private query words", "telegram"):
        assert forbidden not in blob

    # Own-profile personal chat hits are also provenance only: class, keyed refs, no content.
    capture2, env2, _ = _capture(exp, tmp_path / "own")
    try:
        own_result = json.dumps({"success": True, "results": [{
            "session_id": "own-session-456", "link": "@session:hermesbot/own-session-456",
            "source": "telegram", "snippet": "own private snippet text"}]})
        capture2.tool(tool_name="session_search", args={"query": "own query"}, result=own_result,
                      session_id="sess-two", turn_id="turn-2", tool_call_id="call-search-2", status="ok")
        capture2.flush()
    finally:
        capture2.close()
    capture2.thread.join(timeout=3)
    own_events = capture2.store.read_events()
    own_used = _event(own_events, "source.used")[0]
    assert own_used["source_class"] == "personal_chat"
    assert own_used["derived_from_classes"] == ["personal_chat"]
    assert own_used["metadata"]["hits"][0]["class"] == "personal_chat"
    assert len(own_used["metadata"]["hits"][0]["session_fp"]) == 64
    assert "own-session-456" not in _bytes(capture2.store.path)
    assert "own private snippet text" not in _bytes(capture2.store.path)
    for event in capture2.store.read_events():
        assert "personal_chat" in event["derived_from_classes"]


# -- scope, profile, secrets: refused and never written -----------------------------------------

def test_profile_personal_content_and_secrets_are_not_stored(exp, tmp_path):
    store = exp.ExperienceStore(tmp_path / "experience.sqlite3", "hermesbot")
    rejected = [
        exp.make_event("tool.observed", source="post_tool_call", source_event_ref="r1", profile_ref="default"),
        exp.make_event("tool.observed", source="post_tool_call", source_event_ref="r2",
                       profile_ref="hermesbot", source_class="personal_chat"),
        exp.make_event("tool.observed", source="post_tool_call", source_event_ref="r3",
                       profile_ref="hermesbot", metadata={"tool": FAKE_GHP}),
        exp.make_event("tool.observed", source="post_tool_call", source_event_ref="r4",
                       profile_ref="hermesbot", metadata={"body": "full prompt text with spaces"}),
        exp.make_event("source.used", source="post_tool_call:session_search", source_event_ref="r5",
                       profile_ref="hermesbot", source_class="third_party"),
        exp.make_event("tool.observed", source="post_tool_call", source_event_ref="r6",
                       profile_ref="hermesbot", permissions={"capture": "maybe"}),
        {**exp.make_event("tool.observed", source="post_tool_call", source_event_ref="r7",
                          profile_ref="hermesbot"), "extra": "nope"},
    ]
    results = [store.ingest(event) for event in rejected]
    assert [result.status for result in results] == ["rejected"] * len(rejected)
    assert [result.reason for result in results] == ["profile", "source_class", "secret", "metadata",
                                                     "source_class", "permissions", "unknown_field"]
    assert store.read_events() == []
    assert store.health()["rejected"] == len(rejected)
    blob = _bytes(store.path) if store.path.exists() else ""
    assert FAKE_GHP not in blob
    assert "full prompt text with spaces" not in blob

    # Unauthorized boards and mismatched pinned DB paths queue nothing.
    capture, env, root = _capture(exp, tmp_path / "scope", boards=["neo"])
    try:
        other = _board_path(root, "other")
        _make_board(root, "other")
        capture.env = {"HERMES_KANBAN_BOARD": "other", "HERMES_KANBAN_TASK": "t_synth",
                       "HERMES_KANBAN_RUN_ID": "2", "HERMES_KANBAN_DB": str(other)}
        capture.tool(tool_name="terminal", args={}, result="ok", session_id="sess-x", turn_id="turn-x",
                     tool_call_id="call-x", status="ok")
        capture.env = {"HERMES_KANBAN_BOARD": "neo", "HERMES_KANBAN_TASK": "t_synth",
                       "HERMES_KANBAN_RUN_ID": "2", "HERMES_KANBAN_DB": str(other)}
        capture.tool(tool_name="terminal", args={}, result="ok", session_id="sess-x", turn_id="turn-x",
                     tool_call_id="call-y", status="ok")
        capture.flush()
        assert capture.counters["queued"] == 0 and capture.queue.qsize() == 0
        capture.task_updated(task_id="t_synth", board="other", changed_fields=["body"])
        capture.flush()
        assert capture.counters["queued"] == 0
    finally:
        capture.close()


# -- independent permissions -------------------------------------------------------------------

def test_permissions_are_independent_evaluation_allowed_training_denied(exp, tmp_path):
    store = exp.ExperienceStore(tmp_path / "experience.sqlite3", "hermesbot")
    record = exp.make_event("tool.observed", source="post_tool_call", source_event_ref="eval-only",
                            profile_ref="hermesbot", permissions={"evaluation": "allowed",
                                                                  "training_capability": "denied"})
    assert store.ingest(record).status == "stored"
    row = store.read_events(source="post_tool_call")[0]
    assert row["learning_eligibility"] == "evaluation"
    assert exp.eligible(row, "evaluation") is True
    assert exp.eligible(row, "training_capability") is False
    assert exp.eligible(row, "training_personal") is False
    assert exp.eligible(row, "export") is False

    cap = exp.make_event("tool.observed", source="post_tool_call", source_event_ref="cap-only",
                         profile_ref="hermesbot", permissions={"evaluation": "denied",
                                                               "training_capability": "allowed"})
    assert store.ingest(cap).status == "stored"
    row = store.read_events(source="post_tool_call")[1]
    assert row["learning_eligibility"] == "training_capability"
    assert exp.eligible(row, "evaluation") is False
    assert exp.eligible(row, "training_capability") is True
    assert exp.eligible(row, "training_personal") is False

    export = exp.make_event("tool.observed", source="post_tool_call", source_event_ref="export-only",
                            profile_ref="hermesbot", permissions={"export": "allowed"})
    assert store.ingest(export).status == "stored"
    row = store.read_events(source="post_tool_call")[2]
    assert row["learning_eligibility"] == "excluded"
    assert exp.eligible(row, "export") is True and exp.eligible(row, "evaluation") is False


# -- retention, size limits, authorized deletion and key crypto-shred ----------------------------

def test_retention_size_limits_deletion_and_key_forget(exp, tmp_path):
    now = time.time()
    store = exp.ExperienceStore(tmp_path / "experience.sqlite3", "hermesbot")
    for index, age in enumerate((181, 10, 1)):
        event = exp.make_event("tool.observed", source="post_tool_call", source_event_ref=f"age-{index}",
                               profile_ref="hermesbot", observed_at=now - age * 86400,
                               metadata={"tool": "terminal", "result_class": "ok"})
        assert store.ingest(event).status == "stored"
    result = store.prune(now=now, retention_days=180, max_bytes=10_000_000)
    assert result["expired"] == 1
    assert {row["source_event_ref"] for row in store.read_events()} == {"age-1", "age-2"}

    # Byte cap removes the oldest records first.
    capped = exp.ExperienceStore(tmp_path / "capped.sqlite3", "hermesbot", max_bytes=1200)
    for index in range(2):
        event = exp.make_event("tool.observed", source="post_tool_call", source_event_ref=f"cap-{index}",
                               profile_ref="hermesbot", metadata={"tool": "terminal", "result_class": "ok"})
        assert capped.ingest(event).status == "stored"
    capped_events = capped.read_events()
    assert len(capped_events) == 1 and capped_events[0]["source_event_ref"] == "cap-1"
    assert capped.health()["bytes"] <= 1200

    # Authorized deletion: named task/run/board/time selectors only.
    deletion = exp.ExperienceStore(tmp_path / "delete.sqlite3", "hermesbot")
    for index, (task, run) in enumerate((("t_a", "1"), ("t_a", "2"), ("t_b", "1"))):
        event = exp.make_event("tool.observed", source="post_tool_call", source_event_ref=f"del-{index}",
                               profile_ref="hermesbot", board_ref="neo", task_ref=task, run_ref=run,
                               metadata={"tool": "terminal"})
        assert deletion.ingest(event).status == "stored"
    with pytest.raises(ValueError):
        deletion.delete_events()
    assert deletion.delete_events(task_ref="t_a") == 2
    assert {row["task_ref"] for row in deletion.read_events()} == {"t_b"}
    assert deletion.delete_events(run_ref="1") == 1
    assert deletion.read_events() == []
    out = exp.main(["health", "--store", str(deletion.path)])
    assert out == 0
    tainted = exp.ExperienceStore(tmp_path / "tainted.sqlite3", "hermesbot")
    assert tainted.ingest(exp.make_event(
        "source.used", source="post_tool_call:session_search", source_event_ref="taint-1",
        profile_ref="hermesbot", source_class="cross_profile_session", board_ref="neo",
        task_ref="t_a", run_ref="1", derived_from_classes=["cross_profile_session"])).status == "stored"
    assert tainted.delete_events(before=time.time() + 60) == 1
    assert tainted.read_events() == []

    # Key removal makes stored fingerprints unjoinable (crypto-shred).
    key_path = tmp_path / "fingerprints.key"
    fps = exp.KeyedFingerprints(key_path)
    first = fps.fp("session", "sess-two")
    assert stat.S_IMODE(key_path.stat().st_mode) & 0o077 == 0
    fps.forget()
    assert not key_path.exists()
    second = exp.KeyedFingerprints(key_path).fp("session", "sess-two")
    assert second != first and stat.S_IMODE(key_path.stat().st_mode) & 0o077 == 0


# -- invalidation references the original and never edits it ------------------------------------

def test_invalidation_references_original_and_never_edits_it(exp, tmp_path):
    store = exp.ExperienceStore(tmp_path / "experience.sqlite3", "hermesbot")
    original = exp.make_event("verification", source="kanban_task_completed", source_event_ref="orig-ref",
                              profile_ref="hermesbot", board_ref="neo", task_ref="t_synth", run_ref="2",
                              event_id="a" * 32, evidence_refs=["pr:UltraInstinct0x/hermes#124"],
                              metadata={"kind": "external", "verifier_class": "human", "evidence": "present"})
    assert store.ingest(original).status == "stored"
    snapshot = store.read_events()[0]
    bad = exp.make_event("invalidation", source="test", source_event_ref="bad-ref",
                         profile_ref="hermesbot")
    assert store.ingest(bad) == exp.IngestResult("rejected", "parent_event_ref")
    correction = exp.make_event("invalidation", source="test", source_event_ref="inv-ref",
                                profile_ref="hermesbot", parent_event_ref="a" * 32,
                                metadata={"reason": "late_test_failure"})
    assert store.ingest(correction).status == "stored"
    rows = store.read_events()
    assert len(rows) == 2
    assert rows[0] == snapshot
    assert rows[1]["event_type"] == "invalidation" and rows[1]["parent_event_ref"] == "a" * 32
    superseded = exp.make_event("superseded", source="test", source_event_ref="sup-ref",
                                profile_ref="hermesbot", parent_event_ref="a" * 32)
    assert store.ingest(superseded).status == "stored"
    assert store.read_events()[0] == snapshot


# -- task body revision, block, completion evidence hook builders --------------------------------

def test_task_update_block_and_completion_hook_builders(exp, tmp_path):
    capture, env, root = _capture(exp, tmp_path)
    try:
        capture.task_updated(task_id="t_synth", board="neo", run_id=2, changed_fields=["body"])
        capture.task_updated(task_id="t_synth", board="neo", run_id=2, changed_fields=["status"])
        with sqlite3.connect(_board_path(root, "neo")) as db:
            db.execute("UPDATE tasks SET block_kind='needs_input' WHERE id='t_synth'")
        capture.task_blocked(task_id="t_synth", board="neo", run_id=1,
                             reason="Goal-mode judge ruled the goal unachievable: private detail text")
        capture.task_completed(task_id="t_synth", board="neo", run_id=2, summary=SUMMARY)
        capture.flush()
    finally:
        capture.close()
    capture.thread.join(timeout=3)
    events = capture.store.read_events()
    body = _event(events, "task.body.revision")
    assert len(body) == 1
    body = body[0]
    assert body["source"] == "on_kanban_task_updated"
    assert body["occurred_at"] == 2100.0
    assert body["metadata"]["origin"] == "task_update"
    assert body["metadata"]["body_chars"] == len(BODY)
    assert len(body["metadata"]["body_fp"]) == 64
    assert body["metadata"]["changed_fields"] == ["body"]
    blocked = _event(events, "task.blocked")[0]
    assert blocked["run_ref"] == "1" and blocked["occurred_at"] == 1100.0
    assert blocked["metadata"]["reason_class"] == "judge-blocked"
    assert blocked["metadata"]["block_kind"] == "needs_input"
    verification = _event(events, "verification")[0]
    assert verification["metadata"]["evidence"] == "unknown"
    assert verification["evidence_refs"] == []
    blob = _bytes(capture.store.path)
    assert BODY not in blob and SUMMARY not in blob
    assert "private detail text" not in blob
    assert "private-block-reason-marker" not in blob


# -- rollback: flag off and store removal leave PR 1 and the receipts intact --------------------

def test_rollback_removes_store_and_leaves_receipts_intact(monkeypatch, exp, tmp_path):
    path = Path(__file__).resolve().parents[1] / "__init__.py"
    spec = importlib.util.spec_from_file_location("harness_exp_rollback", path,
                                                  submodule_search_locations=[str(path.parent)])
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    receipts = importlib.import_module("harness_exp_rollback.receipts")
    base = tmp_path / "data"
    base.mkdir()
    receipt_store = receipts.Receipts(base / "receipts.sqlite3")
    receipt = receipts.Receipt("chat", "account", "cursor", "key", "provenance", 1, 10.0, 100000.0)
    assert receipt_store.add(receipt)
    receipt_bytes = (base / "receipts.sqlite3").read_bytes()

    store = exp.ExperienceStore(base / "experience.sqlite3", "hermesbot")
    assert store.ingest(exp.make_event("tool.observed", source="post_tool_call", source_event_ref="r",
                                       profile_ref="hermesbot", metadata={"tool": "terminal"})).status == "stored"
    key = exp.KeyedFingerprints(base / "experience.key")
    key.fp("x")
    assert (base / "experience.sqlite3").exists() and (base / "experience.key").exists()

    # Rollback: flag off is covered above; here the separate store and key are removed by hand.
    (base / "experience.sqlite3").unlink()
    (base / "experience.key").unlink()
    assert not (base / "experience.sqlite3").exists() and not (base / "experience.key").exists()
    assert (base / "receipts.sqlite3").read_bytes() == receipt_bytes
    assert receipts.Receipts(base / "receipts.sqlite3").add(
        receipts.Receipt("tool-after", "a", "c", "k", "p", 0, 30.0, 100000.0)) is True
    with sqlite3.connect(base / "receipts.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 2
