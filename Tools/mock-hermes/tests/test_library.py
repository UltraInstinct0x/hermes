"""What Library reads (docs/neo-library.md §2), through routes the app already calls, shaped like the
pinned Hermes's: a Bot's `GET /api/sessions?profile=` and `GET /api/sessions/{id}/messages`, the
gateway's own `GET /api/sessions/{id}/messages`, and `/api/fs/download` for the files a reply
names, refusals included.

    python3 -I -m pytest Tools/mock-hermes/tests/test_library.py
"""

import json
import unittest
import urllib.error
import urllib.parse
import urllib.request

from test_sending import KEY, MockCase, TOKEN

ROOT = "/Users/studio/Code/hermes-site"


class LibrarySources(MockCase):
    def launch_kit(self):
        status, body = self.call("GET", "/api/sessions?order=recent&limit=30&profile=writer")
        self.assertEqual(status, 200)
        return next(row for row in body["sessions"] if row["title"] == "Launch kit")

    def rows(self, sid, profile="writer", limit=60):
        status, body = self.call("GET", f"/api/sessions/{sid}/messages?limit={limit}&offset=0&order=latest"
                                         f"&include_compacted=true&profile={profile}")
        self.assertEqual(status, 200)
        return body["messages"]

    def download(self, path):
        url = f"http://127.0.0.1:{self.port}/api/fs/download?path={urllib.parse.quote(path)}"
        request = urllib.request.Request(url)
        request.add_header("X-Hermes-Session-Token", TOKEN)
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"null")

    def test_the_bots_chat_is_listed_with_its_rows(self):
        chat = self.launch_kit()
        self.assertGreater(chat["message_count"], 0)
        rows = self.rows(chat["id"])
        replies = [row["content"] for row in rows if row["role"] == "assistant" and row["content"]]
        self.assertEqual(sum("```html" in text for text in replies), 2, "two versions of the banner")
        self.assertTrue(any("```svg" in text for text in replies))
        self.assertTrue(any("```python" in text for text in replies))
        named = next(text for text in replies if "Where" in text or "README" in text)
        self.assertIn(f"]({ROOT}/README.md)", named)
        self.assertIn(f"`{ROOT}/public/beta.html`", named)

    def test_media_cards_are_widget_tool_rows_and_one_is_private(self):
        rows = self.rows(self.launch_kit()["id"])
        cards = [json.loads(row["content"])["payload"] for row in rows if row["role"] == "tool" and row["tool_name"] == "widget"]
        self.assertEqual([card["sensitivity"] for card in cards], ["normal", "private"])
        self.assertTrue(all(item["media"]["src"].startswith("hermes-file:") for card in cards for item in card["items"]))
        # Every tool row answers a call its assistant row made.
        calls = {call["id"] for row in rows for call in (row.get("tool_calls") or [])}
        self.assertTrue({row["tool_call_id"] for row in rows if row["role"] == "tool"} <= calls)

    def test_a_short_page_is_the_newest_rows(self):
        sid = self.launch_kit()["id"]
        everything = self.rows(sid, limit=500)
        newest = self.rows(sid, limit=3)
        self.assertEqual([row["id"] for row in newest], [row["id"] for row in everything[-3:]])

    def test_the_named_files_read_and_the_refusals_match_hermes(self):
        for path in (f"{ROOT}/README.md", f"{ROOT}/diagrams/launch-flow.png", f"{ROOT}/media/walkthrough.mp4"):
            status, data = self.download(path)
            self.assertEqual(status, 200, path)
            self.assertTrue(data)
        self.assertEqual(self.download(f"{ROOT}/pairing/screen.mp4"),
                         (403, {"detail": "Access to sensitive files is not allowed"}))
        self.assertEqual(self.download("/etc/hosts"), (403, {"detail": "Path is outside the managed read boundary"}))
        self.assertEqual(self.download(f"{ROOT}/docs/only-an-example.md"), (404, {"detail": "File not found"}))

    def test_an_unknown_chat_or_bot_is_refused_like_hermes(self):
        status, body = self.call("GET", "/api/sessions/nope/messages?limit=60&order=latest&profile=writer")
        self.assertEqual((status, body["detail"]), (404, "Session not found"))
        status, body = self.call("GET", "/api/sessions?order=recent&limit=30&profile=nobody")
        self.assertEqual((status, body["detail"]), (404, "Profile 'nobody' does not exist."))
        status, _ = self.call("GET", "/api/sessions?order=recent&limit=101&profile=writer")
        self.assertEqual(status, 422)
        status, body = self.call("GET", f"/api/sessions/{self.launch_kit()['id']}/messages?limit=60&order=sideways&profile=writer")
        self.assertEqual((status, body["detail"]), (400, "order must be one of: oldest, latest"))

    def test_hermess_own_chats_are_read_on_the_gateway(self):
        status, body = self.call("GET", "/api/sessions?limit=50", port=self.gateway)
        self.assertEqual(status, 200)
        pricing = next(row for row in body["data"] if "ricing" in (row.get("title") or ""))
        status, page = self.call("GET", f"/api/sessions/{pricing['id']}/messages?limit=60&offset=0&order=latest", port=self.gateway)
        self.assertEqual(status, 200)
        self.assertTrue(any("```html" in (row.get("content") or "") for row in page["data"]))
        status, body = self.call("GET", "/api/sessions/nope/messages?limit=60", port=self.gateway)
        self.assertEqual((status, body["error"]["code"]), (404, "session_not_found"))


if __name__ == "__main__":
    unittest.main()
