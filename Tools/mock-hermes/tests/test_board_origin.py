"""The default board and the chat a card came from (`docs/board.md` §1): Hermes's `default` board, which no project
owns, holds a card one Bot (Research Buddy) made from its own chat for another (Ada), stopped after a flaky failure,
and a follow-up Ada's worker made that inherits the chat; only Research Buddy's profile has that chat.

    python3 -I -m unittest discover -s Tools/mock-hermes/tests -p test_board_origin.py
"""

import unittest

from test_sending import MockCase

KANBAN = "/api/plugins/kanban"


class BoardOrigin(MockCase):
    def test_the_default_board_is_listed_without_a_project(self):
        boards = self.call("GET", f"{KANBAN}/boards")[1]["boards"]
        default = next(b for b in boards if b["slug"] == "default")
        self.assertIsNone(default["project_id"])

    def test_a_stopped_card_and_its_follow_up_name_the_chat_they_came_from(self):
        stopped = self.call("GET", f"{KANBAN}/tasks/t_074be986?board=default")[1]
        task = stopped["task"]
        self.assertEqual((task["status"], task["block_kind"], task["created_by"], task["assignee"]),
                         ("blocked", "transient", "researcher", "writer"))
        self.assertGreater(task["consecutive_failures"], 0)
        follow_up = self.call("GET", f"{KANBAN}/tasks/t_074be987?board=default")[1]
        self.assertEqual(follow_up["task"]["created_by"], "writer")
        self.assertEqual(follow_up["task"]["session_id"], task["session_id"])
        created = next(e for e in follow_up["events"] if e["kind"] == "created")
        self.assertEqual(created["payload"]["creator_task_id"], "t_074be986")

    def test_only_the_creators_profile_has_the_chat(self):
        session = self.call("GET", f"{KANBAN}/tasks/t_074be986?board=default")[1]["task"]["session_id"]
        ws, _, _ = self.open_chat()
        theirs = self.rpc(ws, "session.resume", {"session_id": session, "profile": "researcher", "omit_messages": True})
        self.assertIn("result", theirs)
        ours = self.rpc(ws, "session.resume", {"session_id": session, "profile": "default", "omit_messages": True})
        self.assertIn("error", ours)

    def test_stop_parks_a_running_card_in_blocked_with_a_manual_reclaim(self):
        # The app's Stop: reclaim, then a reason-less block, so the dispatcher cannot claim it again.
        card = "t_4d90a91c"
        status, _ = self.call("POST", f"{KANBAN}/tasks/{card}/reclaim?board=hermes-app",
                              {"reason": "Stopped from the Hermes app"})
        self.assertEqual(status, 200)
        status, _ = self.call("PATCH", f"{KANBAN}/tasks/{card}?board=hermes-app", {"status": "blocked"})
        self.assertEqual(status, 200)
        detail = self.call("GET", f"{KANBAN}/tasks/{card}?board=hermes-app")[1]
        self.assertEqual(detail["task"]["status"], "blocked")
        reclaimed = [e for e in detail["events"] if e["kind"] == "reclaimed"][-1]
        blocked = [e for e in detail["events"] if e["kind"] == "blocked"][-1]
        self.assertIs(reclaimed["payload"]["manual"], True)
        self.assertIsNone(blocked["payload"]["reason"])
        self.assertLess(reclaimed["id"], blocked["id"])
        self.assertEqual(detail["runs"][-1]["outcome"], "reclaimed", "the block records no run of its own")

    def test_retry_moves_a_stopped_card_back_to_ready(self):
        status, _ = self.call("PATCH", f"{KANBAN}/tasks/t_074be986?board=default", {"status": "ready"})
        self.assertEqual(status, 200)
        self.assertEqual(self.call("GET", f"{KANBAN}/tasks/t_074be986?board=default")[1]["task"]["status"], "ready")

    def test_mark_done_needs_a_summary_for_a_stopped_card_with_no_result(self):
        status, body = self.call("PATCH", f"{KANBAN}/tasks/t_074be986?board=default", {"status": "done"})
        self.assertEqual((status, body["detail"]), (400, "completion blocked: t_074be986 has no result or summary evidence"))
        status, _ = self.call("PATCH", f"{KANBAN}/tasks/t_074be986?board=default",
                              {"status": "done", "summary": "Marked done by hand."})
        self.assertEqual(status, 200)
        self.assertEqual(self.call("GET", f"{KANBAN}/tasks/t_074be986?board=default")[1]["task"]["status"], "done")


if __name__ == "__main__":
    unittest.main()
