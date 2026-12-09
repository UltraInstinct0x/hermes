"""The adapter with fakes: gating, idempotency, cap, redaction before the call, vault and mem0 failure,
spool retry, hook behaviour, and that no content ever reaches the decisions log."""
from __future__ import annotations

import json
import os
import stat

import pytest

from support import GOOD_ANSWER, FakeLlm, FakeMem0, conversation, load_plugin, sub

core, adapters = sub("core"), sub("adapters")
DAY = "2026-10-13"


def notes(world):
    return sorted(p for p in world.vault.rglob("*.md"))


def log_text(world):
    path = world.home / "fabric" / "decisions.log"
    return path.read_text() if path.exists() else ""


def distil(world, sid="s1", reason="finalize", **kw):
    return world.fabric().distill(sid, reason, **kw)


def test_a_qualifying_session_writes_one_note_and_one_mem0_entry(world):
    world.make_db([("s1", "desktop")], conversation(5))
    out = distil(world, tag="fabric-plugin-test")
    assert out["status"] == "done" and out["vault"] and out["mem0"] and out["turns"] == 5
    (note,) = notes(world)
    assert note.parent.name == "hermesbot" and note.name == f"{out['date']}-fabric-plugin-decisions.md"
    text = note.read_text()
    assert text.startswith("---\nagent: hermesbot\n") and "fabric-plugin-test" in text.split("---")[1]
    ((facts, meta),) = world.mem0.added
    assert facts == ["The user wants session notes written automatically."]
    assert meta["session_note"] == "fabric-plugin-decisions" and meta["source"] == "fabric-plugin"
    assert meta["tag"] == "fabric-plugin-test" and world.mem0.infers == [True]
    request = world.llm.requests[0]
    assert request["task"] == "title_generation" and request["purpose"] == "hermes-bot-fabric.distill"


def test_second_run_is_idempotent_and_makes_no_model_call(world):
    world.make_db([("s1", "desktop")], conversation(5))
    first = distil(world)
    again = distil(world)
    assert first["status"] == "done" and again["status"] == "nothing_new"
    assert len(world.llm.requests) == 1 and len(notes(world)) == 1 and len(world.mem0.added) == 1


def test_new_messages_after_a_distillation_append_to_the_same_day_note(world):
    world.make_db([("s1", "desktop")], conversation(5))
    distil(world)
    world.make_db  # same db file: add rows
    import sqlite3
    conn = sqlite3.connect(world.home / "state.db")
    for _sid, role, content in conversation(5):
        conn.execute("INSERT INTO messages (session_id, role, content, timestamp) VALUES ('s1', ?, ?, 0)",
                     (role, content + " again"))
    conn.commit()
    conn.close()
    world.llm.answer = {**GOOD_ANSWER, "slug": "totally-different", "decided": ["A second decision"]}
    out = distil(world, reason="compaction")
    assert out["slug"] == "fabric-plugin-decisions"  # the session keeps its slug
    (note,) = notes(world)
    assert "## Update" in note.read_text() and "A second decision" in note.read_text()


@pytest.mark.parametrize("sessions,messages,status", [
    ([("s1", "desktop")], conversation(3), "trivial"),
    ([("s1", "cron")], conversation(8), "skipped_source"),
    ([("s1", "kanban")], conversation(8), "skipped_source"),
    ([("s1", "desktop")], [("s1", "user", "/compact"), ("s1", "assistant", "ok")] * 10, "trivial"),
    ([("s2", "desktop")], conversation(8), "no_session"),
])
def test_trivial_cron_slash_only_and_unknown_sessions_are_skipped_without_a_model_call(
        world, sessions, messages, status):
    world.make_db(sessions, messages)
    assert distil(world)["status"] == status
    assert world.llm.requests == [] and notes(world) == [] and world.mem0.added == []


def test_missing_state_db_is_a_quiet_status_not_an_exception(world):
    assert distil(world)["status"] == "state_unavailable"


def test_daily_cap_blocks_the_call_and_the_next_day_resets(world):
    world.ctx.settings["max_per_day"] = 1
    world.make_db([("a", "desktop"), ("b", "desktop")], conversation(5, "a") + conversation(5, "b"))
    assert distil(world, "a")["status"] == "done"
    assert distil(world, "b")["status"] == "capped" and len(world.llm.requests) == 1
    world.clock.t += 86400
    assert distil(world, "b")["status"] == "done"


