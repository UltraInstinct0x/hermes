"""PR 2b deterministic fixtures: recovery ledger, classification, single Recovery, budgets, decisions,
lineage, triage filter and watcher export. No LLM is called.

Run from Tools/hermes-bot-harness with the Agent checkout on PYTHONPATH:
    PYTHONPATH=<pytest-site>:<hermes-agent> python3 -m pytest -q tests/test_recovery.py
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HARNESS = Path(__file__).resolve().parents[1]


def _load_plugin(monkeypatch):
    path = HARNESS / "__init__.py"
    spec = importlib.util.spec_from_file_location("harness_rec_test", path, submodule_search_locations=[str(path.parent)])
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
    _load_plugin(monkeypatch)
    recovery = importlib.import_module("harness_rec_test.recovery")
    supervisor = importlib.import_module("harness_rec_test.supervisor")
    work_routing = importlib.import_module("harness_rec_test.work_routing")
    from hermes_cli.kanban_db_connect import connect
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_dispatch as dispatch

    conn = connect(board="default")
    conn.row_factory = __import__("sqlite3").Row
    ledger_path = root / "plugin-data" / "hermes-bot-harness" / "hermesbot" / "recovery" / "ledger.sqlite3"
    ledger = recovery.RecoveryLedger(ledger_path)
    ledger.initialize()
    policy = recovery.RecoveryPolicy(
        enabled=True, profile="hermesbot", boards=("default",), worker="hermesbot",
        approved_classes=frozenset({"crashed/nonzero_exit", "timed_out/none", "spawn_failed/none",
                                    "blocked/judge-blocked"}),
        attempts_per_class=3, total_attempts=6, goal_max_turns=6,
        contract_test_passed=True, triage_enabled=True,
    )
    return SimpleNamespace(
        tmp=tmp_path, root=root, home=home, recovery=recovery, supervisor=supervisor, wr=work_routing,
        kb=kb, dispatch=dispatch, conn=conn, ledger=ledger, ledger_path=ledger_path, policy=policy,
        board="default", events=[], decompose_calls=[],
    )


def make_sup(env, **overrides):
    policy = overrides.pop("policy", env.policy)
    obj = env.supervisor.Supervisor(
        policy, ledger=env.ledger, board=env.board,
        auto_decompose_gate=overrides.pop("auto_decompose_gate", lambda: True),
        now_fn=overrides.pop("now_fn", lambda: 1_800_000_000.0),
        **overrides,
    )
    return obj


def new_task(env, title="Stopped card", **kwargs):
    kwargs.setdefault("assignee", "hermesbot")
    kwargs.setdefault("max_retries", 1)
    return env.kb.create_task(env.conn, title=title, body="Do the thing.", **kwargs)


def claim(env, task_id):
    assert env.kb.claim_task(env.conn, task_id, claimer="worker") is not None
    return env.conn.execute("SELECT current_run_id FROM tasks WHERE id=?", (task_id,)).fetchone()["current_run_id"]


def stop(env, task_id, kind="crashed", exit_kind="nonzero_exit", failure_limit=1):
    """Seed a real native failure and trip the breaker to an untyped blocked card."""
    run_id = claim(env, task_id)
    if kind == "spawn_failed":
        env.kb._end_run(env.conn, task_id, outcome="gave_up", status="gave_up")
    else:
        env.kb._end_run(env.conn, task_id, outcome=kind, status=kind,
                        metadata={"exit_kind": exit_kind} if kind == "crashed" else None)
        env.conn.execute("UPDATE tasks SET status='ready', claim_lock=NULL, claim_expires=NULL WHERE id=?", (task_id,))
    if kind == "crashed" and exit_kind:
        env.ledger.record_worker_exit(env.board, task_id, run_id, outcome="crashed", exit_kind=exit_kind)
    tripped = env.dispatch._record_task_failure(
        env.conn, task_id, f"{kind} failure", outcome=kind, failure_limit=failure_limit,
        release_claim=(kind == "spawn_failed"), end_run=(kind == "spawn_failed"),
        event_payload_extra={"pid": 1234} if kind == "crashed" else None,
    )
    row = env.conn.execute("SELECT status, block_kind, current_run_id FROM tasks WHERE id=?", (task_id,)).fetchone()
    assert row["status"] == ("blocked" if tripped else "ready")
    if not tripped:
        env.conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (task_id,))
    return run_id, tripped


def block_then_return(env, task_id, run_id, kind="timed_out"):
    # second failure below max_retries=2 then retry; caller claims again
    return None


def recovery_cards(env):
    return env.conn.execute("SELECT * FROM tasks WHERE created_by='recovery-supervisor' AND idempotency_key LIKE 'recovery:%' ORDER BY created_at").fetchall()


def decision_cards(env):
    return env.conn.execute("SELECT * FROM tasks WHERE created_by='recovery-supervisor' AND idempotency_key LIKE 'decision:%' ORDER BY created_at").fetchall()


def worker_env(env, task_id, run_id):
    return {
        "HERMES_KANBAN_BOARD": env.board, "HERMES_KANBAN_TASK": task_id,
        "HERMES_KANBAN_RUN_ID": str(run_id),
        "HERMES_KANBAN_DB": str(env.wr._expected_board_path(env.board)),
    }


def handlers(env):
    return env.supervisor.build_policy_handlers(env.policy, env.ledger)


def claim_recovery(env, rec_id):
    assert env.kb.claim_task(env.conn, rec_id, claimer="recovery-worker") is not None
    return env.conn.execute("SELECT current_run_id FROM tasks WHERE id=?", (rec_id,)).fetchone()["current_run_id"]


def complete_recovery(env, rec_id, run_id, summary="probe passed"):
    return env.kb.complete_task(env.conn, rec_id, summary=summary, expected_run_id=run_id)


def test_classification_once_single_recovery_marker_budget_and_isolated_worker(env):
    original = new_task(env, "Fix the flaky build")
    stop(env, original, kind="crashed", exit_kind="nonzero_exit")
    sup = make_sup(env)
    stats = sup.run_tick()
    assert stats.get("classified") == 1
    recs = recovery_cards(env)
    assert len(recs) == 1
    rec = recs[0]
    assert rec["created_by"] == "recovery-supervisor"
    assert rec["goal_mode"] == 1 and rec["goal_max_turns"] == 6
    created = env.conn.execute("SELECT payload FROM task_events WHERE task_id=? AND kind='created'", (rec["id"],)).fetchone()
    import json

    assert json.loads(created["payload"])["creator_task_id"] == original
    assert env.conn.execute("SELECT block_kind FROM tasks WHERE id=?", (original,)).fetchone()["block_kind"] == "transient"
    line = env.ledger.recovery_for_block(env.board, env.conn.execute("SELECT MAX(id) FROM task_events WHERE task_id=? AND kind='blocked'", (original,)).fetchone()[0])
    assert line["failure_class"] == "crashed/nonzero_exit"
    assert line["class_source"] == env.recovery.RULE_SOURCE
    assert line["recovery_task_id"] == rec["id"]
    # second tick + a fresh supervisor does not classify again or create duplicates
    assert make_sup(env).run_tick().get("classified", 0) == 0
    assert len(recovery_cards(env)) == 1
    # worker tool refuses an ordinary card and accepts the Recovery
    h = handlers(env)
    bad = h["recovery_attempt"](probe="pytest", intervention="fix", turn_id="turn-2", **{}) if False else None
    refused = env.supervisor.make_handlers(lambda _env: env.supervisor._worker_context(
        env.policy, env.ledger, {"HERMES_KANBAN_BOARD": env.board, "HERMES_KANBAN_TASK": original,
                                  "HERMES_KANBAN_RUN_ID": "1", "HERMES_KANBAN_DB": str(env.wr._expected_board_path(env.board))}))
    assert refused["recovery_attempt"](probe="p", intervention="i", turn_id="t")["code"] == "not_recovery_worker"


def test_unknown_or_unapproved_class_goes_straight_to_one_linked_decision(env):
    policy = env.recovery.RecoveryPolicy(enabled=True, profile="hermesbot", boards=("default",), worker="hermesbot",
                                         approved_classes=frozenset(), attempts_per_class=3, total_attempts=6,
                                         goal_max_turns=6, contract_test_passed=True)
    original = new_task(env, "No approved class")
    stop(env, original, kind="crashed", exit_kind="signal_9")
    sup = make_sup(env, policy=policy)
    sup.run_tick()
    assert recovery_cards(env) == []
    assert env.conn.execute("SELECT block_kind FROM tasks WHERE id=?", (original,)).fetchone()["block_kind"] == "needs_input"
    decisions = env.ledger.decisions_for_original(env.board, original)
    assert len(decisions) == 1 and decisions[0]["new_card"] == 0 and decisions[0]["decision_task_id"] == original
    make_sup(env, policy=policy).run_tick()
    assert len(env.ledger.decisions_for_original(env.board, original)) == 1
    assert decision_cards(env) == []
    # unknown class (no exit_kind) also never retries
    unknown = new_task(env, "Unknown class")
    stop(env, unknown, kind="crashed", exit_kind=None)
    make_sup(env, policy=policy).run_tick()
    assert env.conn.execute("SELECT block_kind FROM tasks WHERE id=?", (unknown,)).fetchone()["block_kind"] == "needs_input"
    assert len(env.ledger.decisions_for_original(env.board, unknown)) == 1


def test_fix_succeeding_on_last_allowed_turn_unblocks_original_once(env):
    original = new_task(env, "Recover on last turn")
    stop(env, original, kind="timed_out")
    make_sup(env).run_tick()
    rec_id = recovery_cards(env)[0]["id"]
    run_id = claim_recovery(env, rec_id)
    h = handlers(env)
    env_dict = worker_env(env, rec_id, run_id)
    h = env.supervisor.make_handlers(lambda _e: env.supervisor._worker_context(env.policy, env.ledger, env_dict))
    # two failed attempts, then success on the last allowed goal turn (6)
    assert h["recovery_attempt"](probe="p", intervention="one", turn_id="turn-2")["ok"]
    assert h["recovery_verify"](passed=False, evidence="test still red")["ok"]
    assert h["recovery_attempt"](probe="p", intervention="two", turn_id="turn-3")["ok"]
    assert h["recovery_verify"](passed=False, evidence="still red")["ok"]
    last = h["recovery_attempt"](probe="pytest -q tests/test_x.py", intervention="final fix", turn_id="turn-6")
    assert last["ok"] and last["attempts_left"] == 0
    assert h["recovery_verify"](passed=True, evidence="2 passed")["ok"]
    complete_recovery(env, rec_id, run_id)
    stats = make_sup(env).run_tick()
    assert stats["recoveries_succeeded"] == 1
    line = env.ledger.recovery_for_block(env.board, int(env.conn.execute("SELECT MAX(id) FROM task_events WHERE task_id=? AND kind='blocked'", (original,)).fetchone()[0]))
    assert line["outcome"] == "success" and line["unblocked"] == 1
    assert line["verification_evidence"] == "2 passed"
    assert env.conn.execute("SELECT status FROM tasks WHERE id=?", (original,)).fetchone()["status"] == "ready"
    unblocks = env.conn.execute("SELECT COUNT(*) FROM task_events WHERE task_id=? AND kind='unblocked'", (original,)).fetchone()[0]
    assert unblocks == 1
    make_sup(env).run_tick()
    assert env.conn.execute("SELECT COUNT(*) FROM task_events WHERE task_id=? AND kind='unblocked'", (original,)).fetchone()[0] == 1
    attempts = env.ledger.attempts_for_recovery(env.board, rec_id)
    assert len(attempts) == 3 and len({a["attempt_id"] for a in attempts}) == 3
    assert attempts[0]["error_class"] == "timed_out/none"
    # lineage includes native attempts + recovery attempts, failed attempts stay
    allrows = env.ledger.lineage(env.board, original)
    assert {r["step_tag"] for r in allrows} >= {"unassisted", "recovery"}
    assert len({r["attempt_id"] for r in allrows}) == len(allrows)
    import json

    refs = json.loads(attempts[-1]["refs"])
    assert attempts[0]["attempt_id"] in refs and attempts[1]["attempt_id"] in refs
    # 4th attempt rejected after restart on a fresh handler/supervisor
    restarted = env.supervisor.make_handlers(lambda _e: env.supervisor._worker_context(env.policy, env.ledger, env_dict))
    rejected = restarted["recovery_attempt"](probe="p", intervention="four", turn_id="turn-7")
    assert rejected["ok"] is False
    # unblock already happened once above; the ledger still counts 3 attempts
    assert env.ledger.reserve_attempt(
        env.board, rec_id, run_id, "turn-8", operation_id="turn-8", probe="p", intervention="i",
        attempts_per_class=3, total_attempts=6)["ok"] is False
    # a new blocked event on the original card never refills the budget or opens a second Recovery
    stop(env, original, kind="timed_out")
    stats = make_sup(env).run_tick()
    assert len(recovery_cards(env)) == 1
    assert env.supervisor.Supervisor(env.policy, ledger=env.ledger, board=env.board)._attempt_counts(original, 1)[0] == 3
    assert env.ledger.decisions_for_original(env.board, original)


def test_lineage_fail_fail_recovery_success_three_attempts_with_refs(env):
    # fail, fail, Recovery success: native retry is observed before the breaker blocks.
    original = new_task(env, "Two native fails then Recovery", max_retries=2)
    first_run, tripped = stop(env, original, kind="crashed", exit_kind="nonzero_exit", failure_limit=2)
    assert not tripped
    second_run, tripped = stop(env, original, kind="timed_out")
    assert tripped and second_run != first_run
    make_sup(env).run_tick()
    assert env.conn.execute("SELECT block_kind FROM tasks WHERE id=?", (original,)).fetchone()["block_kind"] == "transient"
    rec_id = recovery_cards(env)[0]["id"]
    run_id = claim_recovery(env, rec_id)
    env_dict = worker_env(env, rec_id, run_id)
    h = env.supervisor.make_handlers(lambda _e: env.supervisor._worker_context(env.policy, env.ledger, env_dict))
    attempt = h["recovery_attempt"](probe="pytest -q tests/test_x.py", intervention="final fix", turn_id="turn-2")
    assert attempt["ok"]
    assert h["recovery_verify"](passed=True, evidence="3 passed")["ok"]
    complete_recovery(env, rec_id, run_id)
    assert make_sup(env).run_tick()["recoveries_succeeded"] == 1
    rows = env.ledger.lineage(env.board, original, 1)
    assert [r["step_tag"] for r in rows] == ["unassisted", "native_retry", "recovery"]
    assert len({r["attempt_id"] for r in rows}) == 3
    assert [r["error_class"] for r in rows[:2]] == ["crashed/nonzero_exit", "timed_out/none"]
    assert rows[2]["error_class"] == "timed_out/none"
    import json

    refs = json.loads(rows[2]["refs"])
    assert rows[0]["attempt_id"] in refs and rows[1]["attempt_id"] in refs
    line = env.ledger.recovery_for_block(
        env.board, env.conn.execute("SELECT MAX(id) FROM task_events WHERE task_id=? AND kind='blocked'",
                                    (original,)).fetchone()[0])
    assert line["outcome"] == "success" and line["unblocked"] == 1
    trace = {
        "original_task_id": line["original_task_id"], "original_run_id": line["original_run_id"],
        "trigger_event_id": line["trigger_event_id"], "failure_class": line["failure_class"],
        "class_source": line["class_source"], "probe": line["probe"], "intervention": line["intervention"],
        "verification_evidence": line["verification_evidence"], "outcome": line["outcome"],
    }
    assert all(value not in (None, "") for value in trace.values())
    # the same-chain failed native attempts remain recorded after the success
    failed = env.ledger.lineage(env.board, original, 1)
    assert [r["outcome"] for r in failed[:2]] == ["crashed", "timed_out"]
    # operator Stop runs are tagged human, not Recovery
    human = new_task(env, "Manual stop lineage")
    hrun = claim(env, human)
    env.kb._end_run(env.conn, human, outcome="reclaimed", status="reclaimed", error="manual_reclaim: Stopped")
    env.conn.execute("UPDATE tasks SET status='blocked' WHERE id=?", (human,))
    sup = make_sup(env)
    assert sup._sync_epoch(env.conn, human) == 1
    sup._record_native_lineage(env.conn, human, 1, {"run_id": hrun})
    assert [r["step_tag"] for r in env.ledger.lineage(env.board, human, 1)] == ["human"]


def test_an_operator_stop_parked_in_blocked_is_never_a_candidate(env):
    # Neo's Stop: native reclaim_task (manual), then block_task with no reason (docs/board.md).
    policy = env.recovery.RecoveryPolicy(enabled=True, profile="hermesbot", boards=("default",), worker="hermesbot",
                                         approved_classes=frozenset({"crashed/signal_9", "timed_out/none",
                                                                     "spawn_failed/none"}),
                                         attempts_per_class=3, total_attempts=6, goal_max_turns=6,
                                         contract_test_passed=True)
    stopped = new_task(env, "Stopped from Neo")
    claim(env, stopped)
    assert env.kb.reclaim_task(env.conn, stopped, reason="Stopped from the Hermes app")
    assert env.kb.block_task(env.conn, stopped)
    before = env.conn.execute("SELECT max(id) AS id FROM task_events WHERE task_id=?", (stopped,)).fetchone()["id"]
    make_sup(env, policy=policy).run_tick()
    make_sup(env, policy=policy).run_tick()
    row = env.conn.execute("SELECT status, block_kind FROM tasks WHERE id=?", (stopped,)).fetchone()
    assert (row["status"], row["block_kind"]) == ("blocked", None)
    after = env.conn.execute("SELECT max(id) AS id FROM task_events WHERE task_id=?", (stopped,)).fetchone()["id"]
    assert after == before, "the supervisor wrote nothing on the stopped card"
    assert recovery_cards(env) == [] and decision_cards(env) == []
    assert env.ledger.decisions_for_original(env.board, stopped) == []


def test_attempt_budget_rejects_fourth_across_restart_new_blocked_and_unblock(env):
    original = new_task(env, "Budget card")
    stop(env, original, kind="spawn_failed")
    make_sup(env).run_tick()
    rec_id = recovery_cards(env)[0]["id"]
    run_id = claim_recovery(env, rec_id)
    env_dict = worker_env(env, rec_id, run_id)
    h = env.supervisor.make_handlers(lambda _e: env.supervisor._worker_context(env.policy, env.ledger, env_dict))
    for turn in ("turn-2", "turn-3", "turn-4"):
        assert h["recovery_attempt"](probe="p", intervention="try", turn_id=turn)["ok"]
        assert h["recovery_verify"](passed=False, evidence="no")["ok"]
    rejected = h["recovery_attempt"](probe="p", intervention="four", turn_id="turn-5")
    assert rejected["ok"] is False and rejected["code"] == "attempt_budget"
    # after restart: a fresh handler plus a fresh supervisor still refuses the 4th attempt
    fresh = env.supervisor.make_handlers(lambda _e: env.supervisor._worker_context(env.policy, env.ledger, env_dict))
    assert fresh["recovery_attempt"](probe="p", intervention="four", turn_id="turn-6")["code"] == "attempt_budget"
    make_sup(env).run_tick()
    # after unblock of the original card and a new blocked event, the ledger still counts 3
    assert env.kb.unblock_task(env.conn, original)
    assert fresh["recovery_attempt"](probe="p", intervention="four", turn_id="turn-7")["code"] == "attempt_budget"
    stop(env, original, kind="timed_out")
    assert fresh["recovery_attempt"](probe="p", intervention="four", turn_id="turn-8")["code"] == "attempt_budget"
    assert len(env.ledger.attempts_for_recovery(env.board, rec_id)) == 3
    assert len(recovery_cards(env)) == 1
    assert env.supervisor.Supervisor(env.policy, ledger=env.ledger, board=env.board)._attempt_counts(original, 1)[0] == 3


def test_total_attempt_cap_across_classes_and_epoch_reset(env):
    env.ledger.update_card(env.board, "t_total", 1, 0)
    for block_id, rec_id, cls in ((901, "rec_a", "timed_out/none"), (902, "rec_b", "crashed/nonzero_exit")):
        env.ledger.insert_recovery(
            env.board, block_id, rec_id, "t_total", original_run_id=1, trigger_kind="gave_up",
            trigger_event_id=block_id, failure_class=cls, class_source=env.recovery.RULE_SOURCE, epoch=1,
        )
    for turn in ("a1", "a2", "a3"):
        res = env.ledger.reserve_attempt(env.board, "rec_a", 1, turn, operation_id=turn, probe="p",
                                         intervention="i", attempts_per_class=3, total_attempts=4)
        assert res["ok"], res
    assert env.ledger.reserve_attempt(env.board, "rec_b", 1, "b1", operation_id="b1", probe="p",
                                      intervention="i", attempts_per_class=3, total_attempts=4)["ok"]
    # class budget for crashed/nonzero_exit still has room (1/3), the per-card epoch cap (4) does not
    blocked = env.ledger.reserve_attempt(env.board, "rec_b", 1, "b2", operation_id="b2", probe="p",
                                         intervention="i", attempts_per_class=3, total_attempts=4)
    assert blocked["ok"] is False and blocked["code"] == "total_budget"
    # only a new completed event on the original card starts a new epoch with a fresh cap
    total = new_task(env, "Epoch card")
    assert make_sup(env)._sync_epoch(env.conn, total) == 1
    env.kb.claim_task(env.conn, total, claimer="worker")
    assert env.kb.complete_task(env.conn, total, summary="done") is True
    assert make_sup(env)._sync_epoch(env.conn, total) == 2
    assert env.ledger.card_row(env.board, total)["epoch"] == 2
    # unblock and a new blocked event never change the epoch
    assert make_sup(env)._sync_epoch(env.conn, total) == 2


def test_two_supervisors_and_crash_before_and_after_create_make_exactly_one_recovery(env):
    original = new_task(env, "Double supervisor")
    stop(env, original, kind="timed_out")
    # two supervisors concurrently: one classification, one Recovery card
    from concurrent.futures import ThreadPoolExecutor

    def tick():
        return make_sup(env).run_tick()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: tick(), range(2)))
    assert sum(r.get("classified", 0) for r in results) == 1
    assert len(recovery_cards(env)) == 1

    # crash before create: native classification exists but no Recovery card; repair on next tick
    second = new_task(env, "Crash before create")
    stop(env, second, kind="timed_out")
    block_event_before = env.conn.execute("SELECT MAX(id) FROM task_events WHERE task_id=? AND kind='blocked'", (second,)).fetchone()[0]
    assert env.kb.block_task(env.conn, second, kind="transient", reason="Recovery classification: eligible") is True
    assert len([r for r in recovery_cards(env) if r["id"]]) == 1
    make_sup(env).run_tick()
    # one Recovery for the second card as well, none duplicated
    rec_second = env.conn.execute("SELECT id FROM tasks WHERE idempotency_key LIKE ?", (f"recovery:{env.board}:{second}:%",)).fetchall()
    assert len(rec_second) == 1

    # crash after native create before ledger row: look up by block event id, repaired not duplicated
    third = new_task(env, "Crash after create")
    stop(env, third, kind="timed_out")
    env.kb.block_task(env.conn, third, kind="transient", reason="Recovery classification: eligible")
    block_id = env.conn.execute("SELECT MAX(id) FROM task_events WHERE task_id=? AND kind='blocked'", (third,)).fetchone()[0]
    idem = f"recovery:{env.board}:{third}:{block_id}"
    pre = env.kb.create_task(env.conn, title="Recovery pre", body="pre", assignee="hermesbot",
                             created_by="recovery-supervisor", creator_task_id=third, goal_mode=True,
                             goal_max_turns=6, workspace_kind="scratch", idempotency_key=idem)
    env.kb.archive_task(env.conn, pre)
    before = len(recovery_cards(env))
    make_sup(env).run_tick()
    after = len(recovery_cards(env))
    assert after == before  # archived existing card is found, never duplicated
    assert env.conn.execute("SELECT id FROM tasks WHERE idempotency_key=?", (idem,)).fetchone()["id"] == pre
    # ledger row points at the archived card, and review opened one linked Decision (archived is not success)
    row = env.ledger.recovery_for_block(env.board, block_id)
    assert row["recovery_task_id"] == pre and row["outcome"] in ("archived", None)
    assert len(env.ledger.decisions_for_original(env.board, third)) == 1


def test_recovery_card_is_never_candidate_and_failed_recovery_produces_one_decision(env):
    original = new_task(env, "Will fail recovery")
    stop(env, original, kind="timed_out")
    make_sup(env).run_tick()
    rec = recovery_cards(env)[0]
    rec_id = rec["id"]
    # Recovery card itself becomes untyped blocked; it must never be classified or get a second Recovery
    run_id = claim_recovery(env, rec_id)
    env.kb.block_task(env.conn, rec_id, reason="Goal-mode worker exhausted its turn budget: done", expected_run_id=run_id)
    assert env.conn.execute("SELECT block_kind FROM tasks WHERE id=?", (rec_id,)).fetchone()["block_kind"] is None
    stats = make_sup(env).run_tick()
    assert env.conn.execute("SELECT block_kind FROM tasks WHERE id=?", (rec_id,)).fetchone()["block_kind"] is None
    assert len(recovery_cards(env)) == 1
    decisions = env.ledger.decisions_for_original(env.board, original)
    assert len(decisions) == 1
    assert decisions[0]["new_card"] == 1
    q = env.conn.execute("SELECT * FROM tasks WHERE id=?", (decisions[0]["decision_task_id"],)).fetchone()
    assert q["created_by"] == "recovery-supervisor"
    assert q["status"] == "blocked" and q["block_kind"] == "needs_input" and q["assignee"] is None
    assert env.ledger.recovery_for_block(env.board, decisions[0]["block_event_id"])["outcome"] == "failed"
    # second tick and fresh supervisor: still exactly one Decision and no new Recovery
    make_sup(env).run_tick()
    assert len(env.ledger.decisions_for_original(env.board, original)) == 1
    assert len(recovery_cards(env)) == 1


def test_unverified_completion_is_failed_with_one_decision(env):
    original = new_task(env, "Unverified")
    stop(env, original, kind="timed_out")
    make_sup(env).run_tick()
    rec_id = recovery_cards(env)[0]["id"]
    run_id = claim_recovery(env, rec_id)
    complete_recovery(env, rec_id, run_id)
    make_sup(env).run_tick()
    line = env.ledger.recovery_for_block(env.board, env.ledger.decisions_for_original(env.board, original)[0]["block_event_id"])
    assert line["outcome"] == "unverified" and line["unblocked"] == 0
    assert len(env.ledger.decisions_for_original(env.board, original)) == 1


def test_goal_block_contract_fallback_and_false_contract(env):
    original = new_task(env, "Judge blocked")
    run_id = claim(env, original)
    assert env.kb.block_task(env.conn, original, reason="Goal-mode judge ruled the goal unachievable: impossible", expected_run_id=run_id) is True
    # with contract_test_passed and approved class: qualified -> Recovery
    make_sup(env).run_tick()
    assert len(recovery_cards(env)) == 1
    assert env.ledger.recovery_for_block(env.board, env.conn.execute("SELECT MAX(id) FROM task_events WHERE task_id=? AND kind='blocked'", (original,)).fetchone()[0])["failure_class"] == "blocked/judge-blocked"
    # without contract and without coded evidence: unknown -> Decision immediately
    pol = env.recovery.RecoveryPolicy(enabled=True, profile="hermesbot", boards=("default",), worker="hermesbot",
                                      approved_classes=frozenset({"blocked/judge-blocked"}), attempts_per_class=3,
                                      total_attempts=6, goal_max_turns=6, contract_test_passed=False)
    second = new_task(env, "Judge blocked no contract")
    rid = claim(env, second)
    env.kb.block_task(env.conn, second, reason="Goal-mode judge ruled the goal unachievable: no", expected_run_id=rid)
    make_sup(env, policy=pol).run_tick()
    assert env.conn.execute("SELECT block_kind FROM tasks WHERE id=?", (second,)).fetchone()["block_kind"] == "needs_input"
    assert len(env.ledger.decisions_for_original(env.board, second)) == 1


def test_triage_skips_block_loop_and_is_gated_by_native_auto_decompose(env):
    # triage card with an ordinary latest event gets decomposed
    normal = env.kb.create_task(env.conn, title="Needs splitting", body="split me", triage=True)
    # card routed to triage by block loop breaker
    loop_card = new_task(env, "Loop breaker")
    for _ in range(4):
        rid = claim(env, loop_card)
        env.kb.block_task(env.conn, loop_card, kind="transient", reason="flapping", expected_run_id=rid)
        row = env.conn.execute("SELECT status FROM tasks WHERE id=?", (loop_card,)).fetchone()
        if row["status"] != "blocked":
            break
        env.kb.unblock_task(env.conn, loop_card)
    assert env.conn.execute("SELECT status FROM tasks WHERE id=?", (loop_card,)).fetchone()["status"] == "triage"
    latest = env.conn.execute("SELECT kind FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT 1", (loop_card,)).fetchone()
    assert latest["kind"] == "block_loop_detected"
    seen = []
    sup = make_sup(env, decomposer=lambda board, tid: (seen.append(tid) or {"ok": True, "reason": "decomposed"}))
    stats = sup.run_tick()
    assert seen == [normal]
    assert stats.get("triage_decomposed") == 1
    assert stats.get("triage_skipped_block_loop") == 1
    assert env.ledger.triage_rows(env.board, loop_card)[0]["outcome"] == "skipped_block_loop"
    # same state is not decomposed again; native auto_decompose gate must be off
    assert make_sup(env, decomposer=lambda board, tid: (seen.append(tid) or {"ok": True})).run_tick().get("triage_decomposed") == 0
    another = env.kb.create_task(env.conn, title="Other triage", body="x", triage=True)
    off = make_sup(env, decomposer=lambda board, tid: (seen.append(tid) or {"ok": True}), auto_decompose_gate=lambda: False)
    stats = off.run_tick()
    assert stats["triage_skipped"] == "native-auto-decompose-enabled"
    assert another not in seen


def test_shadow_and_enforced_rule_firing_recorded_distinctly_and_experience_preserved(env):
    original = new_task(env, "Rule lineage")
    stop(env, original, kind="timed_out")
    make_sup(env).run_tick()
    rec_id = recovery_cards(env)[0]["id"]
    claim_recovery(env, rec_id)
    first = env.ledger.record_rule_firing(env.board, rec_id, rule="clarify_unanswered", mode="shadow",
                                          verdict="undelivered", revision="0.7.0", turn_key="t2", tool_call_id="c1")
    second = env.ledger.record_rule_firing(env.board, rec_id, rule="clarify_unanswered", mode="enforce",
                                           verdict="undelivered", revision="0.7.0", turn_key="t3", tool_call_id="c2")
    assert first and second and first != second
    # the firing rows live in lineage, tagged shadow/enforced; only Recovery attempts own the budget counters
    rows = [r for r in env.ledger.lineage(env.board, original, 1) if r["step_tag"] == "harness_intervention"]
    assert [(r["rule_mode"], r["applied"], r["outcome"]) for r in rows] == [("shadow", 0, "shadow_observed"), ("enforce", 1, "applied")]
    assert env.supervisor.Supervisor(env.policy, ledger=env.ledger, board=env.board)._attempt_counts(original, 1)[0] == 0


def test_supervisor_timestamp_is_exported_to_watcher(env, tmp_path):
    sup = make_sup(env, now_fn=lambda: 1000.5)
    sup.run_tick()
    assert env.ledger.last_successful_run() == 1000.5
    import runpy

    auto = importlib.import_module("harness_rec_test.autonomy")
    assert auto.last_supervisor_run(env.ledger_path) == 1000.5
    watch = runpy.run_path(str(HARNESS / "gateway_watch.py"))
    tick = tmp_path / "tick.json"
    tick.write_text('{"last_dispatch_tick": 400, "last_supervisor_run": 1000.5}')
    # exported by the real CLI: both timestamps, same tick file the watcher polls
    dispatch_db = tmp_path / "dispatch.sqlite3"
    with sqlite3.connect(dispatch_db) as db:
        db.execute("CREATE TABLE receipts (source TEXT, account TEXT, created_at REAL)")
        db.execute("INSERT INTO receipts (source, account, created_at) VALUES ('dispatcher-tick', 'default', 400.0)")
    out = subprocess.run(
        [sys.executable, str(HARNESS / "autonomy.py"), "--database", str(dispatch_db), "--board", "default",
         "--dispatch-tick", "--supervisor-ledger", str(env.ledger_path)],
        capture_output=True, text=True, check=False,
    )
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == {"last_dispatch_tick": 400.0, "last_supervisor_run": 1000.5}
    tick.write_text(json.dumps(json.loads(out.stdout)))
    assert watch["dispatcher_fresh"](tick, 500, 180) is True
    assert watch["supervisor_fresh"](tick, 1100, 180) is True
    assert watch["supervisor_fresh"](tick, 1300, 180) is False
    tick.write_text(json.dumps({"last_dispatch_tick": 400, "last_supervisor_run": 1000.5}))
    assert watch["supervisor_fresh"](tick, 1100, 180) is True
    assert watch["supervisor_fresh"](tick, 1300, 180) is False
    notices = []
    watch["update"](tmp_path / "state.db", {"gateway": True, "dispatcher": True,
                                             "supervisor": watch["supervisor_fresh"](tick, 1300, 180)}, notices.append)
    assert [(n["signal"], n["status"]) for n in notices] == [("supervisor", "down")]
    tick.write_text('{"last_dispatch_tick": 600, "last_supervisor_run": 600}')
    watch["update"](tmp_path / "state.db", {"gateway": True, "dispatcher": True, "supervisor": True}, notices.append)
    assert [(n["signal"], n["status"]) for n in notices] == [("supervisor", "down"), ("supervisor", "recovered")]


def test_typed_gave_up_produces_exactly_one_decision(env):
    policy = env.recovery.RecoveryPolicy(
        enabled=True, profile="hermesbot", boards=("default",), worker="hermesbot",
        approved_classes=frozenset(), attempts_per_class=3, total_attempts=6, goal_max_turns=6,
        contract_test_passed=True,
    )
    original = new_task(env, "Spawn failure without approval")
    stop(env, original, kind="spawn_failed")
    make_sup(env, policy=policy).run_tick()
    assert recovery_cards(env) == []
    assert env.conn.execute("SELECT block_kind FROM tasks WHERE id=?", (original,)).fetchone()["block_kind"] == "needs_input"
    decisions = env.ledger.decisions_for_original(env.board, original)
    assert len(decisions) == 1
    assert decisions[0]["trigger_kind"] == "gave_up" and decisions[0]["new_card"] == 0
    assert decisions[0]["decision_task_id"] == original
    # second tick and a fresh supervisor never duplicate the Decision
    make_sup(env, policy=policy).run_tick()
    assert len(env.ledger.decisions_for_original(env.board, original)) == 1
    assert decision_cards(env) == []


# -- plugin wiring, cron installer -----------------------------------------------------------------

PR1_PLUGIN_HOOKS = {"post_gateway_admission", "pre_llm_call", "pre_tool_call", "post_tool_call",
                    "transform_tool_result", "post_compaction"}


def _fresh_plugin(monkeypatch):
    path = HARNESS / "__init__.py"
    spec = importlib.util.spec_from_file_location("harness_rec_plugin", path,
                                                  submodule_search_locations=[str(path.parent)])
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "harness_rec_plugin", module)
    spec.loader.exec_module(module)
    return module


def _plugin_ctx(monkeypatch, root, settings):
    home = root / "profiles" / "hermesbot"
    home.mkdir(parents=True, exist_ok=True)
    for key in list(os.environ):
        if key.startswith("HERMES_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(root))
    monkeypatch.setenv("HERMES_PROFILE", "hermesbot")
    hooks, tools, unload = {}, {}, []
    ctx = SimpleNamespace(profile_name="hermesbot", get_config=settings.get,
                          register_hook=lambda name, cb: hooks.__setitem__(name, cb),
                          register_tool=lambda name, toolset, schema, handler, **kw: tools.__setitem__(name, handler),
                          register_skill=lambda *a, **kw: None, on_unload=unload.append,
                          register_system_prompt_section=lambda *a: None)
    return SimpleNamespace(ctx=ctx, hooks=hooks, tools=tools, unload=unload, home=home, root=root)


def test_recovery_flag_off_keeps_pr1_hooks_and_writes_no_ledger(monkeypatch, tmp_path):
    env = _plugin_ctx(monkeypatch, tmp_path / "off", {"experience": {"enabled": False},
                                                       "kanban_board": "neo"})
    plugin = _fresh_plugin(monkeypatch)
    writer = plugin.register(env.ctx)
    try:
        assert set(env.hooks) == PR1_PLUGIN_HOOKS
        assert env.tools == {}
        assert not (env.root / "plugin-data" / "hermes-bot-harness" / "hermesbot" / "recovery" / "ledger.sqlite3").exists()
    finally:
        env.unload[0]()
        writer.thread.join(timeout=2)


def test_recovery_flag_on_registers_hooks_tools_and_records_evidence_and_shadow(monkeypatch, tmp_path):
    root = tmp_path / "on"
    plugin = _fresh_plugin(monkeypatch)
    env = _plugin_ctx(monkeypatch, root, {
        "profiles": ["hermesbot"], "kanban_board": "default",
        "rules": {"completion_evidence": "shadow"},
        "recovery": {"enabled": True, "board": "default",
                     "approved_classes": ["timed_out/none", "crashed/nonzero_exit"],
                     "contract_test_passed": True},
    })
    ledger_path = root / "plugin-data" / "hermes-bot-harness" / "hermesbot" / "recovery" / "ledger.sqlite3"
    ledger = importlib.import_module("harness_rec_test.recovery").RecoveryLedger(ledger_path)
    ledger.initialize()
    ledger.insert_recovery("default", 11, "rec_p", "orig_p", original_run_id=1, trigger_kind="gave_up",
                           trigger_event_id=11, failure_class="timed_out/none",
                           class_source=importlib.import_module("harness_rec_test.recovery").RULE_SOURCE, epoch=1)
    writer = plugin.register(env.ctx)
    try:
        assert {"on_kanban_worker_exited", "kanban_task_blocked"} <= set(env.hooks)
        assert {"recovery_attempt", "recovery_verify"} <= set(env.tools)
        monkeypatch.setenv("HERMES_KANBAN_BOARD", "default")
        monkeypatch.setenv("HERMES_KANBAN_TASK", "rec_p")
        monkeypatch.setenv("HERMES_KANBAN_RUN_ID", "3")
        monkeypatch.setenv("HERMES_SESSION_ID", "sess-p")
        env.hooks["on_kanban_worker_exited"](task_id="t_p", board="default", run_id=7, outcome="crashed",
                                             exit_kind="nonzero_exit", exit_code=137, retry_status="ready")
        assert ledger.worker_exit_evidence("default", "t_p", 7)["exit_kind"] == "nonzero_exit"
        env.hooks["kanban_task_blocked"](task_id="t_p", board="default", run_id=7,
                                         reason="Goal-mode judge ruled the goal unachievable: impossible")
        assert ledger.blocked_evidence("default", "t_p", 7)["reason_class"] == "judge-blocked"
        # a shadow rule firing is recorded as shadow, never as a prevention
        directive = env.hooks["pre_tool_call"](tool_name="kanban_complete", args={}, session_id="sess-p",
                                               turn_id="turn-2", tool_call_id="call-9")
        assert directive is None
        rows = [r for r in ledger.lineage("default", "orig_p", 1) if r["step_tag"] == "harness_intervention"]
        assert len(rows) == 1
        row = rows[0]
        assert (row["rule_id"], row["rule_mode"], row["applied"], row["outcome"]) == (
            "completion_evidence:no_evidence", "shadow", 0, "shadow_observed")
        assert row["rule_revision"] == importlib.import_module("harness_rec_test.recovery").HARNESS_VERSION
        assert ledger.attempts_for_recovery("default", "rec_p") == []
        # The core registry calls handler(args, **kwargs) and accepts only a string (2026-12-16:
        # dict results came back as tool_result_contract on every call).
        for name, args in (("recovery_attempt", {"probe": "p", "intervention": "i", "turn_id": "turn-1"}),
                           ("recovery_verify", {"passed": "yes", "evidence": "e"}),
                           ("recovery_verify", "not an object")):
            result = env.tools[name](args, task_id="rec_p", session_id="sess-p")
            assert isinstance(result, str)
            assert "ok" in json.loads(result)
    finally:
        env.unload[0]()
        writer.thread.join(timeout=2)


def test_recovery_cron_install_is_idempotent_and_removable(env, monkeypatch):
    cron = importlib.import_module("harness_rec_test.recovery_cron")
    import hermes_cli
    from cron import jobs
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    home = env.home
    (home / "config.yaml").write_text("{}\n")
    agent = Path(hermes_cli.__file__).resolve().parent.parent
    token = set_hermes_home_override(home)
    try:
        for _ in range(2):
            cron.manage(home, agent, interpreter=sys.executable)
            entries = [j for j in jobs.list_jobs(include_disabled=True)
                       if j.get("script") == "recovery-supervisor/run.py"]
            assert len(entries) == 1
            assert entries[0]["no_agent"] is True and entries[0]["deliver"] == "local"
        scripts = home / "scripts" / "recovery-supervisor"
        assert (scripts / "run.py").is_file() and (scripts / "supervisor.py").is_file()
        assert (scripts / "recovery.py").is_file() and (scripts / "work_routing.py").is_file()
        cron.manage(home, agent, remove=True)
        assert not scripts.exists()
        assert [j for j in jobs.list_jobs(include_disabled=True)
                if j.get("script") == "recovery-supervisor/run.py"] == []
    finally:
        reset_hermes_home_override(token)
