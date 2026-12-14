import json

from test_sending import MockCase


class RoutineSuggestions(MockCase):
    flags = ("--session-authority", "--hermes-version", "0.23.3")

    def test_suggestions_can_be_added_to_jobs_or_dismissed(self):
        ws, sid, _ = self.open_chat(title="Bot Chat")

        def dispatch(arg):
            result = self.rpc(ws, "command.dispatch", {"name": "neo-suggestions", "arg": arg, "session_id": sid})
            self.assertEqual(result["result"]["type"], "exec")
            return json.loads(result["result"]["output"])

        self.assertEqual(dispatch('list {"seed":false}')["suggestions"][0]["source"], "blueprint")
        pending = dispatch("list")["suggestions"]
        self.assertEqual(len(pending), 5)
        self.assertEqual({row["source"] for row in pending}, {"catalog", "blueprint"})
        job = dispatch('accept {"id":"workday-does-not-exist"}')
        self.assertEqual(job, {"ok": False, "error": "not_found"})
        job = dispatch('accept {"id":"standup-reminder"}')["job"]
        self.assertEqual(job["schedule_display"], "0 9 * * 1-5")
        self.assertEqual(dispatch('accept {"id":"standup-reminder"}'), {"ok": False, "error": "not_found"})
        self.assertEqual(dispatch('dismiss {"id":"notes-digest"}'), {"ok": True, "dismissed": True})
        self.assertEqual(dispatch("dismiss []"), {"ok": False, "error": "invalid_arguments"})
        self.assertFalse({"standup-reminder", "notes-digest"} & {row["id"] for row in dispatch("list")["suggestions"]})
        status, body = self.call("GET", "/api/jobs", port=self.gateway)
        self.assertEqual(status, 200)
        self.assertEqual([row["id"] for row in body["jobs"] if row["name"] == "Workday start reminder"], [job["id"]])
        self.assertNotIn("Meeting notes digest", {row["name"] for row in body["jobs"]})