def test_secrets_are_redacted_before_the_model_call_and_tool_rows_never_sent(world):
    rows = conversation(5)
    rows.insert(1, ("s1", "user", "my token is sk-abcdefghijklmnopqrstuvwx and mail me@example.com"))
    rows.insert(3, ("s1", "tool", "RAW TOOL OUTPUT should never be sent"))
    world.make_db([("s1", "desktop")], rows)
    distil(world)
    sent = json.dumps(world.llm.requests[0]["input"])
    assert "sk-abcdef" not in sent and "me@example" not in sent and "RAW TOOL OUTPUT" not in sent


def test_input_is_bounded(world):
    rows = []
    for i in range(120):
        rows += [("s1", "user", f"q{i} " + "x" * 3000), ("s1", "assistant", f"a{i} " + "y" * 3000)]
    world.make_db([("s1", "desktop")], rows)
    distil(world)
    body = json.loads(world.llm.requests[0]["input"][0]["text"])
    assert sum(len(l["text"]) for l in body["excerpt"]) <= 12000 and len(body["excerpt"]) <= 40


def test_model_error_spends_budget_logs_the_class_only_and_queues_a_retry(world):
    world.make_db([("s1", "desktop")], conversation(5))
    world.llm.error = RuntimeError("provider said: PRIVATE CONVERSATION TEXT")
    fabric = world.fabric()
    fabric.submit("s1", "finalize")
    assert fabric.drain() == 1
    assert "PRIVATE" not in log_text(world) and "RuntimeError" in log_text(world)
    ((_n, item),) = fabric.spool.items()
    assert item["kind"] == "distill" and item["attempts"] == 1 and item["not_before"] > world.clock.t
    assert fabric.drain() == 0  # backed off
    world.llm.error, world.clock.t = None, world.clock.t + 1000
    assert fabric.drain() == 1 and fabric.spool.items() == [] and len(notes(world)) == 1


def test_bad_model_answer_is_not_written(world):
    world.make_db([("s1", "desktop")], conversation(5))
    world.llm.answer = {"nope": 1}
    assert distil(world)["status"] == "llm_error" and notes(world) == []


def test_nothing_durable_advances_the_mark_and_writes_nothing(world):
    world.make_db([("s1", "desktop")], conversation(5))
    world.llm.answer = {**GOOD_ANSWER, "skip": True}
    assert distil(world)["status"] == "nothing_durable"
    assert distil(world)["status"] == "nothing_new" and notes(world) == [] and world.mem0.added == []


def test_vault_unreachable_spools_then_retry_delivers_once(world, tmp_path):
    world.make_db([("s1", "desktop")], conversation(5))
    world.ctx.settings["vault_dir"] = str(tmp_path / "missing-vault")
    fabric = world.fabric()
    out = fabric.distill("s1", "finalize")
    assert out["status"] == "spooled" and out["vault"] is False and out["mem0"] is True
    ((name, item),) = fabric.spool.items()
    assert item["kind"] == "deliver" and item["vault_done"] is False and item["mem0_done"] is True
    mode = stat.S_IMODE(os.stat(world.home / "fabric" / "spool" / name).st_mode)
    assert mode == 0o600
    (tmp_path / "missing-vault").mkdir()
    world.clock.t += 1000
    fabric.drain()
    assert fabric.spool.items() == [] and len(world.mem0.added) == 1
    assert len(list((tmp_path / "missing-vault").rglob("*.md"))) == 1


def test_mem0_down_spools_only_the_mem0_step(world):
    world.make_db([("s1", "desktop")], conversation(5))
    world.mem0.fail = True
    fabric = world.fabric()
    out = fabric.distill("s1", "finalize")
    assert out["vault"] is True and out["mem0"] is False and len(notes(world)) == 1
    world.mem0.fail, world.clock.t = False, world.clock.t + 1000
    fabric.drain()
    assert len(notes(world)) == 1 and len(world.mem0.added) == 1 and fabric.spool.items() == []


