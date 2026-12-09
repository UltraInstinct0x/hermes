"""A Bot Chat's background processes on the session authority (`docs/background-processes.md` §1):
`process.list` and `process.kill` find the chat only on its own profile (4001 `not_found` without it,
gateway/session_ancillary.py@eb729a56), and a process the chat doesn't own is `process_not_found`.
"wait for a reply" is a `message_agent` whose delivery waits for its reply until it's stopped.

    python3 -I -m unittest discover -s Tools/mock-hermes/tests -p test_processes_authority.py
"""

import time
import unittest

from test_sending import MockCase


class AuthorityProcesses(MockCase):
    flags = ("--session-authority", "--hermes-version", "0.23.4")

    def bot_chat(self):
        ws, _, _ = self.open_chat()
        created = self.rpc(ws, "session.create", {"profile": "writer", "title": "Bot Chat"})["result"]
        return ws, created["session_id"]

    def waiting_message(self, ws, sid):
        self.assertIn("result", self.submit(ws, sid, "wait for a reply", submission_id="wait-reply", profile="writer"))
        deadline = time.time() + 20
        while time.time() < deadline:
            listed = self.rpc(ws, "process.list", {"session_id": sid, "profile": "writer"})["result"]["processes"]
            if listed:
                return listed[0]
            time.sleep(0.3)
        self.fail("no process listed")

    def test_the_list_needs_the_bots_profile(self):
        ws, sid = self.bot_chat()
        process = self.waiting_message(ws, sid)
        self.assertIn("bot_mode_dm.py", process["command"])
        self.assertEqual(process["status"], "running")
        refused = self.rpc(ws, "process.list", {"session_id": sid})["error"]
        self.assertEqual((refused["code"], refused["data"]["reason"]), (4001, "not_found"))
        refused = self.rpc(ws, "process.kill", {"session_id": sid, "process_id": process["session_id"]})["error"]
        self.assertEqual(refused["data"]["reason"], "not_found")

    def test_stop_with_the_profile_stops_it_and_a_gone_one_is_process_not_found(self):
        ws, sid = self.bot_chat()
        process = self.waiting_message(ws, sid)
        killed = self.rpc(ws, "process.kill", {"session_id": sid, "profile": "writer", "process_id": process["session_id"]})["result"]
        self.assertEqual(killed["status"], "killed")
        listed = self.rpc(ws, "process.list", {"session_id": sid, "profile": "writer"})["result"]["processes"]
        self.assertEqual(listed[0]["status"], "exited")
        gone = self.rpc(ws, "process.kill", {"session_id": sid, "profile": "writer", "process_id": "proc_nope"})["error"]
        self.assertEqual((gone["code"], gone["data"]["reason"]), (4001, "process_not_found"))


if __name__ == "__main__":
    unittest.main()
