"""The tools: reads answer from the phone's copy with its age; writes become pending changes, checked first."""
from __future__ import annotations

import json

import pytest
from harness import snapshot


@pytest.fixture
def shared(store):
    store.ingest(snapshot())
    return store


@pytest.fixture
def woken(tools_mod):
    sent = []
    tools_mod.set_wake(sent.append)
    yield sent
    tools_mod.set_wake(lambda change: None)


def cal(tools_mod, store, **args):
    return json.loads(tools_mod.run(lambda: tools_mod.handle_calendar(store, args), "neo_calendar"))


def phone(tools_mod, store, **args):
    return json.loads(tools_mod.run(lambda: tools_mod.handle_phone(store, args), "neo_phone"))


def test_nothing_shared_says_where_to_turn_it_on(tools_mod, store):
    answer = cal(tools_mod, store, action="events")
    assert answer["ok"] is False and answer["error"] == "nothing_shared"
    assert "Neo" in answer["note"]


def test_events_today_in_the_phones_zone(tools_mod, shared):
    answer = cal(tools_mod, shared, action="events")
    assert answer["as_of"] == "just now"
    assert [e["title"] for e in answer["events"]] == ["Dentist"]
    assert answer["events"][0]["start"] == "2026-12-08T14:00+03:00"
    assert answer["events"][0]["calendar"] == "Home"


def test_events_range_and_all_day(tools_mod, shared):
    answer = cal(tools_mod, shared, action="events", **{"from": "2026-12-08", "to": "2026-12-10"})
    assert [e["title"] for e in answer["events"]] == ["Dentist", "Trip"]
    assert answer["events"][1] == {"id": "e_trip", "title": "Trip", "calendar": "Home", "all_day": True,
                                   "date": "2026-12-10"}
    assert cal(tools_mod, shared, action="events", **{"from": "2026-01-01", "to": "2026-12-31"})["error"] == "invalid"


def test_a_multi_day_all_day_event_has_its_last_date(tools_mod, store):
    sync = snapshot()
    sync["datasets"]["events"]["items"] += [
        # EventKit's shape: the end is 23:59:59 on the last day.
        {"id": "e_conf", "calendar_id": "c_home", "title": "Conference", "start": "2026-12-14T00:00:00+03:00",
         "end": "2026-12-16T23:59:59+03:00", "all_day": True},
        # An exclusive end at the next midnight means the same three days.
        {"id": "e_fair", "calendar_id": "c_home", "title": "Fair", "start": "2026-12-14T00:00:00+03:00",
         "end": "2026-12-17T00:00:00+03:00", "all_day": True},
    ]
    store.ingest(sync)
    tuesday = cal(tools_mod, store, action="events", **{"from": "2026-12-15"})["events"]
    assert [(e["title"], e["date"], e["last_date"]) for e in tuesday] == [
        ("Conference", "2026-12-14", "2026-12-16"), ("Fair", "2026-12-14", "2026-12-16")]
    one_day = cal(tools_mod, store, action="events", **{"from": "2026-12-10"})["events"]
    assert one_day == [{"id": "e_trip", "title": "Trip", "calendar": "Home", "all_day": True, "date": "2026-12-10"}]


def test_next_includes_all_day_events(tools_mod, store):
    sync = snapshot()
    sync["datasets"]["events"]["items"] = [
        {"id": "e_holiday", "calendar_id": "c_home", "title": "Holiday", "start": "2026-12-09T00:00:00+03:00",
         "end": "2026-12-09T23:59:59+03:00", "all_day": True},
        {"id": "e_meeting", "calendar_id": "c_home", "title": "Meeting", "start": "2026-12-10T10:00:00+03:00",
         "end": "2026-12-10T11:00:00+03:00"},
        {"id": "e_past", "calendar_id": "c_home", "title": "Yesterday", "start": "2026-12-07T00:00:00+03:00",
         "end": "2026-12-07T23:59:59+03:00", "all_day": True},
    ]
    store.ingest(sync)
    assert [e["id"] for e in cal(tools_mod, store, action="next")["events"]] == ["e_holiday", "e_meeting"]


def test_next_and_reminders(tools_mod, shared):
    assert [e["id"] for e in cal(tools_mod, shared, action="next")["events"]] == ["e_dentist", "e_trip"]
    open_ones = cal(tools_mod, shared, action="reminders")["reminders"]
    assert open_ones == [{"id": "r_milk", "title": "Buy milk", "list": "Errands", "completed": False,
                          "due": "2026-12-08T18:00+03:00"}]
    assert len(cal(tools_mod, shared, action="reminders", status="all")["reminders"]) == 2


