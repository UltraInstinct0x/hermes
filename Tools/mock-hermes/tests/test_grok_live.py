"""Hermes Neo: the mock of the box's hermes-bot-grok-live relay (grok_live.py, docs/neo-grok-live.md), refusals and
close codes included.

Starts its own backend on a free port, stdlib only:
    python3 -I -m unittest discover -s Tools/mock-hermes/tests -p test_grok_live.py
"""

import base64
import json
import os
import socket
import struct
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.join(os.path.dirname(HERE), "backend.py")
TOKEN = "grok-live-test-token"
PLUGIN = "/api/plugins/hermes-bot-grok-live/"


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Client:
    """A bare RFC 6455 client: masked text frames out, frames in."""

    def __init__(self, port, token=TOKEN):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        query = f"?token={token}" if token else ""
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {PLUGIN}socket{query} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1)
            if not chunk:
                break
            head += chunk
        self.status = int(head.split(b" ")[1]) if head else 0

    def send(self, event):
        self.send_raw(json.dumps(event).encode())

    def send_raw(self, data):
        mask = os.urandom(4)
        header = bytearray([0x81])
        if len(data) < 126:
            header.append(0x80 | len(data))
        elif len(data) < 65536:
            header += bytes([0x80 | 126]) + struct.pack(">H", len(data))
        else:
            header += bytes([0x80 | 127]) + struct.pack(">Q", len(data))
        self.sock.sendall(bytes(header) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def read_exact(self, count):
        data = b""
        while len(data) < count:
            chunk = self.sock.recv(count - len(data))
            if not chunk:
                raise ConnectionError("closed")
            data += chunk
        return data

    def frame(self):
        """("text", event) or ("close", (code, reason))."""
        first, second = self.read_exact(2)
        length = second & 0x7F
        if length == 126:
            length = struct.unpack(">H", self.read_exact(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", self.read_exact(8))[0]
        payload = self.read_exact(length)
        if first & 0x0F == 0x8:
            code = struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else None
            return "close", (code, payload[2:].decode())
        return "text", json.loads(payload)

    def events_until(self, kind, limit=40):
        seen = []
        for _ in range(limit):
            what, value = self.frame()
            if what == "close":
                raise AssertionError(f"closed {value} before {kind}")
            seen.append(value)
            if value.get("type") == kind:
                return seen
        raise AssertionError(f"no {kind} in {[e.get('type') for e in seen]}")

    def close(self):
        self.sock.close()


class GrokLiveRelay(unittest.TestCase):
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
        self.call("POST", "/api/mock/grok-live",
                  {"installed": True, "signed_in": True, "refuse": None, "idle_seconds": 60, "ask": True})

    def call(self, method, path, body=None, token=TOKEN):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("X-Hermes-Session-Token", token)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"null")

    def closed_with(self, client):
        what, value = client.frame()
        client.close()
        self.assertEqual(what, "close")
        return value

    def test_not_installed_answers_404_for_the_status_and_the_upgrade(self):
        self.call("POST", "/api/mock/grok-live", {"installed": False})
        self.assertEqual(self.call("GET", PLUGIN + "status")[0], 404)
        client = Client(self.port)
        self.assertEqual(client.status, 404)
        client.close()

    def test_status_says_which_sign_in_carries_the_call_and_names_the_fix_without_one(self):
        status, body = self.call("GET", PLUGIN + "status")
        self.assertEqual(status, 200)
        self.assertEqual((body["available"], body["auth"], body["transport"], body["voice"]), (True, "subscription", "relay", "eve"))
        self.call("POST", "/api/mock/grok-live", {"signed_in": False})
        body = self.call("GET", PLUGIN + "status")[1]
        self.assertFalse(body["available"])
        self.assertIn("hermes auth add xai-oauth", body["reason"])
        self.assertEqual(self.call("GET", PLUGIN + "status", token=None)[0], 401)

    def test_the_socket_refuses_with_the_plugins_close_codes(self):
        self.assertEqual(self.closed_with(Client(self.port, token=None)), (4401, "Dashboard sign-in required"))
        self.assertEqual(self.closed_with(Client(self.port, token="wrong"))[0], 4401)
        self.call("POST", "/api/mock/grok-live", {"signed_in": False})
        code, reason = self.closed_with(Client(self.port))
        self.assertEqual(code, 4503)
        self.assertIn("hermes auth add xai-oauth", reason)
        self.call("POST", "/api/mock/grok-live", {"signed_in": True})
        for refused in (4400, 4429, 4502):
            self.call("POST", "/api/mock/grok-live", {"refuse": refused})
            self.assertEqual(self.closed_with(Client(self.port))[0], refused)

    def test_a_frame_over_256_kib_closes_1009(self):
        client = Client(self.port)
        client.send_raw(b"x" * (256 * 1024 + 1))
        self.assertEqual(self.closed_with(client)[0], 1009)

    def test_a_quiet_socket_closes_as_idle(self):
        self.call("POST", "/api/mock/grok-live", {"idle_seconds": 0.5})
        client = Client(self.port)
        self.assertEqual(self.closed_with(client), (1000, "Idle for too long"))

    def test_a_call_hands_the_request_to_hermes_and_reads_the_answer_out(self):
        client = Client(self.port)
        client.send({"type": "session.update", "session": {"voice": "eve", "tools": [{"type": "web_search"}, {"type": "function", "name": "ask_hermes"}]}})
        self.assertEqual(client.frame()[1]["type"], "session.updated")
        silence = base64.b64encode(bytes(4800)).decode()
        for _ in range(10):
            client.send({"type": "input_audio_buffer.append", "audio": silence})
        events = client.events_until("response.function_call_arguments.done")
        heard = next(e for e in events if e["type"] == "conversation.item.input_audio_transcription.completed")
        self.assertEqual(heard["transcript"], "what's on my calendar today")
        call = events[-1]
        self.assertEqual((call["name"], json.loads(call["arguments"])), ("ask_hermes", {"request": "what's on my calendar today"}))
        client.events_until("response.done")
        client.send({"type": "conversation.item.create", "item": {"type": "function_call_output", "call_id": call["call_id"], "output": "{\"status\":\"sent\"}"}})
        client.send({"type": "response.create"})
        said = client.events_until("response.done")
        self.assertIn({"type": "response.output_audio_transcript.done", "transcript": "Asking Hermes now."}, said)
        self.assertTrue(any(e["type"] == "response.output_audio.delta" for e in said))
        client.send({"type": "conversation.item.create", "item": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hermes: two meetings"}]}})
        client.send({"type": "response.create"})
        said = client.events_until("response.done")
        self.assertIn({"type": "response.output_audio_transcript.done", "transcript": "Hermes says: two meetings"}, said)
        client.close()
        time.sleep(0.3)
        log = self.call("GET", "/api/mock/grok-live")[1]["sockets"][-1]
        self.assertEqual(log["audio_chunks"], 10)
        self.assertEqual([e["type"] for e in log["events"]][:2], ["session.update", "conversation.item.create"])
        self.assertEqual(log["events"][0]["tools"], ["web_search", "ask_hermes"])


if __name__ == "__main__":
    unittest.main()
