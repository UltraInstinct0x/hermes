"""`/app-widgets open` as the mock plays it (widgets.py, docs/widgets.md §11): the questions still
waiting, the ones settled, the one-widget check, and upstream's copies, where the command is unknown.

Loads widgets.py directly, no server, stdlib only:
    python3 -I -m unittest discover -s Tools/mock-hermes/tests
"""

import importlib.util
import json
import os
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))


def load():
    spec = importlib.util.spec_from_file_location("mock_widgets_open", os.path.join(os.path.dirname(HERE), "widgets.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OpenCommand(unittest.TestCase):
    def setUp(self):
        self.widgets = load()
        self.bot = {"name": "Ops", "bot": "ops"}

    def run_command(self, body="{}"):
        with mock.patch("builtins.print"):
            line = self.widgets.command("open " + body)
        self.assertNotIn("\n", line)
        return json.loads(line)

    def ask(self, kind="choice", **changes):
        _, raw = self.widgets.examples(kind)[0]
        raw.update(changes)
        return self.widgets.op_create({**raw, "__producer": self.bot}, "stored-ops")["payload"]

    def test_an_open_choice_is_listed_with_its_chat_and_labels(self):
        payload = self.ask()
        entry, = self.run_command()["open"]
        self.assertEqual((entry["id"], entry["rev"], entry["state"], entry["type"]), (payload["id"], 1, "open", "choice"))
        self.assertEqual((entry["bot"], entry["session_id"], entry["select"]), ("ops", "stored-ops", "one"))
        self.assertEqual(entry["options"], [o["label"] for o in payload["options"]])
        self.assertFalse(entry["private"] or entry["requires_signature"])

    def test_an_answer_moves_it_to_recent(self):
        payload = self.ask()
        option = payload["options"][0]["id"]
        with mock.patch("builtins.print"):
            steps = self.widgets.answer_script(f"[widget {payload['id']} rev 1] answer\n" + json.dumps(
                {"mid": "m-1", "values": {"selected": [option]}, "device": "iPhone"}))
        self.assertTrue(any(step[0] == "tool" and step[1].get("op") == "resolve" for step in steps))
        answer = self.run_command()
        self.assertEqual(answer["open"], [])
        self.assertEqual([(e["id"], e["state"], e["resolution"]) for e in answer["recent"]], [(payload["id"], "resolved", "done")])
        self.assertEqual(self.run_command(json.dumps({"id": payload["id"]}))["recent"][0]["state"], "resolved")

    def test_private_widgets_carry_no_words(self):
        self.ask(sensitivity="private")
        entry, = self.run_command()["open"]
        self.assertTrue(entry["private"])
        self.assertFalse({"title", "question", "options"} & entry.keys())

    def test_a_replaced_question_no_longer_waits(self):
        old = self.ask()
        new = self.ask(supersedes=old["id"])
        self.assertEqual([e["id"] for e in self.run_command()["open"]], [new["id"]])
        self.assertEqual(self.run_command(json.dumps({"id": old["id"]})), {"ok": True, "open": [], "recent": []})

    def test_a_replacement_in_another_chat_leaves_the_question_waiting(self):
        old = self.ask()
        _, raw = self.widgets.examples("choice")[0]
        raw["supersedes"] = old["id"]
        self.widgets.op_create({**raw, "__producer": self.bot}, "stored-elsewhere")
        self.assertEqual(len(self.run_command()["open"]), 2)

    def test_an_answer_behind_face_id_is_marked_signed(self):
        self.ask(actions=[{"id": "answer", "label": "Book it", "requires": "authentication"}])
        entry, = self.run_command()["open"]
        self.assertTrue(entry["requires_signature"])
        self.assertEqual(len(entry["details"]), len(entry["options"]))

    def test_bad_ids_are_refused(self):
        self.assertFalse(self.run_command('{"id": "../keys"}')["ok"])
        self.assertEqual(self.run_command('{"id": "w_nothere1"}'), {"ok": True, "open": [], "recent": []})

    def test_upstreams_copies_have_no_open(self):
        self.widgets.PLUGIN["open"] = False
        self.assertEqual(self.run_command(), {"ok": False, "error": "unknown command 'open'"})
        self.widgets.PLUGIN.update(open=True, version="1.5.0")
        self.assertEqual(self.run_command(), {"ok": False, "error": "unknown command 'open'"})


if __name__ == "__main__":
    unittest.main()

    def test_a_bot_chat_bound_as_gui_reads_open(self):
        # Neo sends `/app-widgets open` through a Bot's open Bot Chat, which Hermes binds as `gui`.
        self.assertEqual(self.widgets.PLUGIN["platform"], "gui")
        self.assertTrue(self.run_command()["ok"])
        for platform in ("desktop", "tui", "cli", "local", "api_server"):
            self.widgets.PLUGIN["platform"] = platform
            self.assertTrue(self.run_command()["ok"], platform)

    def test_a_messaging_chat_cant_read_open(self):
        self.widgets.PLUGIN["platform"] = "telegram"
        reply = self.run_command()
        self.assertFalse(reply["ok"])
        self.assertIn("not telegram", reply["error"])