def test_add_event_queues_and_wakes(tools_mod, shared, woken):
    answer = cal(tools_mod, shared, action="add_event", title="Lunch", start="2026-12-09T12:30:00+03:00",
                 end="2026-12-09T13:30:00+03:00", calendar="Home", reason="You asked me to")
    assert answer["ok"] is True and answer["status"] == "waiting_for_approval"
    assert answer["summary"] == "Add \"Lunch\", Wed 9 Dec, 12:30 to 13:30"
    assert [w["id"] for w in woken] == [answer["change_id"]]
    change = shared.pending_for("dev-0123456789")[0]
    assert change["fields"] == {"title": "Lunch", "start": "2026-12-09T12:30:00+03:00",
                                "end": "2026-12-09T13:30:00+03:00", "all_day": False, "calendar_id": "c_home"}
    assert change["reason"] == "You asked me to"


def test_an_overnight_event_names_its_end_day(tools_mod, shared, woken):
    answer = cal(tools_mod, shared, action="add_event", title="Night shift", start="2026-12-11T22:00:00+03:00",
                 end="2026-12-12T06:00:00+03:00")
    assert answer["summary"] == "Add \"Night shift\", Fri 11 Dec, 22:00 to Sat 12 Dec, 06:00"


def test_a_recurring_events_approval_says_which_occurrences(tools_mod, store, woken):
    sync = snapshot()
    sync["datasets"]["events"]["items"].append(
        {"id": "e_sync", "calendar_id": "c_home", "title": "Team Sync", "start": "2026-12-11T10:00:00+03:00",
         "end": "2026-12-11T11:00:00+03:00", "recurring": True})
    store.ingest(sync)
    one = cal(tools_mod, store, action="delete_event", event_id="e_sync")
    every = cal(tools_mod, store, action="delete_event", event_id="e_sync", span="future")
    assert one["summary"] == "Remove only this \"Team Sync\", Fri 11 Dec, 10:00 to 11:00"
    assert every["summary"] == "Remove this and every later \"Team Sync\", Fri 11 Dec, 10:00 to 11:00"
    renamed = cal(tools_mod, store, action="update_event", event_id="e_sync", span="future", title="Standup")
    assert renamed["summary"] == "Change this and every later \"Team Sync\" (from Fri 11 Dec): title to \"Standup\""
    moved = cal(tools_mod, store, action="update_event", event_id="e_sync", location="Room 2")
    assert moved["summary"] == "Change only this \"Team Sync\" (on Fri 11 Dec): place"
    single = cal(tools_mod, store, action="delete_event", event_id="e_dentist")
    assert single["summary"] == "Remove \"Dentist\", Tue 8 Dec, 14:00 to 15:00"


def test_add_event_is_checked(tools_mod, shared, woken):
    def refused(**args):
        answer = cal(tools_mod, shared, action="add_event", **args)
        assert answer["ok"] is False, args
        return answer["error"]

    assert refused(start="2026-12-09T12:30:00+03:00", end="2026-12-09T13:00:00+03:00") == "invalid"  # no title
    assert refused(title="x", start="2026-12-09T12:30:00", end="2026-12-09T13:00:00") == "invalid"  # no offset
    assert refused(title="x", start="2026-12-09T12:30:00+03:00") == "invalid"  # no end
    assert refused(title="x", start="2026-12-09T12:30:00+03:00", end="2026-12-09T13:00:00+03:00",
                   calendar="Holidays") == "read_only"
    assert refused(title="x", start="2026-12-09", url="javascript:alert(1)") == "invalid"
    assert refused(title="x", start="2026-12-09", due="2026-12-09") == "invalid"  # a reminder's field
    assert woken == []


def test_all_day_event_and_reminder(tools_mod, shared, woken):
    day = cal(tools_mod, shared, action="add_event", title="Holiday", start="2026-12-24", end="2026-12-26")
    assert day["summary"] == "Add \"Holiday\", 2026-12-24 to 2026-12-26, all day"
    reminder = cal(tools_mod, shared, action="add_reminder", title="Call mum", due="2026-12-09T18:00:00+03:00",
                   list="Errands")
    assert reminder["summary"] == "Remind you: \"Call mum\", due Wed 9 Dec, 18:00"


def test_updates_need_a_known_item_and_always_ask(tools_mod, store, woken):
    store.ingest(snapshot(auto_add=True))
    assert cal(tools_mod, store, action="update_event", event_id="e_gone", title="x")["error"] == "not_found"
    moved = cal(tools_mod, store, action="update_event", event_id="e_dentist", start="2026-12-08T16:00:00+03:00",
                end="2026-12-08T17:00:00+03:00")
    assert moved["status"] == "waiting_for_approval"
    assert moved["summary"] == "Change \"Dentist\": time to Tue 8 Dec, 16:00 to 17:00"
    assert "always needs" in moved["note"]
    done = cal(tools_mod, store, action="complete_reminder", reminder_id="r_milk")
    assert done["summary"] == "Mark \"Buy milk\" done"
    added = cal(tools_mod, store, action="add_reminder", title="Auto")
    assert added["status"] == "queued"


