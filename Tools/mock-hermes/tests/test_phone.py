"""Phone for your Bots (docs/neo-phone.md): the mock of the box plugin's routes, over real HTTP."""

import time

from test_sending import MockCase

BASE = "/api/plugins/hermes-bot-phone"
DEVICE = "ph-0123456789abcdef"


def snapshot(**sharing):
    flags = {key: sharing.get(key, False) for key in ("calendar", "reminders", "alarms", "shortcuts", "auto_add")}
    return {"device": {"id": DEVICE, "name": "iPhone", "time_zone": "Europe/Istanbul", "app_version": "1"},
            "sharing": flags,
            "datasets": {"calendars": [{"id": "c_home", "kind": "event", "title": "Home", "writable": True, "default": True}],
                         "events": {"from": "2026-12-01T00:00:00+03:00", "to": "2027-02-01T00:00:00+03:00", "items": []},
                         "shortcuts": [{"name": "Lights Off"}]}}


class Phone(MockCase):
    def setUp(self):
        self.call("POST", "/api/mock/phone/plugin", {"installed": True, "wake": "ready"})

    def test_sync_keeps_only_what_is_shared_and_hands_over_changes(self):
        status, body = self.call("POST", f"{BASE}/sync", snapshot(calendar=True, auto_add=True))
        self.assertEqual((status, body), (200, {"ok": True, "changes": []}))
        state = self.call("GET", "/api/mock/phone/state")[1]
        self.assertEqual(set(state["datasets"][DEVICE]), {"calendars", "events"}, "shortcuts aren't shared")

        status, queued = self.call("POST", "/api/mock/phone/change", {
            "kind": "add_event", "summary": 'Add "Lunch"', "fields": {"title": "Lunch", "start": "2026-12-09T12:30:00+03:00"}})
        self.assertEqual((status, queued["status"]), (200, "queued"))
        changes = self.call("GET", f"{BASE}/changes?device={DEVICE}")[1]["changes"]
        self.assertEqual([c["id"] for c in changes], [queued["change_id"]])
        self.assertTrue(changes[0]["auto"])

        answer = {"device_id": DEVICE, "change_id": queued["change_id"], "outcome": "applied", "item_id": "e_1"}
        self.assertEqual(self.call("POST", f"{BASE}/outcome", answer)[1], {"ok": True, "state": "applied"})
        self.assertTrue(self.call("POST", f"{BASE}/outcome", answer)[1]["duplicate"], "a second answer is a no-op")
        self.assertEqual(self.call("GET", f"{BASE}/changes?device={DEVICE}")[1]["changes"], [])

    def test_refusals_match_the_plugin(self):
        status, body = self.call("POST", f"{BASE}/sync", {"device": {"id": "x"}, "sharing": {}})
        self.assertEqual((status, body["error"]), (400, "invalid"))
        status, body = self.call("POST", f"{BASE}/outcome",
                                 {"device_id": DEVICE, "change_id": "ch_doesnotexist", "outcome": "applied"})
        self.assertEqual((status, body["error"]), (404, "not_found"))
        self.assertEqual(self.call("GET", f"{BASE}/info", headers={"X-Hermes-Session-Token": "wrong"})[0], 401)

        self.call("POST", "/api/mock/phone/plugin", {"installed": False})
        self.assertEqual(self.call("GET", f"{BASE}/info"), (404, {"detail": "Not Found"}))

    def test_forget_drops_the_device_and_its_waiting_changes(self):
        self.call("POST", f"{BASE}/sync", snapshot(reminders=True))
        queued = self.call("POST", "/api/mock/phone/change", {"kind": "delete_reminder", "summary": "Delete",
                                                              "target": {"reminder_id": "r_1"}})[1]
        self.assertEqual(queued["status"], "waiting_for_approval", "a delete always asks")
        self.assertEqual(self.call("POST", f"{BASE}/forget", {"device_id": DEVICE})[1], {"ok": True, "forgotten": True})
        state = self.call("GET", "/api/mock/phone/state")[1]
        self.assertNotIn(DEVICE, state["datasets"])
        lost = next(c for c in state["changes"] if c["id"] == queued["change_id"])
        self.assertEqual((lost["state"], lost["summary"], lost["fields"], lost["target"]),
                         ("lost", "A change for a phone that stopped sharing", {}, None), "nothing of the phone is kept")

    def test_forget_deletes_the_phones_finished_changes(self):
        self.call("POST", f"{BASE}/sync", snapshot(shortcuts=True))
        run = self.call("POST", "/api/mock/phone/change", {"kind": "run_shortcut", "summary": "Run",
                                                           "fields": {"shortcut": "Lights Off"}})[1]
        self.call("GET", f"{BASE}/changes?device={DEVICE}")
        self.call("POST", f"{BASE}/outcome", {"device_id": DEVICE, "change_id": run["change_id"], "outcome": "applied",
                                              "result": "private"})
        self.call("POST", f"{BASE}/forget", {"device_id": DEVICE})
        state = self.call("GET", "/api/mock/phone/state")[1]
        self.assertNotIn(run["change_id"], [c["id"] for c in state["changes"]])

    def test_a_late_outcome_counts_only_for_a_fetched_change(self):
        self.call("POST", f"{BASE}/sync", snapshot(shortcuts=True))
        fetched = self.call("POST", "/api/mock/phone/change", {"kind": "run_shortcut", "summary": "Run",
                                                               "fields": {"shortcut": "Lights Off"}, "expires_in": 0.5})[1]
        self.call("GET", f"{BASE}/changes?device={DEVICE}")
        unseen = self.call("POST", "/api/mock/phone/change", {"kind": "run_shortcut", "summary": "Run",
                                                              "fields": {"shortcut": "Lights Off"}, "expires_in": 0.5})[1]
        time.sleep(0.6)
        late = {"device_id": DEVICE, "change_id": fetched["change_id"], "outcome": "applied"}
        self.assertEqual(self.call("POST", f"{BASE}/outcome", late)[1], {"ok": True, "state": "applied"})
        never = {"device_id": DEVICE, "change_id": unseen["change_id"], "outcome": "applied"}
        self.assertEqual(self.call("POST", f"{BASE}/outcome", never)[1], {"ok": True, "state": "expired", "duplicate": True})


