"""PR 2a fixtures: promotion from chat, locked duplicate-safe create, goal_mode happy path, Stop,
permission denial, prerequisite edges and promotion lineage. Model-independent: no LLM is called.

Run from Tools/hermes-bot-harness with the Hermes Agent checkout on PYTHONPATH:
    HERMES_SOURCE=/path/to/hermes-agent pytest -q tests/test_work_routing.py
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import os
import sqlite3
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

HARNESS = Path(__file__).resolve().parents[1]
# Hooks PR 1 registers when autonomy observation is off (the pilot default).
PR1_HOOKS = {"post_gateway_admission", "pre_llm_call", "pre_tool_call", "post_tool_call",
             "transform_tool_result", "post_compaction"}


def _load_plugin(monkeypatch):
    path = HARNESS / "__init__.py"
    spec = importlib.util.spec_from_file_location("harness_wr_test", path, submodule_search_locations=[str(path.parent)])
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def env(monkeypatch, tmp_path):
    for key in list(os.environ):
        if key.startswith("HERMES_"):
            monkeypatch.delenv(key, raising=False)
    root = tmp_path / "hermes"
    home = root / "profiles" / "hermesbot"
    home.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(root))
    monkeypatch.setenv("HERMES_PROFILE", "hermesbot")
    try:
        from agent import delegation_context as dc

        dc._DELEGATED_CHILD_CONTEXT.set(False)
    except Exception:
        pass
    plugin = _load_plugin(monkeypatch)
    wr = importlib.import_module("harness_wr_test.work_routing")
    receipts = importlib.import_module("harness_wr_test.receipts")
    from hermes_cli.kanban_db_connect import connect

    conn = connect(board="default")
    conn.close()
    return SimpleNamespace(tmp=tmp_path, root=root, home=home, plugin=plugin, wr=wr, receipts=receipts,
                           board="default")


@pytest.fixture
def router(env, tmp_path):
    roots = tmp_path / "workspaces"
    roots.mkdir()
    policy = env.wr.Policy(enabled=True, profile="hermesbot", boards=("default",), profiles=("hermesbot",),
                           workers=("hermesbot",), tenants=(), workspace_roots=(roots.resolve(),), goal_max_turns=20)
    gaps = []
    r = env.wr.WorkRouter(policy, gap_sink=lambda field, task_id, key: gaps.append((field, task_id, key)))
    return r, gaps, roots


def caller(env, session="bot-chat-session", **envextra):
    return env.wr.Caller(profile="hermesbot", session_id=session, env=dict(envextra))


def db(env):
    from hermes_cli.kanban_db_connect import connect

    conn = connect(board=env.board)
    conn.row_factory = sqlite3.Row
    return conn


def counts(env):
    conn = db(env)
    try:
        return tuple(conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                     for t in ("tasks", "task_runs", "task_events"))
    finally:
        conn.close()


def promote(router, env, c=None, **over):
    args = dict(operation_key="op-weekly-report", title="Weekly report",
                body="Build the weekly report from the audit table.",
                acceptance_criteria=["Report file is written", "Numbers match the source table"],
                assignee="hermesbot", trigger="please build the weekly report")
    args.update(over)
    return router.promote(c or caller(env), **args)


def events(env, task_id, kind):
    conn = db(env)
    try:
        return [e for e in env.wr._kanban().list_events(conn, task_id) if e.kind == kind]
    finally:
        conn.close()


def promote_and_claim(router, env, key, **over):
    result = promote(router, env, operation_key=key, **over)
    kb = env.wr._kanban()
    conn = db(env)
    try:
        claimed = kb.claim_task(conn, result["task_id"], claimer="fixture-worker")
        assert claimed is not None
        return result["task_id"], kb.get_task(conn, result["task_id"]).current_run_id
    finally:
        conn.close()


def complete(env, task_id, run_id, result_text, metadata=None):
    kb = env.wr._kanban()
    conn = db(env)
    try:
        assert kb.complete_task(conn, task_id, result=result_text, summary=result_text,
                                expected_run_id=run_id, metadata=metadata or {"verification": "fixture passed"})
    finally:
        conn.close()


# -- happy path: card creation, continuation, lineage -----------------------------------------

def test_promotion_records_lineage_and_body_hash_without_reading_source_conversation(router, env):
    r, gaps, _ = router
    session = "bot-chat-session"
    manifest_ref = "a" * 64
    receipt_path = env.root / "plugin-data" / "hermes-bot-harness" / "hermesbot" / "receipts.sqlite3"
    store = env.receipts.Receipts(receipt_path)
    now = 1000.0
    store.add(env.receipts.Receipt("autonomy-manifest", env.receipts.opaque(session), manifest_ref,
                                   env.receipts.opaque("manifest", manifest_ref), "manifest", 0, now, now + 100))

    out = promote(r, env, c=caller(env, session), operation_key="op-lineage-1", title="Write the audit report",
                  body="Draft the report from the audit table.", acceptance_criteria=["Report exists", "Totals match"],
                  trigger="write the audit report", goal_mode=True, goal_max_turns=6, model="model-x",
                  provider="provider-y")
    assert out["ok"] and out["created"] and not out["duplicate"] and out["gaps"] == []

    kb = env.wr._kanban()
    conn = db(env)
    try:
        task = kb.get_task(conn, out["task_id"])
        assert "## Acceptance criteria" in task.body and "Totals match" in task.body
        assert task.goal_mode is True or task.goal_mode == 1
        assert task.goal_max_turns == 6
        row = conn.execute("SELECT payload FROM task_events WHERE task_id = ? AND kind = 'work_promoted'",
                           (out["task_id"],)).fetchone()
        record = json.loads(row["payload"])
    finally:
        conn.close()

    assert record["source_session_ref"] == env.receipts.opaque(session)
    assert session not in json.dumps(record)
    assert record["promotion_trigger"] == "write the audit report"
    assert record["body_sha256"] == hashlib.sha256(task.body.encode("utf-8")).hexdigest()
    assert record["worker_profile"] == "hermesbot"
    assert record["model_override"] == "model-x" and record["provider_override"] == "provider-y"
    assert record["goal_mode"] is True and record["goal_max_turns"] == 6
    assert record["parent_ids"] == [] and record["child_ids"] == []
    assert record["capability_manifest_ref"] == manifest_ref
    assert record["retry_outcome"] == "unknown" and record["completion_outcome"] == "unknown"
    assert record["unknown_refs"] == []
    assert gaps == []


def test_continuation_from_a_normal_chat_uses_the_same_tasks_id(router, env):
    r, _, _ = router
    out = promote(r, env, c=caller(env, "bot-chat-session"), operation_key="op-continue-1")
    task_id = out["task_id"]
    before = counts(env)

    cont = r.continue_card(caller(env, "normal-chat-session"), task_id=task_id, note="continue with the table totals",
                           trigger="continue the report", operation_key="op-continue-1")
    assert cont["ok"] and cont["continued"] and not cont["duplicate"]
    assert cont["task_id"] == task_id
    assert counts(env)[0] == before[0] == 1

    # Repeated continuation with the same operation key writes once.
    again = r.continue_card(caller(env, "normal-chat-session"), task_id=task_id, operation_key="op-continue-1")
    assert again["duplicate"] and not again["continued"]
    cont_events = events(env, task_id, "work_continued")
    assert len(cont_events) == 1
    payload = cont_events[0].payload if isinstance(cont_events[0].payload, dict) else json.loads(cont_events[0].payload)
    assert payload["source_session_ref"] == env.receipts.opaque("normal-chat-session")
    assert payload["operation_key"] == "op-continue-1"

    # Another board's board id lookup never finds the card by title or guess.
    with pytest.raises(env.wr.Refused) as exc:
        r.continue_card(caller(env, "normal-chat-session"), task_id="t_missing000")
    assert exc.value.code == "card"


def test_refs_unavailable_still_promotes_and_counts_the_gap(router, env):
    r, gaps, _ = router
    env.wr.GAP_COUNTS.clear()
    before_tasks = counts(env)[0]
    out = promote(r, env, c=caller(env, ""), operation_key="op-gaps-1", trigger="")
    assert out["ok"] and out["created"]
    assert counts(env)[0] == before_tasks + 1
    assert set(out["gaps"]) == {"source_session_ref", "promotion_trigger", "capability_manifest_ref"}
    rec = out["promotion_record"]
    assert rec["source_session_ref"] == "unknown"
    assert rec["promotion_trigger"] == "unknown"
    assert rec["capability_manifest_ref"] == "unknown"
    assert set(rec["unknown_refs"]) == set(out["gaps"])
    counted = {field for field, _, _ in gaps}
    assert counted == set(out["gaps"])
    for field in out["gaps"]:
        assert env.wr.GAP_COUNTS[field] >= 1


def test_promotion_keeps_only_the_asked_task_and_redacts_secrets(router, env):
    r, _, _ = router
    token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    out = promote(r, env, operation_key="op-redact-1", title=f"Rotate {token}",
                  body=f"Write the runbook. Do not paste {token} anywhere.",
                  acceptance_criteria=[f"Runbook hides {token}"],
                  trigger=f"please rotate {token} today")
    conn = db(env)
    try:
        task = env.wr._kanban().get_task(conn, out["task_id"])
        row = conn.execute("SELECT payload FROM task_events WHERE task_id = ? AND kind = 'work_promoted'",
                           (out["task_id"],)).fetchone()
    finally:
        conn.close()
    assert token not in (task.title + task.body)
    assert "ghp_" in task.body and "A1b2C3d4E5f6G7h8" not in task.body
    assert token not in row["payload"]
    # Body hash is over the stored redacted body at promotion.
    rec = json.loads(row["payload"])
    assert rec["body_sha256"] == hashlib.sha256(task.body.encode()).hexdigest()
    # The card holds the requested task only: the recorded body is the composed body, no session text.
    assert task.body.startswith("Write the runbook. Do not paste ghp_")
    assert "\n\n## Acceptance criteria\n- Runbook hides ghp_" in task.body
    assert rec["promotion_trigger"].startswith("please rotate ghp_")
    assert token not in rec["promotion_trigger"]


# -- duplicate safety: reconnect, concurrency, archived cards --------------------------------

def test_reconnect_replay_and_archived_card_do_not_create_a_second_card(router, env):
    r, _, _ = router
    first = promote(r, env, operation_key="op-dup-1")
    replay = promote(r, env, operation_key="op-dup-1", title="Different title is ignored on replay")
    assert replay["task_id"] == first["task_id"] and replay["duplicate"] and not replay["created"]
    assert counts(env)[0] == 1
    assert len(events(env, first["task_id"], "work_promoted")) == 1

    conn = db(env)
    try:
        assert env.wr._kanban().archive_task(conn, first["task_id"])
    finally:
        conn.close()
    after = promote(r, env, operation_key="op-dup-1")
    assert after["task_id"] == first["task_id"] and after["duplicate"] and not after["created"]
    assert counts(env)[0] == 1


def test_two_concurrent_promotions_one_card_one_run(router, env):
    r, _, _ = router
    barrier = threading.Barrier(2, timeout=10)

    def create(i):
        barrier.wait()
        return promote(r, env, c=caller(env, f"session-{i}"), operation_key="op-race-1")

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(create, [1, 2]))
    assert {x["task_id"] for x in results} == {results[0]["task_id"]}
    assert sorted(x["created"] for x in results) == [False, True]
    assert counts(env)[0] == 1
    task_id = results[0]["task_id"]
    assert len(events(env, task_id, "created")) == 1
    assert len(events(env, task_id, "work_promoted")) == 1

    # Native claim CAS: two concurrent claimers, one run, one claimed event.
    kb = env.wr._kanban()
    barrier2 = threading.Barrier(2, timeout=10)

    def claim(i):
        conn = db(env)
        try:
            barrier2.wait()
            return kb.claim_task(conn, task_id, claimer=f"worker-{i}") is not None
        finally:
            conn.close()

    with ThreadPoolExecutor(2) as pool:
        claimed = list(pool.map(claim, [1, 2]))
    assert sorted(claimed) == [False, True]
    conn = db(env)
    try:
        assert len(kb.list_runs(conn, task_id)) == 1
    finally:
        conn.close()
    assert len(events(env, task_id, "claimed")) == 1


# -- goal_mode happy path and Stop ------------------------------------------------------------

def test_goal_mode_fixture_card_finishes_through_kanban_complete_within_budget(router, env, monkeypatch):
    r, _, _ = router
    from hermes_cli import goals

    out = promote(r, env, operation_key="op-goal-1", goal_mode=True, goal_max_turns=4)
    task_id = out["task_id"]
    conn = db(env)
    try:
        kb = env.wr._kanban()
        assert kb.claim_task(conn, task_id, claimer="goal-worker") is not None
        task = kb.get_task(conn, task_id)
        run_id = task.current_run_id
        goal_text = "\n\n".join(p for p in (task.title, task.body) if p)
    finally:
        conn.close()

    judged = []
    completed_inside = {"turns": 0}

    def fake_judge(goal, response):
        judged.append((goal, response))
        return ("continue", "keep working", False, False, False)

    monkeypatch.setattr(goals, "judge_goal", fake_judge)
    blocked = []

    def run_turn(prompt):
        completed_inside["turns"] += 1
        complete(env, task_id, run_id, "Weekly report written to reports/weekly.md",
                 metadata={"verification": "4 fixture tests passed", "evidence": [{"kind": "artifact", "ref": "reports/weekly.md"}]})
        return {"response": "Called kanban_complete with the report evidence."}

    def status():
        c = db(env)
        try:
            return env.wr._kanban().goal_run_status(c, task_id, run_id)
        finally:
            c.close()

    result = goals.run_kanban_goal_loop(
        task_id=task_id, goal_text=goal_text, run_turn=run_turn,
        task_status_fn=status,
        block_fn=blocked.append, max_turns=4, first_response="started the report",
    )
    assert result["outcome"] == "completed_by_worker"
    assert result["turns_used"] == 2 <= 4
    assert blocked == []
    assert judged and judged[0][0] == goal_text
    assert "## Acceptance criteria" in judged[0][0] and "Numbers match the source table" in judged[0][0]
    conn = db(env)
    try:
        task = env.wr._kanban().get_task(conn, task_id)
        assert task.status == "done"
    finally:
        conn.close()
    assert len(events(env, task_id, "completed")) == 1

    assert env.wr.record_completion(board="default", task_id=task_id, run_id=run_id, summary="done")
    assert not env.wr.record_completion(board="default", task_id=task_id, run_id=run_id, summary="done")
    outcome = events(env, task_id, "work_promotion_outcome")
    assert len(outcome) == 1
    payload = outcome[0].payload if isinstance(outcome[0].payload, dict) else json.loads(outcome[0].payload)
    assert payload["completion_outcome"] == "completed"
    assert payload["retry_outcome"]["attempts"] == 1


def test_stop_has_no_automatic_continuation(router, env, monkeypatch):
    r, _, _ = router
    from hermes_cli import goals

    out = promote(r, env, operation_key="op-stop-1", goal_mode=True, goal_max_turns=5)
    task_id = out["task_id"]
    kb = env.wr._kanban()
    conn = db(env)
    try:
        assert kb.claim_task(conn, task_id, claimer="goal-worker") is not None
        run_id = kb.get_task(conn, task_id).current_run_id
        assert kb.reclaim_task(conn, task_id, reason="operator stop") is True
    finally:
        conn.close()

    turns = []

    def run_turn(prompt):
        turns.append(prompt)
        return {"response": "should never run"}

    def status():
        c = db(env)
        try:
            return kb.goal_run_status(c, task_id, run_id)
        finally:
            c.close()

    result = goals.run_kanban_goal_loop(
        task_id=task_id, goal_text="goal", run_turn=run_turn,
        task_status_fn=status,
        block_fn=lambda m: None, max_turns=5, first_response="first",
    )
    assert result["outcome"] == "stopped" and turns == []

    # Replay of the promotion returns the card untouched, flagged stopped.
    replay = promote(r, env, operation_key="op-stop-1")
    assert replay["duplicate"] and not replay["created"] and replay["stopped"] is True
    assert counts(env)[0] == 1
    with pytest.raises(env.wr.Refused) as exc:
        r.continue_card(caller(env), task_id=task_id, operation_key="op-stop-continue")
    assert exc.value.code == "stopped"



def test_only_an_operator_stop_counts_as_stopped(router, env):
    """Expired claims and reassignment also end a run as reclaimed; neither is a Stop."""
    r, _, _ = router
    kb = env.wr._kanban()

    # An expired claim the dispatcher released: the card goes on.
    stale_id, _ = promote_and_claim(r, env, "op-stale")
    conn = db(env)
    try:
        conn.execute("UPDATE tasks SET claim_expires = 1, worker_pid = NULL WHERE id = ?", (stale_id,))
        conn.commit()
        assert kb.release_stale_claims(conn) == 1
    finally:
        conn.close()
    assert promote(r, env, operation_key="op-stale")["stopped"] is False
    assert r.continue_card(caller(env), task_id=stale_id, operation_key="op-stale-go")["continued"] is True

    # Reassigned to another worker: reclaimed first, then assigned, still not stopped.
    moved_id, _ = promote_and_claim(r, env, "op-moved")
    conn = db(env)
    try:
        assert kb.reassign_task(conn, moved_id, "hermesbot", reclaim_first=True, reason="model broken") is True
    finally:
        conn.close()
    assert promote(r, env, operation_key="op-moved")["stopped"] is False
    assert r.continue_card(caller(env), task_id=moved_id, operation_key="op-moved-go")["continued"] is True

    # The operator's Stop (a manual reclaim) is.
    stop_id, _ = promote_and_claim(r, env, "op-stopped")
    conn = db(env)
    try:
        assert kb.reclaim_task(conn, stop_id, reason="operator stop") is True
    finally:
        conn.close()
    assert promote(r, env, operation_key="op-stopped")["stopped"] is True
    with pytest.raises(env.wr.Refused) as exc:
        r.continue_card(caller(env), task_id=stop_id, operation_key="op-stopped-go")
    assert exc.value.code == "stopped"

# -- permission denial (zero writes), parents and children -----------------------------------

def test_permission_and_scope_denials_write_nothing(router, env, tmp_path):
    r, _, roots = router
    base_counts = counts(env)
    bad_calls = []

    bad_calls.append(("profile", lambda: promote(r, env, c=env.wr.Caller(profile="other-bot", session_id="s"),
                                               operation_key="op-deny-profile")))
    bad_calls.append(("board", lambda: promote(r, env, operation_key="op-deny-board", board="other")))
    bad_calls.append(("assignee", lambda: promote(r, env, operation_key="op-deny-assignee", assignee="other-bot")))
    bad_calls.append(("workspace", lambda: promote(r, env, operation_key="op-deny-ws", workspace_kind="dir",
                                                    workspace_path=str(tmp_path / "outside"))))
    bad_calls.append(("workspace", lambda: promote(r, env, operation_key="op-deny-ws2", workspace_kind="dir",
                                                    workspace_path="relative/path")))

    restricted = env.wr.Policy(enabled=True, profile="hermesbot", boards=("default",), profiles=("hermesbot",),
                               workers=("hermesbot",), tenants=("goku",), workspace_roots=(roots.resolve(),))
    r2 = env.wr.WorkRouter(restricted)
    intruder = env.wr.Caller(profile="hermesbot", session_id="s", tenant="intruder")
    bad_calls.append(("tenant", lambda: promote(r2, env, c=intruder, operation_key="op-deny-tenant")))

    db_path = str(env.wr._expected_board_path("default"))
    stale = env.wr.Caller(profile="hermesbot", session_id="s",
                          env={"HERMES_KANBAN_TASK": "t_fake000", "HERMES_KANBAN_RUN_ID": "99",
                               "HERMES_KANBAN_BOARD": "default", "HERMES_KANBAN_DB": db_path})
    bad_calls.append(("card", lambda: promote(r, env, c=stale, operation_key="op-deny-run")))

    for code, call in bad_calls:
        with pytest.raises(env.wr.Refused) as exc:
            call()
        assert exc.value.code == code, (code, exc.value.code, exc.value.message)
        assert counts(env) == base_counts, f"{code} refusal wrote to the board"

    with pytest.raises(env.wr.Refused) as exc:
        r.continue_card(caller(env), task_id="t_doesnotexist")
    assert exc.value.code == "card"
    assert counts(env) == base_counts

    disabled = env.wr.WorkRouter(env.wr.Policy())
    with pytest.raises(env.wr.Refused) as exc:
        promote(disabled, env, operation_key="op-disabled")
    assert exc.value.code == "disabled"
    assert counts(env) == base_counts


def test_goal_subgoal_todo_edges_are_real_and_siblings_are_not_linked(router, env):
    r, _, _ = router
    # Native parents are prerequisites: the card named in parents must finish first.
    todo = promote(r, env, operation_key="op-chain-todo", title="Todo",
                   acceptance_criteria=["Result recorded"])["task_id"]
    subgoal = promote(r, env, operation_key="op-chain-sub", title="Subgoal", parents=[todo],
                      acceptance_criteria=["Todo is done with evidence"])["task_id"]
    goal = promote(r, env, operation_key="op-chain-goal", title="Goal", parents=[subgoal], goal_mode=True,
                   goal_max_turns=5, acceptance_criteria=["Subgoal is done with evidence"])["task_id"]
    kb = env.wr._kanban()
    conn = db(env)
    try:
        assert kb.get_task(conn, todo).status == "ready"
        assert kb.get_task(conn, subgoal).status == "todo"
        assert kb.get_task(conn, goal).status == "todo"
        assert kb.parent_ids(conn, subgoal) == [todo]
        assert kb.parent_ids(conn, goal) == [subgoal]
    finally:
        conn.close()

    # Siblings with no prerequisite are never linked just to group them.
    s1 = promote(r, env, operation_key="op-sib-1", title="Sibling one")["task_id"]
    s2 = promote(r, env, operation_key="op-sib-2", title="Sibling two")["task_id"]
    conn = db(env)
    try:
        assert kb.parent_ids(conn, s1) == [] and kb.parent_ids(conn, s2) == []
    finally:
        conn.close()

    tid, rid = todo, None
    conn = db(env)
    try:
        kb.claim_task(conn, todo, claimer="w"); rid = kb.get_task(conn, todo).current_run_id
    finally:
        conn.close()
    complete(env, todo, rid, "todo done")
    conn = db(env)
    try:
        assert kb.get_task(conn, subgoal).status == "ready"
        kb.claim_task(conn, subgoal, claimer="w"); rid = kb.get_task(conn, subgoal).current_run_id
    finally:
        conn.close()
    complete(env, subgoal, rid, "subgoal done")
    conn = db(env)
    try:
        assert kb.get_task(conn, goal).status == "ready"
    finally:
        conn.close()


def test_parent_with_two_children_checks_their_evidence_then_completes(router, env):
    r, _, _ = router
    # Children are the prerequisites; the upper card waits for both before it can run.
    c1 = promote(r, env, operation_key="op-child-a", title="Child A: totals",
                 acceptance_criteria=["Totals test passes"])["task_id"]
    c2 = promote(r, env, operation_key="op-child-b", title="Child B: charts",
                 acceptance_criteria=["Charts test passes"])["task_id"]
    parent = promote(r, env, operation_key="op-par", title="Ship the weekly report",
                     body="Collect both child results and check their evidence before completing.",
                     acceptance_criteria=["Both child cards are done with evidence", "Parent summary cites both"],
                     parents=[c1, c2], goal_mode=True, goal_max_turns=6)["task_id"]
    kb = env.wr._kanban()
    conn = db(env)
    try:
        assert set(kb.parent_ids(conn, parent)) == {c1, c2}
        assert kb.parent_ids(conn, c1) == [] and kb.parent_ids(conn, c2) == []
        assert kb.get_task(conn, c1).status == "ready" and kb.get_task(conn, c2).status == "ready"
        assert kb.get_task(conn, parent).status == "todo"
        # Each prerequisite records the edge to the dependent card; the dependent card's
        # promotion record lists the prerequisites it waits for.
        edges = env.wr.linked_children_events(conn, parent)
        assert edges == []
        for prerequisite in (c1, c2):
            linked = env.wr.linked_children_events(conn, prerequisite)
            assert [edge["child_task_id"] for edge in linked] == [parent]
            assert linked[0]["operation_key"] == "op-par"
        promoted = json.loads(conn.execute(
            "SELECT payload FROM task_events WHERE task_id = ? AND kind = 'work_promoted'", (parent,),
        ).fetchone()["payload"])
        assert promoted["parent_ids"] == [c1, c2]
    finally:
        conn.close()

    for child, evidence_ref, text in ((c1, "tests/test_totals.py", "totals pass"),
                                      (c2, "tests/test_charts.py", "charts pass")):
        conn = db(env)
        try:
            kb.claim_task(conn, child, claimer="child-worker")
            rid = kb.get_task(conn, child).current_run_id
        finally:
            conn.close()
        complete(env, child, rid, text, metadata={"verification": text, "evidence": [{"kind": "test", "ref": evidence_ref}]})
        conn = db(env)
        try:
            if child == c1:
                assert kb.get_task(conn, parent).status == "todo"
        finally:
            conn.close()

    conn = db(env)
    try:
        assert kb.get_task(conn, c1).status == "done" and kb.get_task(conn, c2).status == "done"
        assert kb.get_task(conn, parent).status == "ready"
        # The parent worker checks the children's native run evidence before completing.
        evidence_blob = json.dumps([run.metadata for run in kb.list_runs(conn, c1)] +
                                   [run.metadata for run in kb.list_runs(conn, c2)])
        assert "tests/test_totals.py" in evidence_blob and "tests/test_charts.py" in evidence_blob
        kb.claim_task(conn, parent, claimer="parent-worker")
        prun = kb.get_task(conn, parent).current_run_id
    finally:
        conn.close()
    complete(env, parent, prun, "Both children verified: totals pass (tests/test_totals.py) and charts pass "
             "(tests/test_charts.py).", metadata={"verification": "child evidence checked", "children": [c1, c2]})
    conn = db(env)
    try:
        assert kb.get_task(conn, parent).status == "done"
    finally:
        conn.close()


# -- plugin registration ----------------------------------------------------------------------

def test_plugin_registers_tools_skill_and_hook_only_when_enabled(monkeypatch, tmp_path):
    # Disabled (default) leaves the PR 1 hook set untouched.
    env_disabled = _plugin_ctx(monkeypatch, tmp_path / "off", {})
    mod = _load_plugin(monkeypatch)
    writer = mod.register(env_disabled["ctx"])
    try:
        assert env_disabled["tools"] == {}
        assert "kanban_task_completed" not in env_disabled["hooks"]
        # PR 1 observation stays armed whether work routing is on or off.
        assert set(env_disabled["hooks"]) == PR1_HOOKS
    finally:
        env_disabled["unload"][0]()
        writer.thread.join(timeout=2)

    env_on = _plugin_ctx(monkeypatch, tmp_path / "on", {
        "work_routing": {"enabled": True, "board": "default", "profiles": ["hermesbot"], "workers": ["hermesbot"]},
        "kanban_board": "default"})
    mod2 = _load_plugin(monkeypatch)
    writer2 = mod2.register(env_on["ctx"])
    try:
        assert set(env_on["tools"]) == {"work_promote", "work_continue"}
        assert set(env_on["hooks"]) == PR1_HOOKS | {"kanban_task_completed"}
        assert env_on["skills"]["work-routing"]["name"] == "work-routing"
        # Tool handler end to end through the plugin wiring (no model).
        out = json.loads(env_on["tools"]["work_promote"]({
            "operation_key": "op-plugin-1", "title": "Plugin card", "body": "Created through the plugin wiring.",
            "acceptance_criteria": ["Card exists"], "assignee": "hermesbot", "trigger": "make a card",
        }, session_id="plugin-session-1"))
        assert out["ok"] and out["created"] and out["task_id"].startswith("t_")
        again = json.loads(env_on["tools"]["work_continue"]({"task_id": out["task_id"], "note": "continue"},
                                                             session_id="plugin-session-2"))
        assert again["ok"] and again["task_id"] == out["task_id"]
        refused = json.loads(env_on["tools"]["work_promote"]({
            "operation_key": "op-plugin-bad", "title": "Bad", "body": "Out of scope.",
            "acceptance_criteria": ["x"], "assignee": "someone-else", "trigger": "x",
        }, session_id="plugin-session-1"))
        assert refused["ok"] is False and refused["code"] == "assignee"
    finally:
        env_on["unload"][0]()
        writer2.thread.join(timeout=2)


def _plugin_ctx(monkeypatch, root: Path, settings: dict):
    home = root / "profiles" / "hermesbot"
    home.mkdir(parents=True)
    for key in list(os.environ):
        if key.startswith("HERMES_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(root))
    monkeypatch.setenv("HERMES_PROFILE", "hermesbot")
    try:
        from agent import delegation_context as dc

        dc._DELEGATED_CHILD_CONTEXT.set(False)
    except Exception:
        pass
    from hermes_cli.kanban_db_connect import connect

    conn = connect(board="default")
    conn.close()
    hooks, tools, skills, unload = {}, {}, {}, []

    def register_tool(name, toolset, schema, handler, **kwargs):
        tools[name] = handler

    def register_skill(name, path, description="", frontmatter=None):
        skills[name] = {"path": str(path), "description": description, "name": (frontmatter or {}).get("name", name)}

    ctx = SimpleNamespace(profile_name="hermesbot", get_config=settings.get,
                          register_hook=lambda name, cb: hooks.__setitem__(name, cb),
                          register_tool=register_tool, register_skill=register_skill,
                          on_unload=unload.append, register_system_prompt_section=lambda *a: None)
    return {"ctx": ctx, "hooks": hooks, "tools": tools, "skills": skills, "unload": unload}