def test_alarms_and_timers(tools_mod, shared, woken):
    listed = phone(tools_mod, shared, action="alarms")
    assert listed["alarms"] == [{"id": "a_1", "kind": "alarm", "label": "Gym", "state": "scheduled",
                                 "rings_at": "2026-12-09T06:30+03:00"}]
    timer = phone(tools_mod, shared, action="set_timer", seconds=600, label="Pasta")
    assert timer["summary"] == "Timer \"Pasta\" for 10 min"
    weekly = phone(tools_mod, shared, action="set_alarm", time="06:30", repeats=["fri", "mon"])
    assert weekly["summary"] == "Alarm at 06:30, every Mon, Fri"
    assert phone(tools_mod, shared, action="set_alarm", at="2026-12-01T06:30:00+03:00")["error"] == "invalid"
    assert phone(tools_mod, shared, action="set_timer", seconds=600, title="Pasta")["error"] == "invalid"
    cancel = phone(tools_mod, shared, action="cancel_alarm", alarm_id="a_1")
    assert cancel["summary"] == "Cancel the alarm \"Gym\""


def test_shortcuts_only_the_listed_ones(tools_mod, shared, woken):
    assert phone(tools_mod, shared, action="shortcuts")["shortcuts"][0]["name"] == "Lights Off"
    assert phone(tools_mod, shared, action="run_shortcut", shortcut="Erase Phone")["error"] == "not_listed"
    run = phone(tools_mod, shared, action="run_shortcut", shortcut="lights off", input="now")
    assert run["summary"] == "Run the shortcut \"Lights Off\" with text"
    assert shared.pending_for("dev-0123456789")[-1]["fields"] == {"shortcut": "Lights Off", "input": "now"}


def test_shortcut_input_has_its_own_limit(tools_mod, shared, woken):
    """A Shortcut's input may be longer than an event's notes (4,000 against 2,000 characters)."""
    long_input = "x" * 3000
    assert phone(tools_mod, shared, action="run_shortcut", shortcut="Lights Off", input=long_input)["ok"] is True
    assert shared.pending_for("dev-0123456789")[-1]["fields"]["input"] == long_input
    too_long = phone(tools_mod, shared, action="run_shortcut", shortcut="Lights Off", input="x" * 4001)
    assert too_long["error"] == "invalid" and "4000" in too_long["note"]
    notes = cal(tools_mod, shared, action="add_reminder", title="Long", notes="x" * 2001)
    assert notes["error"] == "invalid" and "2000" in notes["note"]


def test_pending_and_earlier_changes(tools_mod, shared, woken):
    first = cal(tools_mod, shared, action="add_reminder", title="One")
    shared.record_outcome({"device_id": "dev-0123456789", "change_id": first["change_id"], "outcome": "failed",
                           "note": "Reminders access was turned off"})
    second = cal(tools_mod, shared, action="add_reminder", title="Two")
    assert second["earlier_changes"][0]["state"] == "failed"
    pending = cal(tools_mod, shared, action="pending")
    assert [c["state"] for c in pending["changes"]] == ["waiting", "failed"]


def test_an_outcome_past_the_pending_list_still_reaches_a_bot(tools_mod, shared, woken, clock):
    oldest = cal(tools_mod, shared, action="add_reminder", title="Oldest")
    for n in range(20):
        clock.now += 1
        cal(tools_mod, shared, action="add_reminder", title=f"Newer {n}")
    shared.record_outcome({"device_id": "dev-0123456789", "change_id": oldest["change_id"], "outcome": "applied"})
    listed = cal(tools_mod, shared, action="pending")["changes"]
    assert len(listed) == 20 and oldest["change_id"] not in [c["change_id"] for c in listed]
    clock.now += 1
    later = cal(tools_mod, shared, action="add_reminder", title="Later")
    assert [c["change_id"] for c in later["earlier_changes"]] == [oldest["change_id"]]


def test_a_failing_wake_never_fails_the_tool(tools_mod, shared):
    def broken(change):
        raise RuntimeError("BFF down")

    tools_mod.set_wake(broken)
    try:
        assert cal(tools_mod, shared, action="add_reminder", title="Still queued")["ok"] is True
    finally:
        tools_mod.set_wake(lambda change: None)


def test_unexpected_errors_are_answers(tools_mod, shared, monkeypatch):
    monkeypatch.setattr(shared, "devices", lambda: (_ for _ in ()).throw(OSError("disk")))
    answer = cal(tools_mod, shared, action="overview")
    assert answer == {"ok": False, "error": "unavailable", "note": "The phone's copy couldn't be read. Tell the person."}


def test_subagents_are_refused(pkg):
    pkg._subagent_start(child_session_id="child-1", parent_session_id="parent")
    try:
        refused = json.loads(pkg._calendar_handler({"action": "overview"}, session_id="child-1"))
        assert refused["error"] == "subagent"
        assert json.loads(pkg._phone_handler({"action": "alarms"}, session_id="child-1"))["error"] == "subagent"
    finally:
        pkg._subagent_stop(child_session_id="child-1")
    assert json.loads(pkg._calendar_handler({"action": "overview"}, session_id="child-1")).get("error") != "subagent"