class PhoneChangeInABotChat(MockCase):
    """"phone change" in a Bot Chat: the Bot's `neo_calendar` call queues a change that waits for the phone, and
    its result names the change (`change_id`), which is how the app ties the change to the chat that asked."""

    def test_the_tool_result_names_the_waiting_change(self):
        self.call("POST", "/api/mock/phone/plugin", {"installed": True, "wake": "ready"})
        self.assertEqual(self.call("POST", f"{BASE}/sync", snapshot(calendar=True, auto_add=True))[0], 200)
        ws, sid, _ = self.open_chat(title="Bot Chat")
        self.submit(ws, sid, "phone change please")
        done = self.until_event(ws, "tool.complete", seconds=20, where=lambda p: p.get("name") == "neo_calendar")
        result = done.get("result") or {}
        if isinstance(result, str):
            import json
            result = json.loads(result)
        self.assertEqual(result["status"], "waiting_for_approval", "an update always asks")
        changes = self.call("GET", f"{BASE}/changes?device={DEVICE}")[1]["changes"]
        self.assertIn(result["change_id"], [c["id"] for c in changes])
        self.assertFalse(next(c for c in changes if c["id"] == result["change_id"])["auto"])

    def test_the_call_is_stored_through_the_bridge_and_the_answer_is_told_to_the_chat(self):
        # Hermes stores a deferred tool's call as `tool_call`; the change names the Bot; the plugin's note lands
        # in the asking chat once the phone answers, and the Bot keeps quiet.
        import json
        self.call("POST", "/api/mock/phone/plugin", {"installed": True, "wake": "ready"})
        self.call("POST", f"{BASE}/sync", snapshot(calendar=True))
        ws, sid, stored = self.open_chat(title="Bot Chat")
        self.submit(ws, sid, "phone change please")
        done = self.until_event(ws, "tool.complete", seconds=20, where=lambda p: p.get("name") == "neo_calendar")
        result = done.get("result") or {}
        result = json.loads(result) if isinstance(result, str) else result
        change = next(c for c in self.call("GET", f"{BASE}/changes?device={DEVICE}")[1]["changes"]
                      if c["id"] == result["change_id"])
        self.assertEqual(change["profile"], "default")
        self.until_event(ws, "message.complete", seconds=20)
        rows = self.call("GET", f"/api/sessions/{stored}/messages")[1]["messages"]
        call = next(r for r in rows if r.get("tool_calls"))["tool_calls"][0]["function"]
        self.assertEqual(call["name"], "tool_call")
        self.assertEqual(json.loads(call["arguments"])["calls"][0]["name"], "neo_calendar")
        self.assertEqual(next(r for r in rows if r["role"] == "tool")["tool_name"], "neo_calendar")

        answer = {"device_id": DEVICE, "change_id": change["id"], "outcome": "applied"}
        self.assertEqual(self.call("POST", f"{BASE}/outcome", answer)[1]["state"], "applied")
        rows = self.call("GET", f"/api/sessions/{stored}/messages")[1]["messages"]
        self.assertEqual(rows[-2]["display_kind"], "internal_notification")
        self.assertTrue(rows[-2]["content"].startswith(f"[Phone change {change['id']} was applied on iPhone: "))
        self.assertEqual(rows[-1]["content"], "[SILENT]")
