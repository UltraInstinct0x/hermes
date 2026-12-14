"""What Tasks reads (docs/neo-tasks.md §2): a Bot's own `GET /api/sessions?profile=<bot>` with helper
rows and the creating surface, the one-time routine, today's quiet and failed runs, the removed
routine's run and the Board's cards for Bots.

    python3 -I -m unittest discover -s Tools/mock-hermes/tests -p test_task_feed.py
"""

import time
import urllib.parse
import unittest

from test_sending import MockCase


class TaskFeedSources(MockCase):
    def sessions(self, profile, *, exclude=""):
        status, body = self.call("GET", f"/api/sessions?order=recent&limit=30&profile={profile}&exclude_sources={exclude}")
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

    def test_a_bots_discord_chat_is_listed_with_its_platform_source(self):
        # Tasks leaves it out by its source (`TaskFeedSource`); the list itself names it as Hermes does.
        rows = self.sessions("researcher")
        chat = next(row for row in rows.values() if row["source"] == "discord")
        self.assertEqual((chat["created_source"], chat["title"]), ("discord", "#papers · weekend reading"))
        self.assertIsNone(chat["parent_session_id"])
        self.assertLess(time.time() - chat["started_at"], 2 * 3600)
        self.assertGreater(chat["message_count"], 0)

    def test_recents_can_hide_routines_without_hiding_opted_in_helpers(self):
        def sources(exclude):
            return {row["source"] for row in self.sessions("researcher", exclude=exclude).values()}

        self.assertIn("cron", sources(""))
        self.assertNotIn("subagent", sources("cron,kanban,automation"))
        recents = sources("cron,kanban,automation,subagent")
        self.assertIn("subagent", recents)
        self.assertNotIn("cron", recents)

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

    def doc_path(self, job, profile):
        status, run_rows = self.call("GET", f"/api/cron/jobs/{job}/runs?limit=20" + (f"&profile={profile}" if profile else ""))
        self.assertEqual(status, 200)
        ok = next(run for run in run_rows["runs"] if run["id"].count(":") == 2 and "FAILED" not in run["title"]
                  and "silent" not in run["preview"])
        status, job_row = self.call("GET", f"/api/cron/jobs/{job}" + (f"?profile={profile}" if profile else ""))
        self.assertEqual(status, 200)
        stem = ok["id"].split(":")[2]
        return f"{job_row['hermes_home']}/cron/output/{job}/{stem}.md", ok

    def test_a_routine_names_its_profile_home_like_hermes(self):
        # `_annotate_cron_job`: the routine's home is where its output docs are kept.
        status, job = self.call("GET", "/api/cron/jobs/job_heartbeat?profile=ops")
        self.assertEqual(status, 200)
        self.assertEqual((job["job_id"], job["profile"], job["profile_name"], job["is_default_profile"]),
                         ("job_heartbeat", "ops", "ops", False))
        self.assertEqual(job["hermes_home"], "/Users/demo/.hermes/profiles/ops")
        # A wrong profile hint still finds the job (`_job_owner_profile`).
        status, job = self.call("GET", "/api/cron/jobs/job_heartbeat?profile=researcher")
        self.assertEqual((status, job["profile"]), (200, "ops"))
        status, gateway_job = self.call("GET", "/api/cron/jobs/job_watchdog")
        self.assertEqual((status, gateway_job["hermes_home"]), (200, "/Users/demo/.hermes"))
        self.assertEqual(self.call("GET", "/api/cron/jobs/job_nope?profile=ops"), (404, {"detail": "Job not found"}))
        self.assertEqual(self.call("GET", "/api/cron/jobs/job_heartbeat?profile=nobody"),
                         (404, {"detail": "Profile 'nobody' does not exist."}))
        status, _ = self.call("GET", "/api/cron/jobs/job_heartbeat?profile=Bad%20Name")
        self.assertEqual(status, 400)

    def test_a_script_runs_whole_doc_reads_through_the_file_preview(self):
        for job, profile in (("job_heartbeat", "ops"), ("job_watchdog", None)):
            path, run = self.doc_path(job, profile)
            status, body = self.call("GET", "/api/fs/read-text?path=" + urllib.parse.quote(path)
                                     + (f"&profile={profile}" if profile else ""))
            self.assertEqual(status, 200, body)
            self.assertEqual((body["path"], body["binary"], body["truncated"], body["language"]), (path, False, False, "markdown"))
            self.assertTrue(body["text"].startswith("# Cron Job: "))
            self.assertIn("**Mode:** no_agent (script)\n\n---\n\n", body["text"])
            self.assertEqual(body["byteSize"], len(body["text"].encode()))
            # The runs row is the same doc, collapsed and cut at 180 characters.
            self.assertTrue(" ".join(body["text"].split()).startswith(run["preview"].rstrip("…")))
        path, _ = self.doc_path("job_heartbeat", "ops")
        status, body = self.call("GET", "/api/fs/read-text?path=" + urllib.parse.quote(path) + "&profile=ops")
        self.assertGreater(len(" ".join(body["text"].split())), 180, "the heartbeat says more than its preview")
        self.assertIn("next scrub: Sunday 03:00", body["text"])

    def test_the_file_preview_keeps_its_refusals(self):
        path, _ = self.doc_path("job_heartbeat", "ops")
        folder = path.rsplit("/", 1)[0]
        read = lambda p, extra="": self.call("GET", "/api/fs/read-text?path=" + urllib.parse.quote(p) + extra)
        self.assertEqual(read(""), (400, {"detail": "Path is required"}))
        self.assertEqual(read(path + "\0"), (400, {"detail": "Invalid path"}))
        self.assertEqual(read(folder), (400, {"detail": "Path points to a directory"}))
        self.assertEqual(read(folder + "/2001-01-01_00-00-00.md"), (404, {"detail": "File not found"}))
        self.assertEqual(read(folder + "/../../../.env"), (403, {"detail": "Access to sensitive files is not allowed"}))
        self.assertEqual(read(path, "&profile=nobody"), (404, {"detail": "Profile 'nobody' does not exist."}))
        # `..` resolves before the lookup, as Path.resolve does.
        status, body = read(folder + "/../job_heartbeat/" + path.rsplit("/", 1)[1])
        self.assertEqual((status, body["path"]), (200, path))
        try:
            self.assertEqual(self.call("POST", "/api/mock/cron-output-docs", {"locked": True}), (200, {"locked": True}))
            self.assertEqual(read(path, "&profile=ops"), (403, {"detail": "Path is outside the managed read boundary"}))
        finally:
            self.call("POST", "/api/mock/cron-output-docs", {"locked": False})
        status, log = self.call("GET", "/api/mock/cron-output-docs")
        self.assertIn(path, log["reads"])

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
