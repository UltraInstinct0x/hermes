"""What Tasks reads (docs/neo-tasks.md §2): a Bot's own `GET /api/sessions?profile=<bot>` with helper
rows and the creating surface, the one-time routine, today's quiet and failed runs, the removed
routine's run and the Board's cards for Bots.

    python3 -I -m unittest discover -s Tools/mock-hermes/tests -p test_task_feed.py
"""

import time
import unittest

from test_sending import MockCase


class TaskFeedSources(MockCase):
    def sessions(self, profile):
        status, body = self.call("GET", f"/api/sessions?order=recent&limit=30&profile={profile}")
        self.assertEqual(status, 200)
        return {row["id"]: row for row in body["sessions"]}

    def test_a_bots_list_carries_its_helpers_under_their_parent(self):
        rows = self.sessions("researcher")
        hook = next(row for row in rows.values() if row["source"] == "webhook")
        helper = next(row for row in rows.values() if row["source"] == "subagent")
        self.assertEqual(helper["parent_session_id"], hook["id"])
        self.assertIsNone(hook["parent_session_id"])
        self.assertEqual(hook["created_source"], "webhook")
        self.assertFalse(any(row["title"] == "Bot Chat" for row in rows.values()), "the Bot Chat is hidden")

    def test_helpers_stay_out_where_the_profile_doesnt_show_them(self):
        self.assertFalse(any(row["source"] == "subagent" for row in self.sessions("ops").values()))

    def test_an_unknown_profile_is_refused_like_hermes(self):
        status, body = self.call("GET", "/api/sessions?profile=nobody")
        self.assertEqual((status, body["detail"]), (404, "Profile 'nobody' does not exist."))

    def test_the_one_time_routine_is_listed_once_and_due_soon(self):
        ws, _, _ = self.open_chat()
        jobs = self.rpc(ws, "cron.manage", {"action": "list", "profile": "researcher", "include_disabled": True})["result"]["jobs"]
        flight = next(job for job in jobs if job["job_id"] == "job_flight")
        self.assertEqual(flight["repeat"], "once")
        self.assertTrue(flight["next_run_at"])

    def test_a_script_only_routines_runs_are_output_docs_with_no_session(self):
        # `_list_cron_output_runs` and `_reconcile_cron_runs` at the pinned Hermes: rows in session shape
        # with source cron_output, a cron_output: id, no profile and no error; the status only in the title.
        for path, name, profile in (("/api/cron/jobs/job_heartbeat/runs?profile=ops&limit=20", "[bot:ops] NAS heartbeat", "ops"),
                                    ("/api/cron/jobs/job_watchdog/runs?limit=20", "Disk watchdog", None)):
            status, body = self.call("GET", path)
            self.assertEqual(status, 200)
            runs = body["runs"]
            self.assertTrue(runs)
            self.assertEqual([run["started_at"] for run in runs], sorted((run["started_at"] for run in runs), reverse=True))
            for run in runs:
                self.assertEqual(run["source"], "cron_output")
                self.assertTrue(run["id"].startswith(f"cron_output:{path.split('/')[4]}:"))
                self.assertEqual((run["message_count"], run["ended_at"]), (0, run["started_at"]))
                self.assertNotIn("profile", run)
                self.assertNotIn("error", run)
                self.assertLessEqual(len(run["preview"] or ""), 180)
                # Nothing to open: the gateway has no session by that id.
                query = f"?profile={profile}" if profile else ""
                status, _ = self.call("GET", f"/api/sessions/{run['id']}/messages{query}")
                self.assertEqual(status, 404)
            ok = runs[0]
            self.assertTrue(ok["preview"].startswith(f"# Cron Job: {name} **Job ID:** "))
            self.assertIn("**Mode:** no_agent (script) --- ", ok["preview"])
            self.assertEqual(ok["title"], ok["preview"])
            self.assertTrue(any("**Status:** silent (" in (run["preview"] or "") for run in runs))
            failed = next(run for run in runs if run["title"].startswith("FAILED · "))
            self.assertIn("**Status:** script failed", failed["preview"])
        _, body = self.call("GET", "/api/cron/jobs/job_heartbeat/runs?profile=ops&limit=20")
        fire = next(run for run in body["runs"] if run["id"].startswith("cron_output:job_heartbeat:exec:"))
        self.assertEqual((fire["title"], fire["preview"]), ("FAILED · Script timed out after 120s", "Script timed out after 120s"))

    def test_todays_quiet_and_failed_runs_and_the_removed_routines_run(self):
        status, body = self.call("GET", "/api/cron/jobs/job_digest/runs?profile=researcher&limit=5")
        self.assertEqual(status, 200)
        quiet = [run for run in body["runs"] if time.time() - run["started_at"] < 2 * 3600 and not run["error"]]
        self.assertTrue(quiet, "no run in the last two hours")
        status, body = self.call("GET", "/api/cron/jobs/job_disks/runs?profile=ops&limit=5")
        self.assertTrue(any(run["error"] and time.time() - run["started_at"] < 2 * 3600 for run in body["runs"]))
        rows = self.sessions("researcher")
        orphan = next(sid for sid in rows if sid.startswith("cron_job_porto_"))
        claimed = set()
        for job in ("job_digest", "job_reading", "job_watch", "job_flight"):
            _, runs = self.call("GET", f"/api/cron/jobs/{job}/runs?profile=researcher&limit=100")
            claimed |= {run["id"] for run in runs["runs"]}
        self.assertNotIn(orphan, claimed)
        ws, _, _ = self.open_chat()
        jobs = self.rpc(ws, "cron.manage", {"action": "list", "profile": "researcher", "include_disabled": True})["result"]["jobs"]
        listed = {job["job_id"] for job in jobs}
        self.assertFalse(any(orphan.startswith(f"cron_{job}_") for job in listed), "named like a listed routine's run")

    def test_the_board_has_a_running_bot_card_from_a_chat_and_one_done_today(self):
        status, board = self.call("GET", "/api/plugins/kanban/board?board=hermes-app")
        self.assertEqual(status, 200)
        cards = [card for column in board["columns"] for card in column["tasks"]]
        running = next(card for card in cards if card["id"] == "t_1b5577d0")
        self.assertEqual((running["status"], running["assignee"], running["session_id"]), ("running", "ops", "tg_ops_bump"))
        self.assertIn("tg_ops_bump", self.sessions("ops"))
        done = next(card for card in cards if card["id"] == "t_5a0c7e21")
        self.assertEqual((done["status"], done["assignee"]), ("done", "researcher"))
        self.assertLess(time.time() - done["completed_at"], 3600)


if __name__ == "__main__":
    unittest.main()