def test_spool_is_bounded_in_attempts_age_and_count(world):
    fabric = world.fabric()
    settings = fabric.settings()
    fabric.spool.put({"kind": "distill", "session": "gone", "attempts": 0, "not_before": 0}, keep=50)
    for _ in range(settings.spool_attempts):
        world.clock.t += 100000
        fabric.drain()
    assert fabric.spool.items() == []
    for i in range(10):
        fabric.spool.put({"kind": "distill", "session": f"s{i}"}, keep=3)
    assert len(fabric.spool.items()) == 3


def test_decisions_log_is_content_free_and_allow_listed(world):
    world.make_db([("s1", "desktop")], conversation(5))
    distil(world, tag="fabric-plugin-test")
    text = log_text(world)
    assert text
    for needle in ("question number", "answer number", "Use [[mem0]]", "session notes written", "Fabric plugin"):
        assert needle not in text
    for line in text.splitlines():
        assert set(json.loads(line)) <= adapters.FIELDS | {"ts", "pid", "kind"}
    assert '"model": "fake-aux-model"' in text and '"tokens": 777' in text


def test_vault_path_cannot_escape_the_root(world):
    vault = adapters.Vault(str(world.vault))
    with pytest.raises(adapters.VaultUnreachable):
        vault.write("../../escape.md", "x")
    vault.write("hermesbot/ok.md", "x")
    assert not [p for p in world.vault.rglob(".fabric-*")]


# ---- hooks -----------------------------------------------------------------------------------

def test_finalize_hook_queues_the_old_session_and_never_raises(world):
    world.make_db([("s1", "desktop")], conversation(5))
    fabric = world.fabric()
    assert fabric.on_finalize(session_id="new", old_session_id="s1", platform="telegram") is None
    ((_n, item),) = fabric.spool.items()
    assert item["session"] == "s1" and item["reason"] == "finalize"
    fabric.on_finalize(session_id="s1")  # same session again: still one item
    assert len(fabric.spool.items()) == 1
    fabric.on_finalize()
    fabric.on_finalize(session_id=None, old_session_id=None)


def test_compaction_hook_reacts_only_to_the_first_compression_attempt(world):
    fabric = world.fabric()
    fabric.on_aux_call(aux_task="title_generation", session_id="s1", retry_count=0, api_request_id="a1")
    fabric.on_aux_call(aux_task="compression", session_id="s1", retry_count=1, api_request_id="a2")
    assert fabric.spool.items() == []
    fabric.on_aux_call(aux_task="compression", session_id="s1", retry_count=0, api_request_id="a3",
                       request_messages=[{"role": "user", "content": "SECRET TRANSCRIPT"}])
    ((_n, item),) = fabric.spool.items()
    assert item["session"] == "s1" and item["reason"] == "compaction"
    assert "SECRET" not in log_text(world)


def test_compaction_without_a_turn_infers_the_single_active_session_or_drops(world):
    world.make_db([("s1", "desktop"), ("s2", "desktop")], [("s1", "user", "hi", world.clock.t - 30)])
    fabric = world.fabric()
    fabric.on_aux_call(aux_task="compression", retry_count=0, api_request_id="x1")
    assert [i["session"] for _n, i in fabric.spool.items()] == ["s1"]
    import sqlite3
    conn = sqlite3.connect(world.home / "state.db")
    conn.execute("INSERT INTO messages (session_id, role, content, timestamp) VALUES ('s2', 'user', 'hi', ?)",
                 (world.clock.t - 10,))
    conn.commit()
    conn.close()
    fabric.on_aux_call(aux_task="compression", retry_count=0, api_request_id="x2")
    assert len(fabric.spool.items()) == 1 and '"detail": "no_session"' in log_text(world)


def test_our_own_model_call_never_triggers_a_compaction_distillation(world):
    world.make_db([("s1", "desktop")], conversation(5))
    fabric = world.fabric()

    class Reentrant(FakeLlm):
        def complete_structured(self, **kw):  # the host would fire pre_auxiliary_call from inside
            fabric.on_aux_call(aux_task="compression", session_id="s1", retry_count=0, api_request_id="inner")
            return super().complete_structured(**kw)
    world.ctx.llm = Reentrant()
    fabric.distill("s1", "finalize")
    assert fabric.spool.items() == []


