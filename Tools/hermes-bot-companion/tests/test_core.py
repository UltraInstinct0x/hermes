"""The pure core: policy, schedule, ledger, decision, prompts. No I/O, no clock, no Hermes."""
from __future__ import annotations

import pytest

from support import HOUR, NOON, TZ


def make(core, **policy_kw):
    policy = core.Policy(enabled=True, timezone=TZ, **policy_kw)
    state = core.State(bound=True, bound_at=NOON - 20 * HOUR)
    return policy, state


def idle(core, ago_hours, human_ago_hours=None):
    last = NOON - ago_hours * HOUR
    human = last if human_ago_hours is None else NOON - human_ago_hours * HOUR
    return core.Activity(last_activity_ts=last, last_human_ts=human)


# ---- policy -----------------------------------------------------------------------------


def test_policy_defaults_are_disabled_and_two_hour(core):
    p = core.Policy()
    assert (p.enabled, p.base_minutes, p.active_start, p.active_end) == (False, 120, 8, 22)
    assert p.max_daily_wakes == 3


@pytest.mark.parametrize("changes", [
    {"base_minutes": 0}, {"base_minutes": 1441}, {"base_minutes": True}, {"active_start": 24},
    {"active_start": 8, "active_end": 8}, {"timezone": "Mars/Base"}, {"timezone": 3},
    {"paused_until": "tomorrow"}, {"paused_until": "2026-10-14T09:00:00"},  # naive time
    {"max_daily_wakes": -1}, {"debounce_seconds": 1.5}, {"enabled": "yes"}, {"surprise": 1},
    {"level": "extreme"},
])
def test_policy_rejects_bad_input(core, changes):
    with pytest.raises(ValueError):
        core.apply_changes(core.Policy(), changes)


def test_level_maps_to_base_minutes_and_explicit_base_wins(core):
    assert core.apply_changes(core.Policy(), {"level": "less"}).base_minutes == 240
    assert core.apply_changes(core.Policy(), {"level": "more", "base_minutes": 90}).base_minutes == 90


def test_corrupt_policy_never_revives_checkins(core):
    policy, valid = core.policy_from_dict({"enabled": True, "base_minutes": "soon"})
    assert valid is False and policy.enabled is False
    policy, valid = core.policy_from_dict({"enabled": True, "base_minutes": "soon",
                                           "paused_until": "off"})
    assert valid is False and policy.paused_until == "off"
    assert core.policy_from_dict("garbage")[0].enabled is False


# ---- schedule ---------------------------------------------------------------------------


def test_wait_doubles_per_unanswered_checkin_and_caps_at_a_week(core):
    p = core.Policy()
    assert [core.wait_seconds(p, n) / HOUR for n in range(4)] == [2, 4, 8, 16]
    assert core.wait_seconds(p, 40) == core.MAX_WAIT_SECONDS


def test_due_time_inside_window_is_anchor_plus_wait(core):
    p = core.Policy(timezone=TZ)
    assert core.due_at(p, NOON, 0) == NOON + 2 * HOUR


def test_due_time_outside_window_moves_to_next_active_start(core):
    p = core.Policy(timezone=TZ)
    evening = NOON + 8 * HOUR + HOUR  # 21:00 local; +2h = 23:00, quiet
    due = core.due_at(p, evening, 0)
    assert core.in_window(p, due) and core.local_iso(p, due).startswith("2026-10-14T08:00")


def test_window_may_wrap_midnight(core):
    p = core.Policy(timezone=TZ, active_start=22, active_end=6)
    assert core.in_window(p, NOON + 11 * HOUR)       # 23:00 local
    assert not core.in_window(p, NOON)               # 12:00 local


def test_timezone_is_the_users_not_the_servers(core):
    unknown = core.Policy(timezone="")               # unknown zone is treated as UTC
    tokyo = core.Policy(timezone="Asia/Tokyo")
    at_15z = NOON + 6 * HOUR                         # 15:00 UTC = 00:00 Tokyo
    assert core.in_window(unknown, at_15z) is True
    assert core.in_window(tokyo, at_15z) is False
    assert core.in_window(tokyo, NOON) is True       # 09:00 UTC = 18:00 Tokyo
    assert core.local_iso(tokyo, NOON).startswith("2026-10-13T18:00")


def test_pause_forms(core):
    off = core.Policy(paused_until="off")
    later = core.Policy(paused_until="2026-10-14T09:00:00+03:00")
    assert core.is_paused(off, NOON) and core.is_paused(later, NOON)
    assert not core.is_paused(later, NOON + 24 * HOUR)
    assert not core.is_paused(core.Policy(), NOON)


# ---- decision ---------------------------------------------------------------------------


