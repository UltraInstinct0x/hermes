"""Hermes Neo: the mock of the box's talk-desktop plugin (codex_live.py, docs/neo-codex-live.md), refusals included.

Starts its own backend on a free port, stdlib only:
    python3 -I -m unittest discover -s Tools/mock-hermes/tests -p test_codex_live.py
"""

import json
import os
import socket
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.join(os.path.dirname(HERE), "backend.py")
TOKEN = "codex-live-test-token"
PLUGIN = "/api/plugins/talk-desktop/"


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class CodexLiveRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        cls.server = subprocess.Popen(
            [sys.executable, "-I", BACKEND, "--port", str(cls.port), "--gateway-port", str(free_port()), "--token", TOKEN,
             "--quiet-world", "--push-relay", "none"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.port}/", timeout=1)
                return
            except (urllib.error.URLError, ConnectionError, OSError):
                time.sleep(0.2)
        cls.server.kill()
        raise RuntimeError("the mock didn't start")

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(timeout=10)

    def setUp(self):
        self.call("POST", "/api/mock/codex-live", {"installed": False, "signed_in": True, "expired": False})

    def call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        request.add_header("Content-Type", "application/json")
        request.add_header("X-Hermes-Session-Token", TOKEN)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"null")

    def test_not_installed_answers_404_everywhere(self):
        self.assertEqual(self.call("GET", PLUGIN + "codex/status")[0], 404)
        self.assertEqual(self.call("POST", PLUGIN + "codexlive/session", {"offer": "v=0"})[0], 404)

    def test_status_says_whether_the_codex_sign_in_works(self):
        self.call("POST", "/api/mock/codex-live", {"installed": True})
        status, body = self.call("GET", PLUGIN + "codex/status")
        self.assertEqual(status, 200)
        self.assertEqual((body["ok"], body["codexOauth"], body["lane"]), (True, "valid", "codex-oauth"))
        self.call("POST", "/api/mock/codex-live", {"signed_in": False})
        self.assertEqual(self.call("GET", PLUGIN + "codex/status")[1]["codexOauth"], "missing")

    def test_a_sign_in_that_needs_renewing_still_opens_a_session(self):
        self.call("POST", "/api/mock/codex-live", {"installed": True, "expired": True})
        body = self.call("GET", PLUGIN + "codex/status")[1]
        self.assertEqual((body["codexOauth"], body["refreshRequired"]), ("expired", True))
        self.assertEqual(self.call("POST", PLUGIN + "codexlive/session", {"offer": "v=0"})[0], 200)

    def test_a_session_answers_the_offer_on_a_thread(self):
        self.call("POST", "/api/mock/codex-live", {"installed": True})
        status, body = self.call("POST", PLUGIN + "codexlive/session", {"offer": "v=0\r\n", "language": "en"})
        self.assertEqual(status, 200)
        self.assertTrue(body["answer"].startswith("v=0"))
        self.assertTrue(body["threadId"].startswith("thr_mock_"))
        self.assertEqual((body["engine"], body["handoff"], body["version"]), ("codex", "client", "v3"))

    def test_session_refusals(self):
        self.call("POST", "/api/mock/codex-live", {"installed": True})
        self.assertEqual(self.call("POST", PLUGIN + "codexlive/session", {}),
                         (400, {"detail": "falta el SDP offer"}))
        self.assertEqual(self.call("POST", PLUGIN + "codexlive/session", {"offer": "v=0", "profile": "nobody"}),
                         (400, {"detail": "perfil 'nobody' no existe"}))
        self.call("POST", "/api/mock/codex-live", {"signed_in": False})
        self.assertEqual(self.call("POST", PLUGIN + "codexlive/session", {"offer": "v=0"})[0], 502)

    def test_interrupt_needs_a_turn_and_stop_always_answers(self):
        self.call("POST", "/api/mock/codex-live", {"installed": True})
        self.assertEqual(self.call("POST", PLUGIN + "codexlive/interrupt", {})[1]["ok"], False)
        self.assertEqual(self.call("POST", PLUGIN + "codexlive/interrupt", {"turnId": "turn_1", "threadId": "thr"})[1],
                         {"ok": True})
        self.assertEqual(self.call("POST", PLUGIN + "codexlive/stop", {"threadId": "thr"}), (200, {"ok": True}))


if __name__ == "__main__":
    unittest.main()
