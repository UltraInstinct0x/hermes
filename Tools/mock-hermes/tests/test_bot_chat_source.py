"""A Bot Chat's platform is the `source` its create named (gateway/session_policy.py `SURFACES`): `gui` runs as the
desktop, and a create without one is filed as `cli`, the plain-terminal hint that tells the model Markdown doesn't
render.

    python3 -I -m unittest discover -s Tools/mock-hermes/tests -p test_bot_chat_source.py
"""

import unittest

from test_sending import MockCase


class BotChatSource(MockCase):
    def stored_source(self, ws, sid, stored, profile):
        self.events, self.requests = [], []
        self.rpc(ws, "prompt.submit", {"session_id": sid, "text": "hello"})
        # The session detail is the raw row, `source` included (hermes_cli/web_routers/sessions.py).
        status, body = self.call("GET", f"/api/sessions/{stored}?profile={profile}")
        self.assertEqual(status, 200)
        return body["source"]

    def test_a_gui_create_runs_as_the_desktop(self):
        self.events, self.requests = [], []
        ws, sid, stored = self.open_chat(profile="ops", title="Bot Chat", hidden=True, source="gui")
        self.assertEqual(self.stored_source(ws, sid, stored, "ops"), "desktop")

    def test_a_create_without_a_source_is_the_cli(self):
        self.events, self.requests = [], []
        ws, sid, stored = self.open_chat(profile="ops", title="Bot Chat", hidden=True)
        self.assertEqual(self.stored_source(ws, sid, stored, "ops"), "cli")


if __name__ == "__main__":
    unittest.main()
