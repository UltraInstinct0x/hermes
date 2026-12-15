"""`--showcase-requests` (showcase.py): every way the app asks, waiting at once, each where the app reads it.

    python3 -I -m unittest discover -s Tools/mock-hermes/tests -p test_showcase.py
"""

import json
import unittest
import urllib.parse
import urllib.request

from test_sending import MockCase, TOKEN
from test_audio import Socket

KANBAN = "/api/plugins/kanban"
PHONE = "/api/plugins/hermes-bot-phone"
ICONS = "/Users/studio/Code/hermes-site/design/app-icon"


class Showcase(MockCase):
    flags = ("--showcase-requests",)

    def socket(self):
        ws = Socket(self.port, f"/api/ws?token={TOKEN}")
        self.addCleanup(ws.close)
        ws.sock.settimeout(20)
        self.next_id = 0
        return ws

    def bot_chat(self, ws, profile):
        rows = self.rpc(ws, "session.list", {"profile": profile, "include_hidden": True})["result"]["sessions"]
        return next(row for row in rows if row["title"] == "Bot Chat")

    def test_the_ledger_lists_two_approvals_and_a_question_from_three_bots(self):
        status, ledger = self.call("GET", "/bff/ledger", headers={"Cookie": f"bff_device={TOKEN}"})
        self.assertEqual(status, 200)
        rows = {(row["profile_id"], row["kind"]): row for row in ledger["open"]}
        self.assertEqual(set(rows), {("default", "approval"), ("ops", "approval"), ("writer", "clarify")})
        self.assertTrue(rows[("default", "approval")]["prompt"].startswith("rm -rf build/ && xcodebuild -scheme Hermes"))
        self.assertEqual([q["choices"] for q in rows[("writer", "clarify")]["choices"]], [["main", "release/1.3", "neo"]])

    def test_each_request_waits_in_a_chat_of_its_own_the_flagged_one_marked(self):
        ws = self.socket()
        found = {}
        for profile in ("default", "ops", "writer", "researcher"):
            rows = self.rpc(ws, "session.list", {"profile": profile, "include_hidden": True})["result"]["sessions"]
            for chat in rows:
                snapshot = self.rpc(ws, "session.resume", {"session_id": chat["id"], "profile": profile,
                                                           "omit_messages": True})["result"]
                for request in snapshot["open_requests"]:
                    self.assertTrue(snapshot["running"])
                    found[(profile, chat["title"])] = (request["method"], request["params"].get("smart_denied"))
        self.assertEqual(found, {("default", "Clean rebuild"): ("approval", False), ("ops", "Bot Chat"): ("approval", True),
                                 ("writer", "Bot Chat"): ("clarify", None)})
        # No widget question shares a chat with them.
        output = self.rpc(ws, "command.dispatch", {"name": "app-widgets", "arg": "open {}"})["result"]["output"]
        widget_chats = [entry["session_id"] for entry in json.loads(output)["open"]]
        self.assertEqual(len(set(widget_chats)), 4)
        native_chats = {chat["id"] for profile in ("default", "ops", "writer")
                        for chat in self.rpc(ws, "session.list", {"profile": profile, "include_hidden": True})["result"]["sessions"]
                        if (profile, chat["title"]) in found}
        self.assertFalse(native_chats & set(widget_chats))

    def test_four_widget_questions_wait_from_four_bots(self):
        ws = self.socket()
        output = self.rpc(ws, "command.dispatch", {"name": "app-widgets", "arg": "open {}"})["result"]["output"]
        waiting = {entry["bot"]: entry for entry in json.loads(output)["open"]}
        self.assertEqual({bot: (e["type"], e.get("select")) for bot, e in waiting.items()},
                         {"researcher": ("choice", "one"), "ops": ("approval", None), "writer": ("form", None),
                          "hermes": ("choice", "many")})
        single = waiting["researcher"]
        self.assertEqual(len(single["options"]), 3)
        self.assertTrue(all(single["details"]))

    def test_the_icon_card_offers_two_picks_and_names_adas_chat(self):
        status, card = self.call("GET", f"{KANBAN}/tasks/t_1c0a5e11?board=hermes-app")
        self.assertEqual(status, 200)
        task = card["task"]
        self.assertEqual((task["title"], task["status"], task["block_kind"], task["assignee"], task["created_by"]),
                         ("Pick the new app icon", "blocked", "needs_input", "writer", "writer"))
        blocked = [e for e in card["events"] if e["kind"] == "blocked"][-1]["payload"]
        self.assertEqual(blocked["options"], ["Rounded", "Flat"])
        # The tree and Library read the chat's assistant text for paths, in the profile that made the card.
        status, rows = self.call("GET", f"/api/sessions/{task['session_id']}/messages?profile=writer")
        self.assertEqual(status, 200)
        said = " ".join(row["content"] or "" for row in rows["messages"] if row["role"] == "assistant")
        paths = [f"{ICONS}/icon-rounded.svg", f"{ICONS}/icon-flat.svg"]
        for path in paths:
            self.assertIn(f"`{path}`", said)
        listed = self.call("GET", "/api/sessions?order=recent&limit=30&exclude_sources=cron&profile=writer")[1]
        self.assertIn(task["session_id"], [row["id"] for row in listed["sessions"]])
        bodies = [self.download(path) for path in paths]
        self.assertTrue(all(body.startswith(b"<svg") for body in bodies))
        self.assertNotEqual(bodies[0], bodies[1])

    def download(self, path):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/fs/download?"
                                         + urllib.parse.urlencode({"path": path, "profile": "writer"}))
        request.add_header("X-Hermes-Session-Token", TOKEN)
        with urllib.request.urlopen(request, timeout=20) as response:
            self.assertEqual(response.headers["Content-Type"], "image/svg+xml")
            return response.read()

    def test_the_release_notes_card_asks_in_words(self):
        card = self.call("GET", f"{KANBAN}/tasks/t_1c0a5e12?board=hermes-app")[1]
        blocked = [e for e in card["events"] if e["kind"] == "blocked"][-1]["payload"]
        self.assertEqual((card["task"]["block_kind"], blocked.get("options")), ("needs_input", None))

    def test_a_phone_change_waits_for_the_first_phone_sharing_its_calendar(self):
        device = {"id": "showcase-phone-01", "name": "iPhone"}
        status, synced = self.call("POST", f"{PHONE}/sync", {"device": device, "sharing": {"calendar": True},
                                                             "datasets": {}})
        self.assertEqual(status, 200)
        [change] = synced["changes"]
        self.assertEqual((change["kind"], change["auto"], change["profile"]), ("update_event", False, "default"))


if __name__ == "__main__":
    unittest.main()