def test_hooks_never_raise_even_when_the_profile_is_unwritable(world, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the home should be")
    runtime = sub("runtime")
    fabric = runtime.Fabric(world.ctx, blocker / "profiles" / "x", clock=world.clock, background=False)
    fabric.on_finalize(session_id="s1")
    fabric.on_aux_call(aux_task="compression", session_id="s1", retry_count=0, api_request_id="z")
    assert fabric.distill("s1", "finalize")["status"] == "state_unavailable"


def test_background_worker_processes_the_queue_and_exits(world):
    import time
    world.make_db([("s1", "desktop")], conversation(5))
    runtime = sub("runtime")
    fabric = runtime.Fabric(world.ctx, world.home, clock=world.clock, background=True,
                            mem0_factory=lambda settings: world.mem0)
    fabric.on_finalize(session_id="s1")
    for _ in range(100):
        if fabric._thread is None and fabric.spool.items() == []:
            break
        time.sleep(0.05)
    assert len(notes(world)) == 1 and fabric._thread is None


def test_status_and_verify_report_without_content(world):
    world.make_db([("s1", "desktop")], conversation(5))
    fabric = world.fabric()
    fabric.distill("s1", "manual", tag="fabric-plugin-test")
    status = fabric.status()
    assert status["calls_today"] == 1 and status["mem0_agent_id"] == "hermesbot" and status["spool"] == {}
    found = fabric.verify("fabric-plugin-decisions")
    assert len(found["notes"]) == 1 and found["mem0_hits"] == [{"id": "m0", "chars": found["mem0_hits"][0]["chars"]}]
    assert "session notes written" not in json.dumps(found)


def test_dry_run_counts_and_calls_nothing(world):
    world.make_db([("s1", "desktop")], conversation(5))
    out = distil(world, dry=True)
    assert out["status"] == "dry" and out["turns"] == 5 and world.llm.requests == [] and notes(world) == []


def test_inference_only_inside_this_profiles_scope(world, monkeypatch):
    import sys
    import types
    world.make_db([("s1", "desktop")], [("s1", "user", "hi", world.clock.t - 30)])
    fabric = world.fabric()
    module = types.ModuleType("hermes_constants")
    monkeypatch.setitem(sys.modules, "hermes_constants", module)
    module.get_hermes_home_override = lambda: "/somewhere/else/profiles/default"
    fabric.on_aux_call(aux_task="compression", retry_count=0, api_request_id="o1")
    assert fabric.spool.items() == []
    module.get_hermes_home_override = lambda: str(world.home)
    fabric.on_aux_call(aux_task="compression", retry_count=0, api_request_id="o2")
    assert [i["session"] for _n, i in fabric.spool.items()] == ["s1"]


def test_plugin_works_on_the_profile_it_is_installed_in(tmp_path):
    pkg = load_plugin()
    assert pkg._install_home() is None  # the repo folder is not <profile>/plugins/<name>
    plugin_dir = tmp_path / "profiles" / "hermesbot" / "plugins" / "hermes-bot-fabric"
    plugin_dir.mkdir(parents=True)
    pkg.__file__ = str(plugin_dir / "__init__.py")
    try:
        assert pkg._install_home() == (tmp_path / "profiles" / "hermesbot").resolve()
    finally:
        pkg.__file__ = str(sub("core").__file__).replace("core.py", "__init__.py")


# ---- mem0 infer and its fallback -------------------------------------------------------------

def test_infer_false_setting_stores_verbatim(world):
    world.ctx.settings["mem0_infer"] = False
    world.make_db([("s1", "desktop")], conversation(5))
    distil(world)
    assert world.mem0.infers == [False]


def test_a_5xx_from_the_extractor_falls_back_to_verbatim_once(world):
    world.mem0.infer_error = adapters.Mem0Unavailable("http 502")
    world.make_db([("s1", "desktop")], conversation(5))
    out = distil(world)
    assert out["status"] == "done" and out["mem0"] is True and world.mem0.infers == [False]
    assert '"status": "infer_fallback"' in log_text(world) and '"infer": false' in log_text(world)


def test_other_mem0_errors_are_not_masked_by_the_fallback(world):
    world.mem0.infer_error = adapters.Mem0Unavailable("http 401")
    world.make_db([("s1", "desktop")], conversation(5))
    out = distil(world)
    assert out["status"] == "spooled" and out["mem0"] is False and world.mem0.added == []


# ---- periodic checkpoint (on_session_end fires after every turn) -----------------------------

def turn_end(fabric, sid="s1", **kw):
    fabric.on_turn_end(session_id=sid, completed=True, failed=False, interrupted=False, **kw)


def queued(fabric):
    return [(i["session"], i["reason"]) for _n, i in fabric.spool.items()]


def test_checkpoint_is_off_by_default_and_costs_nothing(world):
    world.make_db([("s1", "desktop")], conversation(5))
    fabric = world.fabric()
    for _ in range(100):
        turn_end(fabric)
    assert queued(fabric) == [] and fabric._turns == {}


def test_checkpoint_queues_once_every_n_turns_then_counts_again(world):
    world.ctx.settings["checkpoint_every_turns"] = 5
    world.make_db([("s1", "desktop")], [])
    fabric = world.fabric()
    for _ in range(4):
        turn_end(fabric)
    assert queued(fabric) == []
    turn_end(fabric)
    assert queued(fabric) == [("s1", "checkpoint")]
    for _n, _i in fabric.spool.items():
        fabric.spool.remove(_n)
    for _ in range(4):
        turn_end(fabric)
    assert queued(fabric) == []
    turn_end(fabric)
    assert queued(fabric) == [("s1", "checkpoint")]


def test_checkpoint_ignores_unfinished_failed_interrupted_and_exit_shaped_events(world):
    world.ctx.settings["checkpoint_every_turns"] = 1
    world.make_db([("s1", "desktop")], [])
    fabric = world.fabric()
    fabric.on_turn_end(session_id="s1", completed=False)
    fabric.on_turn_end(session_id="s1", completed=True, interrupted=True)
    fabric.on_turn_end(session_id="s1", completed=True, failed=True)
    fabric.on_turn_end(session_id="s1", reason="cli_close")
    fabric.on_turn_end(completed=True)
    fabric.on_turn_end()
    assert queued(fabric) == []


def test_checkpoint_seeds_from_state_db_after_the_high_water_mark(world):
    world.ctx.settings["checkpoint_every_turns"] = 6
    world.make_db([("s1", "desktop")], conversation(5))
    fabric = world.fabric()
    turn_end(fabric)  # 5 turns already waiting + this one reaches 6
    assert queued(fabric) == [("s1", "checkpoint")]
    for _n, _i in fabric.spool.items():
        fabric.spool.remove(_n)
    fabric.distill("s1", "checkpoint")
    restarted = world.fabric()  # a fresh process: nothing left after the high-water mark
    turn_end(restarted)
    assert queued(restarted) == [] and restarted._turns["s1"] == 1


def test_checkpoint_skips_cron_sessions_and_a_distillation_resets_the_counter(world):
    world.ctx.settings["checkpoint_every_turns"] = 2
    world.make_db([("c1", "cron"), ("s1", "desktop")], conversation(8, "c1") + conversation(8, "s1"))
    fabric = world.fabric()
    for _ in range(5):
        turn_end(fabric, "c1")
    assert queued(fabric) == [] and fabric._turns["c1"] == -1
    turn_end(fabric, "s1")
    assert queued(fabric) == [("s1", "checkpoint")]
    fabric.distill("s1", "checkpoint")
    assert fabric._turns["s1"] == 0


def test_checkpoint_distillation_obeys_the_cap_and_the_trivial_gate(world):
    world.ctx.settings.update(checkpoint_every_turns=1, max_per_day=0)
    world.make_db([("s1", "desktop")], conversation(5))
    fabric = world.fabric()
    turn_end(fabric)
    assert fabric.drain() == 1
    assert world.llm.requests == [] and notes(world) == [] and '"status": "capped"' in log_text(world)


def test_turn_end_settings_are_cached_for_a_minute(world):
    calls = []
    original = world.ctx.get_config
    world.ctx.get_config = lambda key, default=None: (calls.append(key), original(key, default))[1]
    fabric = world.fabric()
    turn_end(fabric)
    first = len(calls)
    for _ in range(10):
        turn_end(fabric)
    assert len(calls) == first
    world.clock.t += 61
    turn_end(fabric)
    assert len(calls) > first