def reason(core, policy, state, activity, now=NOON):
    return core.decide(policy, state, activity, now).reason


def test_decision_order_names_the_blocker(core):
    p, s = make(core)
    act = idle(core, 3)
    assert reason(core, core.Policy(timezone=TZ), s, act) == "disabled"
    assert reason(core, p, core.State(), act) == "unbound"
    assert reason(core, p, s, core.Activity(exists=False)) == "no_bot_chat"
    assert reason(core, core.apply_changes(p, {"paused_until": "off"}), s, act) == "paused"
    s.last_wake = {"id": "w", "ts": NOON - 60, "status": "dispatching"}
    assert reason(core, p, s, act) == "in_flight"
    s.last_wake = None
    busy = core.Activity(last_activity_ts=NOON - 3 * HOUR, last_human_ts=NOON - 3 * HOUR,
                         busy=True, busy_ts=NOON - 60)
    assert reason(core, p, s, busy) == "busy"
    assert reason(core, p, s, core.Activity(last_activity_ts=NOON - 30, last_human_ts=NOON - 30)) == "debounce"
    assert reason(core, p, s, idle(core, 1)) == "not_due"
    assert reason(core, p, s, act) == "due"


def test_wakes_when_quiet_for_two_hours_and_reports_elapsed(core):
    p, s = make(core)
    d = core.decide(p, s, idle(core, 2.5), NOON)
    assert d.action == "wake" and d.nudges == 0 and abs(d.elapsed_seconds - 2.5 * HOUR) < 1


def test_busy_turn_older_than_the_cap_is_treated_as_over(core):
    p, s = make(core)
    stale = core.Activity(last_activity_ts=NOON - 3 * HOUR, last_human_ts=NOON - 3 * HOUR,
                          busy=True, busy_ts=NOON - 2 * HOUR)
    assert reason(core, p, s, stale) == "due"


def test_quiet_hours_block_even_when_due(core):
    p, s = make(core)
    night = NOON + 12 * HOUR  # 00:00 local
    act = core.Activity(last_activity_ts=night - 6 * HOUR, last_human_ts=night - 6 * HOUR)
    assert core.decide(p, s, act, night).reason in ("quiet_hours", "not_due")
    s.last_nudge_ts = 0
    d = core.decide(p, core.State(bound=True, bound_at=NOON - 40 * HOUR), act, night)
    assert d.action == "wait" and d.reason == "quiet_hours"
    assert core.local_iso(p, d.due_at).startswith("2026-10-14T08:00")


def test_backoff_doubles_until_the_human_answers(core):
    p, s = make(core)
    s.nudges, s.last_nudge_ts = 2, NOON - 5 * HOUR
    act = core.Activity(last_activity_ts=NOON - 5 * HOUR, last_human_ts=NOON - 30 * HOUR)
    # 2 unanswered -> wait 8h from the last nudge: not yet at +5h
    assert reason(core, p, s, act) == "not_due"
    assert core.effective_nudges(s, act) == 2
    answered = core.Activity(last_activity_ts=NOON - 3 * HOUR, last_human_ts=NOON - 3 * HOUR)
    assert core.effective_nudges(s, answered) == 0
    assert core.decide(p, s, answered, NOON).reason == "due"


def test_daily_budget_counts_the_local_day_only(core):
    p, s = make(core, max_daily_wakes=2)
    s.wakes = [NOON - 6 * HOUR, NOON - 4 * HOUR]  # 06:00 and 08:00 local today
    assert reason(core, p, s, idle(core, 3)) == "budget"
    s.wakes = [NOON - 30 * HOUR, NOON - 28 * HOUR]  # yesterday
    assert reason(core, p, s, idle(core, 3)) == "due"
    p0 = core.apply_changes(p, {"max_daily_wakes": 0})
    assert reason(core, p0, core.State(bound=True, bound_at=0), idle(core, 3)) == "budget"


def test_pending_event_restarts_escalation_at_the_base_wait(core):
    p, s = make(core)
    s.nudges, s.last_nudge_ts = 3, NOON - 3 * HOUR     # 16h wait: not due
    act = core.Activity(last_activity_ts=NOON - 3 * HOUR, last_human_ts=NOON - 40 * HOUR)
    assert reason(core, p, s, act) == "not_due"
    assert core.admit_event(s, p, "context_changed", "memory:abc", NOON - HOUR)
    d = core.decide(p, s, act, NOON)
    assert d.action == "wake" and d.purposeful and len(d.event_ids) == 1


def test_event_inside_debounce_does_not_count_yet(core):
    p, s = make(core)
    core.admit_event(s, p, "context_changed", "memory:abc", NOON - 30)
    assert core.pending_events(s, p, NOON) == []
    assert len(core.pending_events(s, p, NOON + 200)) == 1


