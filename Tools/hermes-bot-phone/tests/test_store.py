"""The store: what a sync keeps, what turning sharing off wipes, and how a change is answered."""
from __future__ import annotations

import json

import pytest
from harness import snapshot


def test_sync_keeps_only_what_is_shared(store):
    store.ingest(snapshot(reminders=False, shortcuts=False))
    device = store.devices()[0]
    assert device["sharing"]["reminders"] is False
    assert store.dataset(device["id"], "reminders")[0] is None
    assert store.dataset(device["id"], "shortcuts")[0] is None
    calendars = store.dataset(device["id"], "calendars")[0]
    assert {c["kind"] for c in calendars} == {"event"}, "reminder lists are dropped when reminders aren't shared"
    assert [e["id"] for e in store.dataset(device["id"], "events")[0]["items"]] == ["e_dentist", "e_trip"]


def test_turning_a_type_off_wipes_its_copy(store):
    store.ingest(snapshot())
    assert store.dataset("dev-0123456789", "events")[0] is not None
    store.ingest({**snapshot(calendar=False), "datasets": {}})
    assert store.dataset("dev-0123456789", "events")[0] is None
    assert store.dataset("dev-0123456789", "reminders")[0] is not None, "a dataset not sent this time is kept"


def test_bad_payloads_are_refused(store, store_mod):
    for broken in ({}, {"device": {"id": "short"}}, {**snapshot(), "datasets": {"events": {"from": "x", "to": "y"}}}):
        with pytest.raises(store_mod.PhoneError):
            store.ingest(broken)
    assert store.devices() == []


def test_text_is_cleaned(store):
    payload = snapshot()
    payload["datasets"]["events"]["items"][0]["title"] = "Den‮tist\x07"
    store.ingest(payload)
    assert store.dataset("dev-0123456789", "events")[0]["items"][0]["title"] == "Den tist"


def test_at_most_four_devices(store, store_mod):
    for n in range(4):
        payload = snapshot()
        payload["device"]["id"] = f"dev-{n}-0123456"
        store.ingest(payload)
    with pytest.raises(store_mod.PhoneError) as refused:
        store.ingest(snapshot())
    assert refused.value.status == 409


def _queue(store, kind="add_reminder"):
    device = store.devices()[0]
    return store.add_change(device, kind, {"title": "Call mum"}, None, "Remind you: \"Call mum\"")


def test_a_change_is_offered_then_answered_once(store):
    store.ingest(snapshot())
    change = _queue(store)
    waiting = store.pending_for("dev-0123456789")
    assert [c["id"] for c in waiting] == [change["id"]]
    assert waiting[0]["auto"] is False
    assert store.record_outcome({"device_id": "dev-0123456789", "change_id": change["id"], "outcome": "applied",
                                 "item_id": "r_new"}) == {"ok": True, "state": "applied"}
    # A push and a foreground check both delivered it: the second answer changes nothing.
    again = store.record_outcome({"device_id": "dev-0123456789", "change_id": change["id"], "outcome": "dismissed"})
    assert again["duplicate"] is True and again["state"] == "applied"
    assert store.pending_for("dev-0123456789") == []
    reported = store.changes()
    assert reported[0]["state"] == "applied" and reported[0]["item_id"] == "r_new"
    assert reported[0]["offered_to_phone"] is True


def test_an_outcome_for_another_device_is_refused(store, store_mod):
    store.ingest(snapshot())
    change = _queue(store)
    with pytest.raises(store_mod.PhoneError) as refused:
        store.record_outcome({"device_id": "dev-other-123", "change_id": change["id"], "outcome": "applied"})
    assert refused.value.status == 404


def test_auto_only_for_adds_the_person_allowed(store):
    store.ingest(snapshot(auto_add=True))
    device = store.devices()[0]
    assert store.add_change(device, "add_event", {}, None, "x")["auto"] is True
    assert store.add_change(device, "delete_event", {}, None, "x")["auto"] is False
    assert store.add_change(device, "run_shortcut", {}, None, "x")["auto"] is False


