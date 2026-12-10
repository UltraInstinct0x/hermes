"""The files a Bot hands over on the desktop surface (docs/neo-desktop-surface.md §2), through the
routes the app reads them with, shaped like Hermes's `hermes_cli/web_routers/files.py`: a text file's
words and a binary file's facts from `/api/fs/read-text`, the bytes from `/api/fs/download`.

    python3 -I -m pytest Tools/mock-hermes/tests/test_desktop_surface.py
"""

import json
import unittest
import urllib.error
import urllib.parse
import urllib.request

from test_sending import MockCase, TOKEN

FOLDER = "/Users/studio/launch-kit"


class DesktopSurfaceFiles(MockCase):
    def get(self, route, path):
        url = f"http://127.0.0.1:{self.port}{route}?path={urllib.parse.quote(path)}"
        request = urllib.request.Request(url)
        request.add_header("X-Hermes-Session-Token", TOKEN)
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, response.headers.get("Content-Type"), response.read()
        except urllib.error.HTTPError as error:
            return error.code, None, error.read()

    def test_a_widget_page_reads_as_text_written_as_the_hint_asks(self):
        status, _, body = self.get("/api/fs/read-text", f"{FOLDER}/usage-chart.html")
        self.assertEqual(status, 200)
        text = json.loads(body)
        self.assertFalse(text["binary"])
        self.assertIn("var(--foreground)", text["text"])
        self.assertIn("data-hermes-send", text["text"])
        self.assertNotIn("background:#", text["text"].replace(" ", ""))

    def test_a_pdf_answers_its_facts_without_text_and_downloads_whole(self):
        status, _, body = self.get("/api/fs/read-text", f"{FOLDER}/launch-plan.pdf")
        self.assertEqual(status, 200)
        facts = json.loads(body)
        self.assertEqual((facts["binary"], facts["text"], facts["mimeType"]), (True, "", "application/pdf"))
        status, kind, data = self.get("/api/fs/download", f"{FOLDER}/launch-plan.pdf")
        self.assertEqual((status, kind), (200, "application/pdf"))
        self.assertTrue(data.startswith(b"%PDF-1.4") and data.rstrip().endswith(b"%%EOF"))
        self.assertEqual(len(data), facts["byteSize"])

    def test_the_picture_is_a_png_and_other_paths_keep_the_projects_answers(self):
        status, kind, data = self.get("/api/fs/download", f"{FOLDER}/launch-shot.png")
        self.assertEqual((status, kind), (200, "image/png"))
        self.assertTrue(data.startswith(b"\x89PNG"))
        status, _, _ = self.get("/api/fs/download", f"{FOLDER}/missing.png")
        self.assertEqual(status, 403, "outside the project, as the read boundary answers")


if __name__ == "__main__":
    unittest.main()
