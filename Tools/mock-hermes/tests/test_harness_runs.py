"""The box's hermes-bot-harness runs route as the mock serves it (harness_runs.py, docs/neo-tasks.md §3): every
delivery outcome, the run paired only by time, the follow-up a Bot set for itself, the bounds, the refusals and
the switch that takes the plugin away.

    python3 -I -m pytest Tools/mock-hermes/tests/test_harness_runs.py
"""

import time
import unittest

from test_sending import MockCase

ROUTE = "/api/plugins/hermes-bot-harness/runs"


class HarnessRuns(MockCase):
    def runs(self, query):
        status, body = self.call("GET", f"{ROUTE}?{query}")
        self.assertEqual(status, 200, body)
        return body

    def test_each_outcome_hermes_books_is_seeded(self):
        outcomes = set()
        for bot in ("researcher", "ops"):
            body = self.runs(f"bot={bot}&since={int(time.time()) - 7 * 86400}&limit=200")
            self.assertEqual(body["bot"], bot)
            for row in body["runs"]:
                self.assertEqual(set(row), {"execution_id", "job_id", "session_id", "status", "delivery_outcome",
                                            "started_at", "finished_at"})
                outcomes.add(row["delivery_outcome"])
        self.assertEqual(outcomes, {"queued", "delivered", "failed", "suppressed", "suppressed_acked", "not_configured"})

    def test_runs_name_the_sessions_tasks_reads_and_one_pairs_by_time(self):
        body = self.runs("bot=researcher&since=0&limit=200")
        sessions = {}
        for job in ("job_digest", "job_watch", "job_reading"):
            _, listed = self.call("GET", f"/api/cron/jobs/{job}/runs?profile=researcher&limit=100")
            sessions.update({run["id"]: run for run in listed["runs"]})
        named = [row for row in body["runs"] if row["session_id"]]
        self.assertTrue(named)
        for row in named:
            if row["job_id"] != "job_porto":
                self.assertIn(row["session_id"], sessions)
        quiet = next(row for row in body["runs"] if row["delivery_outcome"] == "suppressed")
        self.assertEqual(quiet["job_id"], "job_digest")
        unnamed = [row for row in body["runs"] if row["session_id"] is None]
        self.assertEqual([(row["job_id"], row["delivery_outcome"]) for row in unnamed], [("job_digest", "failed")])
        run = min(sessions.values(), key=lambda r: abs(r["started_at"] - unnamed[0]["started_at"]))
        self.assertLess(abs(run["started_at"] - unnamed[0]["started_at"]), 120)
        porto = next(row for row in body["runs"] if row["job_id"] == "job_porto")
        self.assertTrue(porto["session_id"].startswith("cron_job_porto_"))
        self.assertEqual(porto["delivery_outcome"], "delivered")
        starts = [row["started_at"] for row in body["runs"]]
        self.assertEqual(starts, sorted(starts, reverse=True))

    def test_the_follow_up_the_bot_set_for_itself(self):
        jobs = {job["job_id"]: job for job in self.runs("bot=researcher")["jobs"]}
        self.assertEqual(jobs["job_flight"], {"job_id": "job_flight", "set_by_bot": True, "local_only": False})
        self.assertFalse(jobs["job_digest"]["set_by_bot"])
        self.assertEqual(set(jobs), {"job_digest", "job_reading", "job_flight", "job_watch"})

    def test_the_window_and_the_limit_are_bounded(self):
        now = time.time()
        body = self.runs("bot=researcher&since=0")
        self.assertAlmostEqual(body["since"], now - 7 * 86400, delta=60)
        self.assertEqual(body["limit"], 50)
        self.assertEqual(len(self.runs("bot=researcher&since=0&limit=2")["runs"]), 2)
        self.assertEqual(self.runs("bot=researcher&limit=1000")["limit"], 200)
        recent = self.runs(f"bot=researcher&since={int(now) - 3 * 3600}")["runs"]
        self.assertTrue(all(row["started_at"] >= now - 3 * 3600 - 60 for row in recent))

    def test_refusals_are_hermes_and_fastapi_shaped(self):
        status, body = self.call("GET", f"{ROUTE}?bot=nobody")
        self.assertEqual((status, body["detail"]), (404, "Profile 'nobody' does not exist."))
        status, body = self.call("GET", f"{ROUTE}?bot=..%2Fops")
        self.assertEqual(status, 400)
        status, body = self.call("GET", f"{ROUTE}?bot=ops&limit=many")
        self.assertEqual((status, body["detail"][0]["loc"]), (422, ["query", "limit"]))
        self.assertEqual(self.runs("bot=Default")["bot"], "default")

    def test_switched_off_it_is_not_there(self):
        self.call("POST", "/api/mock/harness-runs", {"installed": False})
        try:
            status, body = self.call("GET", f"{ROUTE}?bot=researcher")
            self.assertEqual((status, body), (404, {"detail": "Not Found"}))
        finally:
            self.call("POST", "/api/mock/harness-runs", {"installed": True})
        status, log = self.call("GET", "/api/mock/harness-runs")
        self.assertEqual(status, 200)
        self.assertIn("researcher", log["calls"])


if __name__ == "__main__":
    unittest.main()