def _outcome(store, change, outcome="applied"):
    return store.record_outcome({"device_id": "dev-0123456789", "change_id": change["id"], "outcome": outcome,
                                 "result": "Lights are off"})


@pytest.mark.parametrize("sweep_first", [False, True])
def test_a_fetched_change_takes_its_outcome_after_the_deadline_either_way(store, clock, sweep_first):
    """The phone started it before the deadline and answers after: the same answer, whether or not a Bot's pending
    check swept it to expired in between."""
    store.ingest(snapshot())
    run = _queue(store, "run_shortcut")
    store.pending_for("dev-0123456789")  # Neo fetched it
    clock.now += 3601
    if sweep_first:
        assert store.changes()[0]["state"] == "expired"
    assert _outcome(store, run) == {"ok": True, "state": "applied"}
    clock.now += 1
    # The Bot hears the real outcome even if it had been told "expired".
    assert [(c["change_id"], c["state"], c["result"]) for c in store.unreported()] == [(run["id"], "applied",
                                                                                       "Lights are off")]


@pytest.mark.parametrize("sweep_first", [False, True])
def test_a_change_never_fetched_stays_expired_either_way(store, clock, sweep_first):
    store.ingest(snapshot())
    run = _queue(store, "run_shortcut")
    clock.now += 3601
    if sweep_first:
        store.changes()
    answer = _outcome(store, run)
    assert answer["state"] == "expired" and answer["duplicate"] is True
    assert store.changes()[0]["state"] == "expired"


def test_changes_expire_and_forget_marks_them_lost(store, clock):
    store.ingest(snapshot())
    old = _queue(store, "run_shortcut")
    clock.now += 3601
    states = {c["change_id"]: c["state"] for c in store.changes()}
    assert states[old["id"]] == "expired"
    fresh = _queue(store)
    assert store.forget("dev-0123456789") is True
    assert store.devices() == []
    assert {c["change_id"]: c["state"] for c in store.changes()}[fresh["id"]] == "lost"


def test_forget_keeps_none_of_the_phones_details(store, store_mod):
    """Another device still sharing gives Bots `pending`: nothing of the forgotten phone may show there."""
    store.ingest(snapshot())
    other = snapshot()
    other["device"] = {**other["device"], "id": "dev-other-9876", "name": "iPad"}
    store.ingest(other)
    phone = next(d for d in store.devices() if d["id"] == "dev-0123456789")
    done = store.add_change(phone, "run_shortcut", {"shortcut": "Diary", "input": "private"}, None,
                            "Run the shortcut \"Diary\" with text", "You asked")
    store.pending_for("dev-0123456789")
    store.record_outcome({"device_id": "dev-0123456789", "change_id": done["id"], "outcome": "applied",
                          "result": "Dear diary"})
    waiting = store.add_change(phone, "add_event", {"title": "Clinic"}, None, "Add \"Clinic\", Tue 8 Dec, 16:00",
                               "Your appointment")
    store.forget("dev-0123456789")
    listed = store.changes()
    assert [c["change_id"] for c in listed] == [waiting["id"]]
    assert listed[0]["state"] == "lost" and listed[0]["summary"] == store_mod.LOST_SUMMARY
    assert not {"result", "item_id"} & listed[0].keys()
    with store._db() as db:
        row = dict(db.execute("SELECT * FROM changes WHERE id = ?", (waiting["id"],)).fetchone())
    assert row["fields"] == "{}" and row["target"] is None and row["reason"] is None
    assert "Clinic" not in json.dumps(row) and "diary" not in json.dumps(row).lower()


def test_store_lives_in_the_root_not_a_profile(store_mod, tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profiles" / "hermesbot"))
    monkeypatch.setitem(__import__("sys").modules, "hermes_constants", None)
    assert store_mod.store_path() == tmp_path / "hermes-bot-phone" / "phone.sqlite3"