def test_operator_request_bypasses_schedule_budget_and_window_once(core):
    p, s = make(core, max_daily_wakes=0)
    s.force_next = True
    d = core.decide(p, s, idle(core, 0.5), NOON)
    assert d.action == "wake" and d.reason == "operator_request"
    paused = core.apply_changes(p, {"paused_until": "off"})
    assert core.decide(paused, s, idle(core, 0.5), NOON).reason == "paused"


# ---- ledger -----------------------------------------------------------------------------


def test_events_dedupe_validate_and_cap(core):
    p, s = make(core, max_pending=2)
    assert core.admit_event(s, p, "context_changed", "a", NOON)
    assert not core.admit_event(s, p, "context_changed", "a", NOON)       # duplicate
    assert not core.admit_event(s, p, "weird", "b", NOON)                 # unknown kind
    assert not core.admit_event(s, p, "context_changed", "has space", NOON)
    assert not core.admit_event(s, p, "context_changed", "x" * 300, NOON)
    assert core.admit_event(s, p, "context_changed", "b", NOON)
    assert not core.admit_event(s, p, "context_changed", "c", NOON)       # max_pending


def test_pending_events_expire_after_the_ttl_and_tombstones_follow(core):
    p, s = make(core, event_ttl_seconds=100)
    core.admit_event(s, p, "context_changed", "old", NOON)
    core.admit_event(s, p, "context_changed", "kept", NOON + 90)
    assert core.expire_events(s, p, NOON + 150) == 1
    assert len(s.events) == 1
    s.events[next(iter(s.events))]["status"] = "consumed"
    assert core.expire_events(s, p, NOON + 500) == 0 and not s.events  # tombstone gone, not counted


def test_digest_change_admits_an_event_only_when_settled(core):
    p, s = make(core)
    assert core.absorb_digests(s, p, {"m": "1"}, NOON, settled=True) == 0   # first sight is a baseline
    assert core.absorb_digests(s, p, {"m": "2"}, NOON, settled=False) == 0  # the bot's own work
    assert s.digests["m"] == "2"
    assert core.absorb_digests(s, p, {"m": "3"}, NOON, settled=True) == 1
    assert core.absorb_digests(s, p, {"m": "3"}, NOON, settled=True) == 0   # unchanged


# ---- wake lifecycle ---------------------------------------------------------------------


def wake_decision(core, s, p):
    return core.decide(p, s, idle(core, 3), NOON)


def test_begin_wake_advances_schedule_and_budget_before_delivery(core):
    p, s = make(core)
    core.admit_event(s, p, "context_changed", "m", NOON - HOUR)
    d = wake_decision(core, s, p)
    wake = core.begin_wake(s, d, NOON, "live_owner", "w1")
    assert (s.nudges, s.last_nudge_ts, s.wakes) == (1, NOON, [NOON])
    assert wake["status"] == "dispatching"
    assert next(iter(s.events.values()))["status"] == "claimed"
    assert core.decide(p, s, idle(core, 3), NOON + 60).reason == "in_flight"   # at-most-once


def test_finish_wake_transitions_and_event_outcomes(core):
    p, s = make(core)
    core.admit_event(s, p, "context_changed", "m", NOON - HOUR)
    core.begin_wake(s, wake_decision(core, s, p), NOON, "live_owner", "w1")
    core.finish_wake(s, "w1", "accepted", delivery_id="d1")
    assert s.last_wake["delivery_id"] == "d1"
    assert next(iter(s.events.values()))["status"] == "consumed"
    core.finish_wake(s, "w1", "silent")
    assert s.last_result == "silent"
    with pytest.raises(ValueError):
        core.finish_wake(s, "w1", "accepted")      # terminal
    with pytest.raises(ValueError):
        core.finish_wake(s, "other", "settled")    # unknown wake


def test_failed_delivery_returns_events_but_never_refunds_budget(core):
    p, s = make(core)
    core.admit_event(s, p, "context_changed", "m", NOON - HOUR)
    core.begin_wake(s, wake_decision(core, s, p), NOON, "cli", "w1")
    core.finish_wake(s, "w1", "failed")
    assert next(iter(s.events.values()))["status"] == "pending"
    assert s.wakes == [NOON] and s.nudges == 1


def test_skip_wake_advances_backoff_but_spends_no_budget(core):
    p, s = make(core)
    d = wake_decision(core, s, p)
    core.skip_wake(s, d, NOON, "not_worth_waking")
    assert s.nudges == 1 and s.last_nudge_ts == NOON and s.wakes == []
    assert s.last_skip["reason"] == "not_worth_waking"


