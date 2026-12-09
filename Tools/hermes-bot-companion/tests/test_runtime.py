"""The adapter: one tick against fake lanes, a fake chat store and a fake model."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from hashlib import sha256
from types import SimpleNamespace

import pytest

from support import HOUR, NOON, TZ, sub


class Clock:
    def __init__(self, now=NOON):
        self.now = now

    def __call__(self):
        return self.now


class FakeLane:
    def __init__(self, name="fake", probe="ready", results=None, polls=None):
        self.name, self._probe = name, probe
        self.results = list(results or [])
        self.polls = list(polls or [])
        self.sent = []

    def probe(self, home):
        return self._probe

    def deliver(self, home, message, delivery_id):
        self.sent.append((message, delivery_id))
        lanes = sub("lanes")
        return self.results.pop(0) if self.results else lanes.LaneResult("accepted", delivery_id)

    def poll(self, home, delivery_id):
        return self.polls.pop(0) if self.polls else None


@pytest.fixture
def env(tmp_path, monkeypatch):
    core, arming, rt = sub("core"), sub("arming"), sub("runtime")
    monkeypatch.setattr(arming, "process_start", lambda pid=None: "t")
    clock = Clock()
    chat = {"activity": core.Activity(last_activity_ts=NOON - 3 * HOUR, last_human_ts=NOON - 3 * HOUR),
            "tail": [{"role": "user", "text": "finish the report"}]}
    src = {"digests": {"memories/MEMORY.md": "d1"}, "schedule": [],
           "memory": [{"source": "MEMORY.md", "text": "report due Friday"}]}
    verdict = {"useful": True, "action": "ask"}
    asked = []

    def appraiser(request):
        asked.append(request)
        if isinstance(verdict, Exception):
            raise verdict
        return dict(verdict)

    lane = FakeLane()
    tidied = []

    def tidier(home, prompt, wake_id):
        tidied.append((prompt, wake_id))
        return sub("tidy").TidyResult("done", "stub")

    runtime = rt.Runtime(None, tmp_path, clock=clock, lanes=sub("lanes").LaneSet([lane]),
                         activity_reader=lambda home: (chat["activity"], chat["tail"]),
                         source_reader=lambda home: src, appraiser=appraiser, tidier=tidier)

    def arm():
        arming.stamp_gateway_owner(tmp_path)

    def enable():
        runtime.update_policy({"timezone": TZ})
        runtime.bind()
        runtime.update_policy({"enabled": True})
        # bind() set the anchor to "now"; put it before the quiet period like a long-bound chat
        runtime.store.update(lambda p, s: (p, setattr(s, "bound_at", NOON - 10 * HOUR)))

    class Env:
        pass
    e = Env()
    e.core, e.clock, e.chat, e.src, e.lane, e.runtime = core, clock, chat, src, lane, runtime
    e.arm, e.enable, e.asked, e.arming, e.tidied = arm, enable, asked, arming, tidied

    def set_verdict(v):
        nonlocal verdict
        verdict = v
    e.set_verdict = set_verdict
    e.state = lambda: runtime.store.load()[2]
    return e


def test_registration_alone_never_wakes_anything(env):
    env.enable()
    assert env.runtime.tick() == {"skipped": "not_armed"}
    assert env.lane.sent == []


@pytest.mark.parametrize(("revoked", "null_disabled"), [
    (False, False),
    (True, False),
    (False, True),
])
def test_harness_receipts_use_the_quiet_deduplicated_wake_path(env, tmp_path, monkeypatch, revoked, null_disabled):
    env.enable()
    env.arm()
    seen = env.clock.now - 360
    home = tmp_path / "profiles" / "hermesbot"
    env.runtime.home = home
    env.arming.stamp_gateway_owner(home)
    route = ["telegram", "chat", "sender"]
    settings = {"wake_chats": [route]}
    if revoked:
        settings["wake_chats"].clear()
    config = {"plugins": {"entries": {"hermes-bot-harness": {"settings": settings}}}}
    if null_disabled:
        config["plugins"]["disabled"] = None
    monkeypatch.setitem(sys.modules, "hermes_cli.config", SimpleNamespace(load_config_readonly=lambda: config))
    monkeypatch.setitem(sys.modules, "hermes_constants", SimpleNamespace(
        set_hermes_home_override=lambda path: path, reset_hermes_home_override=lambda path: None))
    provenance = "gateway-admitted:telegram:" + sha256(json.dumps(route, separators=(",", ":")).encode()).hexdigest()
    path = tmp_path / "plugin-data" / "hermes-bot-harness" / "hermesbot" / "receipts.sqlite3"
    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE receipts (id, source, importance, dedupe_key, created_at, expires_at, provenance)")
        db.executemany("INSERT INTO receipts VALUES (?,?,?,?,?,?,?)", [
            (1, "chat", 3, "receipt", seen, env.clock.now + HOUR, provenance),
            (2, "chat", 2, "irrelevant", seen, env.clock.now + HOUR, provenance),
            (3, "tool-after", 3, "tool", seen, env.clock.now + HOUR, "read"),
            (4, "chat", 3, "expired", seen, env.clock.now, provenance),
            (5, "chat", 3, "old-format", seen, env.clock.now + HOUR, "gateway-admitted:telegram"),
        ])
    if revoked:
        def seed(policy, state):
            assert env.core.admit_event(state, policy, "external_chat", "receipt", seen)
            state.nudges = 1
            state.last_nudge_ts = env.clock.now - 2.5 * HOUR
            return policy, None
        env.runtime.store.update(seed)
    env.runtime.tick()
    env.clock.now += 30
    env.runtime.tick()
    if revoked:
        assert not env.state().events
        assert not env.lane.sent
        return
    assert list(env.state().events) == [env.core.event_id("external_chat", "receipt")]
    assert len(env.lane.sent) == 1


def test_a_stamp_for_another_process_does_not_arm(env, tmp_path):
    env.enable()
    env.arm()
    marker = tmp_path / "companion" / "proactivity" / "gateway-owner.json"
    import json
    doc = json.loads(marker.read_text())
    marker.write_text(json.dumps({**doc, "pid": os.getpid() + 1}))
    assert env.runtime.tick() == {"skipped": "not_armed"}


def test_armed_but_disabled_does_nothing(env):
    env.arm()
    assert env.runtime.tick() == {"skipped": "disabled"}


def test_due_checkin_goes_to_the_lane_once_with_the_marker_prompt(env):
    env.enable()
    env.arm()
    out = env.runtime.tick()
    assert out == {"woke": "fake", "status": "accepted"}
    (message, delivery_id), = env.lane.sent
    assert message.startswith(env.core.MARKER) and "[SILENT]" in message
    assert len(delivery_id) == 32 and int(delivery_id, 16) >= 0   # a valid live-delivery id
    state = env.state()
    assert (state.nudges, state.wakes, state.last_wake["status"]) == (1, [NOON], "accepted")
    assert len(env.asked) == 1
    # a second tick (and a stale concurrent decision) must not deliver again
    assert env.runtime.tick() == {"waited": "in_flight"}
    assert len(env.lane.sent) == 1


def test_a_stale_decision_cannot_double_claim(env):
    env.enable()
    env.arm()
    policy, _, state = env.runtime.store.load()
    stale = env.core.decide(policy, state, env.chat["activity"], NOON)
    assert stale.action == "wake"
    env.runtime.tick()
    assert env.runtime._claim(NOON, stale, lambda s, d: pytest.fail("claimed twice")) is False


def test_negative_appraisal_leaves_the_chat_alone_and_spends_no_budget(env):
    env.enable()
    env.arm()
    env.set_verdict({"useful": False, "action": "ask"})
    assert env.runtime.tick() == {"skipped": "not_worth_waking"}
    assert env.lane.sent == []
    state = env.state()
    assert state.wakes == [] and state.nudges == 1 and state.last_skip["reason"] == "not_worth_waking"
    assert env.runtime.tick() == {"waited": "not_due"}      # the back-off moved on


def test_appraisal_failure_is_quiet_and_advances_the_schedule(env):
    env.enable()
    env.arm()
    env.set_verdict(RuntimeError("provider down"))
    assert env.runtime.tick() == {"skipped": "appraisal_error"}
    assert env.lane.sent == [] and env.state().nudges == 1


def test_no_evidence_skips_the_model_call_and_stays_silent(env):
    env.enable()
    env.arm()
    env.src["memory"], env.chat["tail"] = [], []
    assert env.runtime.tick() == {"skipped": "not_worth_waking"}
    assert env.asked == []


def test_appraisal_can_be_turned_off_by_the_operator(env):
    env.enable()
    env.arm()
    env.runtime.update_policy({"appraise": False})
    assert env.runtime.tick()["woke"] == "fake" and env.asked == []


def test_nobody_may_write_while_someone_else_owns_the_chat(env):
    env.enable()
    env.arm()
    env.lane._probe = "busy_elsewhere"
    assert env.runtime.tick() == {"waited": "busy_elsewhere"}
    state = env.state()
    assert state.wakes == [] and state.nudges == 0 and state.last_skip["reason"] == "busy_elsewhere"
    env.lane._probe = "ready"
    assert env.runtime.tick()["woke"] == "fake"      # retried at once when the owner goes away


def test_no_lane_means_no_claim(env):
    env.enable()
    env.arm()
    env.lane._probe = "unavailable"
    assert env.runtime.tick() == {"waited": "unavailable"}
    assert env.state().nudges == 0


def test_accepted_delivery_settles_on_a_later_tick(env):
    lanes = sub("lanes")
    env.enable()
    env.arm()
    env.lane.polls = [lanes.LaneResult("accepted", "x"), lanes.LaneResult("settled", "x", reply="Report due Friday, want a draft?")]
    env.runtime.tick()
    env.clock.now += 60
    env.runtime.tick()
    assert env.state().last_wake["status"] == "accepted"
    env.clock.now += 60
    env.runtime.tick()
    assert env.state().last_wake["status"] == "settled" and env.state().last_result == "settled"


def test_silent_reply_is_recorded_as_silence(env):
    lanes = sub("lanes")
    env.enable()
    env.arm()
    env.lane.results = [lanes.LaneResult("settled", "x" * 32, reply="[SILENT]")]
    env.runtime.tick()
    assert env.state().last_wake["status"] == "silent"
    assert env.state().last_result == "silent"


def test_failed_delivery_still_moves_the_schedule_and_budget(env):
    lanes = sub("lanes")
    env.enable()
    env.arm()
    env.lane.results = [lanes.LaneResult("failed", "x" * 32, detail="exit code 1")]
    env.runtime.tick()
    state = env.state()
    assert state.last_wake["status"] == "failed" and state.wakes == [NOON] and state.nudges == 1


def test_a_lost_claim_becomes_uncertain_and_is_not_retried(env):
    env.enable()
    env.arm()
    env.runtime.tick()                                   # accepted, never settles
    env.clock.now += env.core.ACCEPTED_CAP_SECONDS + 10
    env.runtime.tick()
    assert env.state().last_wake["status"] == "uncertain"
    assert len(env.lane.sent) == 1


def test_operator_wake_request_skips_the_schedule_and_the_appraisal(env):
    env.enable()
    env.arm()
    env.chat["activity"] = env.core.Activity(last_activity_ts=NOON - 600, last_human_ts=NOON - 600)
    env.set_verdict({"useful": False, "action": "ask"})
    assert env.runtime.tick() == {"waited": "not_due"}
    env.runtime.request_wake()
    assert env.runtime.tick()["woke"] == "fake" and env.asked == []
    assert env.state().force_next is False


def test_busy_chat_is_never_interrupted(env):
    env.enable()
    env.arm()
    env.chat["activity"] = env.core.Activity(last_activity_ts=NOON - 30, last_human_ts=NOON - 30,
                                             busy=True, busy_ts=NOON - 30)
    assert env.runtime.tick() == {"waited": "busy"}


def test_unreadable_chat_store_means_do_not_wake(env):
    env.enable()
    env.arm()

    def broken(home):
        raise OSError("database is locked")
    env.runtime.activity_reader = broken
    assert env.runtime.tick() == {"skipped": "unreadable"}
    assert env.lane.sent == []


def test_context_change_while_idle_becomes_an_event_that_shortens_the_wait(env):
    env.enable()
    env.arm()
    env.runtime.update_policy({"appraise": False})
    env.runtime.tick()                                  # first wake; baselines the digest
    env.lane.results = []
    env.clock.now += 1 * HOUR                           # quiet since the check-in, 3 unanswered soon
    env.chat["activity"] = env.core.Activity(last_activity_ts=env.clock.now - 3 * HOUR,
                                             last_human_ts=NOON - 3 * HOUR)
    env.src["digests"] = {"memories/MEMORY.md": "d2"}   # a cron job rewrote MEMORY.md while idle
    env.runtime.tick()
    events = list(env.state().events.values())
    assert len(events) == 1 and events[0]["status"] == "pending"


def test_the_bots_own_memory_writes_during_activity_do_not_trigger_events(env):
    env.enable()
    env.arm()
    env.runtime.update_policy({"appraise": False})
    env.chat["activity"] = env.core.Activity(last_activity_ts=NOON - 30, last_human_ts=NOON - 30)
    env.runtime.tick()
    env.src["digests"] = {"memories/MEMORY.md": "changed-in-conversation"}
    env.runtime.tick()
    assert env.state().events == {}
    assert env.state().digests["memories/MEMORY.md"] == "changed-in-conversation"


def test_a_future_notice_lane_plugs_in_without_touching_the_runtime(env):
    notice = FakeLane(name="notice")
    env.runtime.lanes.register(notice, first=True)
    env.enable()
    env.arm()
    assert env.runtime.tick() == {"woke": "notice", "status": "accepted"}
    assert env.lane.sent == [] and len(notice.sent) == 1


def test_heartbeat_makes_the_cli_view_honestly_armed(env, tmp_path):
    env.enable()
    env.arm()
    assert env.runtime.snapshot()["arming"]["reason"] == "marker_without_heartbeat"
    env.runtime.tick()
    assert env.runtime.snapshot()["arming"]["armed"] is True


def test_snapshot_names_the_exact_blocker(env):
    env.enable()
    snap = env.runtime.snapshot()
    assert snap["decision"]["reason"] == "due" and snap["bound"] and snap["enabled"]
    env.runtime.update_policy({"enabled": False})
    assert env.runtime.snapshot()["decision"]["reason"] == "disabled"


def test_bind_needs_a_bot_chat_and_enabling_is_a_separate_step(env):
    env.chat["activity"] = env.core.Activity(exists=False)
    with pytest.raises(ValueError, match="no Bot Chat"):
        env.runtime.bind()
    env.chat["activity"] = env.core.Activity(last_activity_ts=NOON, last_human_ts=NOON)
    env.runtime.bind()
    policy, _, state = env.runtime.store.load()
    assert state.bound and policy.enabled is False
    env.runtime.unbind()
    assert env.state().bound is False


def test_closed_runtime_does_not_tick(env):
    env.runtime.close()
    assert env.runtime.tick() == {"skipped": "busy"}   # closed runtimes do nothing


def test_appraisal_task_is_operator_only_validated_and_defaults_to_main_model(env):
    assert env.runtime.store.load()[0].appraisal_task == ""
    for bad in ("Approval", "has space", "x" * 41, 3, "../x"):
        with pytest.raises(ValueError):
            env.runtime.update_policy({"appraisal_task": bad})
    assert env.runtime.update_policy({"appraisal_task": "approval"}).appraisal_task == "approval"
    assert "appraisal_task" not in env.core.TOOL_FIELDS


def test_dry_run_appraisal_reports_task_and_claims_nothing(env):
    env.runtime.update_policy({"appraisal_task": "approval"})
    env.runtime.appraiser.last_call = {"model": "m-1", "tokens": 321}
    out = env.runtime.dry_run_appraisal()
    assert out == {"dry_run": True, "verdict": {"useful": True, "action": "ask"}, "task": "approval",
                   "model": "m-1", "tokens": 321}
    assert env.asked[0]["task"] == "approval"
    assert env.lane.sent == [] and env.state().last_wake is None
    log = env.runtime.decisions.path.read_text()
    assert '"model": "m-1"' in log and '"tokens": 321' in log and "finish the report" not in log


def test_llm_appraiser_records_model_and_tokens_for_the_log():
    rt = sub("runtime")

    class Usage:
        total_tokens = 412

    class Result:
        content_type, parsed, model, usage = "json", {"useful": False, "action": "ask"}, "deepseek-x", Usage()

    class Llm:
        def complete_structured(self, **kw):
            self.kw = kw
            return Result()

    class Ctx:
        llm = Llm()
    run = rt.llm_appraiser(Ctx)
    assert run({"task": "approval"}) == {"useful": False, "action": "ask"}
    assert run.last_call == {"model": "deepseek-x", "tokens": 412}
    assert Ctx.llm.kw == {"task": "approval"}


# ---- weak wake: the 2026-10-10 07:02 check-in -------------------------------------------------


def test_cron_job_edits_alone_never_restart_the_escalation(env, tmp_path):
    """Other workers renamed/toggled cron jobs while the owner was away. With the real source reader
    that must neither admit an event nor pull the wait back to the base interval."""
    import json
    (tmp_path / "cron").mkdir()
    (tmp_path / "memories").mkdir()
    (tmp_path / "memories" / "MEMORY.md").write_text("report due Friday")
    jobs = tmp_path / "cron" / "jobs.json"
    jobs.write_text(json.dumps({"jobs": [{"name": "audit", "enabled": True, "schedule": "0 9 * * *"}]}))
    env.runtime.source_reader = sub("sources").collect
    env.enable()
    env.arm()
    env.runtime.update_policy({"appraise": False})
    env.runtime.tick()                                   # first wake: nudges 0 -> 1
    # two unanswered check-ins so far: the next wait is 2h * 2**2 = 8h
    env.runtime.store.update(lambda p, s: (p, setattr(s, "nudges", 2)))
    env.chat["activity"] = env.core.Activity(last_activity_ts=NOON - 3 * HOUR, last_human_ts=NOON - 9 * HOUR)
    env.clock.now = NOON + 3 * HOUR                      # long past debounce, quiet, in the window
    jobs.write_text(json.dumps({"jobs": [
        {"name": "audit-v2", "enabled": False, "schedule": "0 9 * * *"},
        {"name": "fabric-doctor", "enabled": True, "schedule": "*/30 * * * *"}]}))
    out = env.runtime.tick()
    assert out == {"waited": "not_due"}
    state = env.state()
    assert state.events == {} and "cron/jobs.json" not in state.digests
    assert len(env.lane.sent) == 1                       # nothing was woken by the job edits
    # a real memory change while idle still counts, and only that shortens the wait
    (tmp_path / "memories" / "MEMORY.md").write_text("report due Friday; owner asked for a draft")
    env.clock.now += 10 * 60
    env.runtime.tick()
    assert [e["kind"] for e in env.state().events.values()] == ["context_changed"]


def test_a_stale_jobs_digest_from_the_old_build_is_dropped(env):
    env.enable()
    env.arm()
    env.runtime.store.update(lambda p, s: (p, s.digests.update({"cron/jobs.json": "old"})))
    env.runtime.tick()
    assert "cron/jobs.json" not in env.state().digests


def test_the_appraisal_gate_decides_a_schedule_only_wake_without_waking_the_agent(env):
    """Nothing but cron jobs and automated rows to go on: no model call, no agent turn, no row."""
    env.enable()
    env.arm()
    env.src["memory"] = []
    env.src["schedule"] = [{"name": "fabric-doctor", "enabled": True, "schedule": "*/30 * * * *"}]
    env.chat["tail"] = [{"role": "user", "text": '[Cronjob "fabric-doctor" output - scheduled job'},
                        {"role": "assistant", "text": "Nothing to do"}]
    assert env.runtime.tick() == {"skipped": "not_worth_waking"}
    assert env.asked == [] and env.lane.sent == [] and env.state().wakes == []


def test_the_cheap_model_saying_no_keeps_the_main_agent_asleep(env):
    env.enable()
    env.arm()
    env.set_verdict({"useful": False, "action": "do"})
    assert env.runtime.tick() == {"skipped": "not_worth_waking"}
    assert len(env.asked) == 1 and env.lane.sent == [] and env.tidied == []


def test_the_wake_prompt_no_longer_blames_the_schedule(env):
    env.enable()
    env.arm()
    env.runtime.tick()
    (message, _), = env.lane.sent
    assert "schedule" not in message.split("[SILENT]")[0].replace("safe, reversible", "")


# ---- tidy: stamp the prompt row, hide a silent turn ---------------------------------------------


def test_a_settled_checkin_is_tidied_with_its_exact_prompt(env):
    lanes = sub("lanes")
    env.enable()
    env.arm()
    env.lane.results = [lanes.LaneResult("settled", "x" * 32, reply="Want a draft of the report?")]
    env.runtime.tick()
    (prompt, wake_id), = env.tidied
    assert prompt == env.lane.sent[0][0] and wake_id == env.lane.sent[0][1]
    assert env.state().last_wake["tidy"] == "done"
    env.clock.now += 60
    env.runtime.tick()
    assert len(env.tidied) == 1                          # done means done


def test_a_queued_checkin_is_tidied_once_it_settles(env):
    lanes = sub("lanes")
    env.enable()
    env.arm()
    env.lane.polls = [lanes.LaneResult("settled", "x", reply="[SILENT]")]
    env.runtime.tick()
    assert env.tidied == []                              # still queued: the rows may not exist yet
    env.clock.now += 60
    env.runtime.tick()
    assert len(env.tidied) == 1 and env.state().last_wake["status"] == "silent"


def test_tidy_retries_then_gives_up_and_never_breaks_the_observer(env):
    lanes = sub("lanes")
    env.enable()
    env.arm()

    def never(home, prompt, wake_id):
        raise OSError("database is locked")
    env.runtime.tidier = never
    env.lane.results = [lanes.LaneResult("settled", "x" * 32, reply="[SILENT]")]
    env.runtime.tick()
    assert env.state().last_wake["tidy"] == "pending"
    for _ in range(env.core.TIDY_MAX_TRIES + 1):
        env.clock.now += 30
        env.runtime.tick()
    assert env.state().last_wake["tidy"] == "gave_up"


def test_failed_deliveries_are_not_tidied(env):
    lanes = sub("lanes")
    env.enable()
    env.arm()
    env.lane.results = [lanes.LaneResult("failed", "x" * 32, detail="exit code 1")]
    env.runtime.tick()
    assert env.tidied == [] and env.state().last_wake["tidy"] == ""


def test_status_view_does_not_echo_the_prompt(env):
    env.enable()
    env.arm()
    env.runtime.tick()
    assert "prompt" not in env.runtime.snapshot()["last_wake"]