def test_unfinished_claims_become_uncertain_after_their_cap_and_are_not_retried(core):
    p, s = make(core)
    core.begin_wake(s, wake_decision(core, s, p), NOON, "cli", "w1")
    assert core.recover_unfinished(s, NOON + 60) is False
    assert core.recover_unfinished(s, NOON + core.DISPATCH_CAP_SECONDS + 1) is True
    assert s.last_wake["status"] == "uncertain"
    assert s.wakes == [NOON]


# ---- only-quieter ------------------------------------------------------------------------


@pytest.mark.parametrize("changes,loose", [
    ({"level": "less"}, False), ({"base_minutes": 600}, False), ({"max_daily_wakes": 1}, False),
    ({"paused_until": "off"}, False), ({"active_start": 10}, False), ({"active_end": 20}, False),
    ({"level": "more"}, True), ({"base_minutes": 30}, True), ({"max_daily_wakes": 5}, True),
    ({"active_start": 6}, True), ({"active_end": 23}, True), ({"timezone": "Asia/Tokyo"}, True),
    ({"debounce_seconds": 10}, True), ({"appraise": False}, True), ({"enabled": False}, False),
])
def test_loosens_only_flags_changes_that_reach_further(core, changes, loose):
    current = core.Policy(enabled=True, timezone=TZ)
    new = core.apply_changes(current, changes)
    assert bool(core.loosens(current, new, NOON)) is loose


def test_ending_or_clearing_a_pause_is_looser_extending_is_not(core):
    paused = core.Policy(timezone=TZ, paused_until="2026-10-20T09:00:00+03:00")
    assert core.loosens(paused, core.apply_changes(paused, {"paused_until": ""}), NOON)
    assert core.loosens(paused, core.apply_changes(paused, {"paused_until": "2026-10-15T09:00:00+03:00"}), NOON)
    assert not core.loosens(paused, core.apply_changes(paused, {"paused_until": "off"}), NOON)
    assert not core.loosens(paused, core.apply_changes(paused, {"paused_until": "2026-10-25T09:00:00+03:00"}), NOON)


def test_turning_checkins_on_is_looser(core):
    off = core.Policy(timezone=TZ)
    assert core.loosens(off, core.apply_changes(off, {"enabled": True}), NOON)


# ---- silence, humans, prompt -------------------------------------------------------------


@pytest.mark.parametrize("text,silent", [
    ("[SILENT]", True), ("  [SILENT]\n", True), ("```[SILENT]```", True), ("[silent]", True),
    ("SILENT", True), ("[SILENT] but also hi", False), ("Hi\n[SILENT]", False), ("", False),
    (None, False), ("not silent", False),
])
def test_silent_means_the_whole_reply_is_the_token(core, text, silent):
    assert core.is_silent_reply(text) is silent


def test_only_human_typed_user_rows_count_as_a_reply(core):
    assert core.is_human_message("user", "hello")
    assert not core.is_human_message("assistant", "hello")
    assert not core.is_human_message("user", f"{core.MARKER} It has been 2 hours")
    assert not core.is_human_message("user", '[Cronjob "x" output]')
    assert not core.is_human_message("user", "Message from Poke: hi")


def test_wake_prompt_is_bounded_authorizes_nothing_and_offers_silence(core):
    p, s = make(core)
    d = core.Decision("wake", "due", None, True, ("e",), 0, 3 * HOUR)
    text = core.build_wake_prompt(p, d, NOON, appraisal_action="ask")
    assert text.startswith(core.MARKER)
    assert "not new authorization" in text and "[SILENT]" in text
    assert "3 hours" in text and "Tuesday 12:00" in text
    assert "changed" in text and "option (c)" in text
    assert "—" not in text
    unknown_tz = core.build_wake_prompt(core.Policy(), d, NOON)
    assert "timezone yet" in unknown_tz and "companion_checkin" in unknown_tz


# ---- state -------------------------------------------------------------------------------


def test_state_loads_tolerantly_and_round_trips(core):
    s = core.State(bound=True, nudges=2, wakes=[1.0, 2.0])
    again = core.State.from_dict(s.to_dict())
    assert again == s
    junk = core.State.from_dict({"bound": "yes", "nudges": "many", "wakes": [1, "x", None],
                                 "events": [], "last_wake": 5})
    assert junk.bound is False and junk.nudges == 0 and junk.wakes == [1]
    assert core.State.from_dict(None) == core.State()


def test_status_view_names_the_exact_blocker_and_next_time(core):
    p, s = make(core)
    s.wakes = [NOON - HOUR] * 3
    view = core.status_view(p, s, idle(core, 3), NOON)
    assert view["decision"] == {"action": "wait", "reason": "budget",
                                "retry_at": core.local_iso(p, core._local_day_bounds(p, NOON)[1])}
    assert view["wakes_today"] == 3 and view["level"] == "normal"
