"""NemotronProvider against a fake nemotron server (real loopback sockets), plus the server's pure helpers.

The server module is imported without sherpa-onnx or numpy (both are imported lazily inside it).
"""
from __future__ import annotations

import importlib.util
import io
import json
import socket
import socketserver
import struct
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_provider import PLUGIN_DIR, VERSION, FakeZip, load_plugin  # noqa: E402

_spec = importlib.util.spec_from_file_location("nemotron_server", PLUGIN_DIR / "services" / "nemotron_server.py")
srv = importlib.util.module_from_spec(_spec)
sys.modules["nemotron_server"] = srv
_spec.loader.exec_module(srv)

TABLE = str(PLUGIN_DIR / "data" / "aliases.json")


def make_handler(final_text: str, seen: list):
    class H(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            self.wfile.write(b'{"type":"ready"}\n')
            while True:
                head = self.rfile.read(5)
                if len(head) < 5:
                    return
                kind, n = head[:1], struct.unpack(">I", head[1:])[0]
                payload = self.rfile.read(n) if n else b""
                seen.append((kind, payload))
                if kind == b"A":
                    for text in (final_text[:3], final_text[:6]):
                        self.wfile.write((json.dumps({"type": "partial", "text": text}) + "\n").encode())
                elif kind == b"E":
                    self.wfile.write((json.dumps({"type": "final", "text": final_text}, ensure_ascii=False) + "\n").encode())
                    return

    return H


class NemotronProvider(unittest.TestCase):
    def serve(self, text: str):
        seen: list = []
        s = FakeZip(("127.0.0.1", 0), make_handler(text, seen))
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        return s.server_address[1], seen

    def plugin(self, port: int, **env: str):
        return load_plugin(1, TABLE, BOX_VOICE_NEMOTRON_PORT=str(port), **env)

    def one_utterance(self, mod, language=None) -> dict:
        session = mod.NemotronProvider().open_stream_session(language=language)
        session.push_audio(b"\x00\x00" * 160)
        return session.finalize()

    def test_identity_and_streaming_flag(self) -> None:
        mod = self.plugin(8853)
        p = mod.NemotronProvider()
        self.assertEqual(p.name, "nemotron")
        self.assertEqual(p.default_model(), "nvidia/nemotron-3.5-asr-streaming-0.6b")
        self.assertTrue(p.streaming_capable)  # stays true while the service is down: no "no live STT" answer
        self.assertEqual(mod.NEMOTRON_PORT, 8853)

    def test_port_comes_from_env_and_zipformer_keeps_its_own(self) -> None:
        port, _ = self.serve("x")
        mod = self.plugin(port)
        self.assertEqual(mod.NEMOTRON_PORT, port)
        self.assertEqual(mod.STT_PORT, 1)
        self.assertTrue(mod.NemotronProvider().is_available())
        self.assertFalse(mod.ZipformerProvider().is_available())

    def test_session_yields_partials_then_final_with_aliases(self) -> None:
        port, seen = self.serve("cat sayfasini ac")
        mod = self.plugin(port)
        session = mod.NemotronProvider().open_stream_session(language="tr")
        session.push_audio(b"\x00\x00" * 160)
        for _ in range(100):
            if session.partial_transcript() == "cat sa":
                break
            threading.Event().wait(0.02)
        self.assertEqual(session.partial_transcript(), "cat sa")
        res = session.finalize()
        self.assertTrue(res["success"])
        self.assertEqual(res["transcript"], "chat sayfasini ac")
        self.assertEqual(res["raw_transcript"], "cat sayfasini ac")
        self.assertEqual(res["provider"], "nemotron+alias(" + VERSION + "):chat-page")
        self.assertEqual([k for k, _ in seen], [b"L", b"A", b"E"])
        self.assertEqual(seen[0][1], b"tr")

    def test_no_language_sends_no_control_frame(self) -> None:
        port, seen = self.serve("merhaba")
        self.one_utterance(self.plugin(port))
        self.assertEqual([k for k, _ in seen], [b"A", b"E"])

    def test_signal_none_and_kill_switch_use_the_nemotron_label(self) -> None:
        port, _ = self.serve("cat sayfasini ac")
        res = self.one_utterance(self.plugin(port, BOX_VOICE_ALIAS_SIGNAL="none"))
        self.assertEqual((res["provider"], res["transcript"]), ("nemotron", "chat sayfasini ac"))
        res = self.one_utterance(self.plugin(port, BOX_VOICE_ALIAS_SIGNAL="provider", BOX_VOICE_ALIASES_ENABLED="0"))
        self.assertEqual(res, {"success": True, "transcript": "cat sayfasini ac", "provider": "nemotron"})
        self.plugin(port, BOX_VOICE_ALIASES_ENABLED="1")

    def test_service_down_is_an_error_not_a_crash(self) -> None:
        mod = self.plugin(1)
        with self.assertRaises(OSError):
            mod.NemotronProvider().open_stream_session()

    def test_register_adds_both_stt_providers(self) -> None:
        mod = self.plugin(8853)
        names: list = []
        ctx = type("Ctx", (), {"register_transcription_provider": lambda s, p: names.append(p.name),
                               "register_tts_provider": lambda s, p: names.append(p.name)})()
        mod.register(ctx)
        self.assertEqual(names, ["zipformer", "nemotron", "ema", "supertonic"])


class FakeRecognizer:
    """Records the language each stream was opened with; never hears anything."""

    def __init__(self) -> None:
        self.languages: list = []

    def create_stream(self):
        languages = self.languages

        class Stream:
            def set_option(self, key, value) -> None:
                languages.append((key, value))

            def accept_waveform(self, *_a) -> None:
                pass

            def input_finished(self) -> None:
                pass

        return Stream()

    def is_ready(self, _s) -> bool:
        return False

    def get_result(self, _s) -> str:
        return ""

    def is_endpoint(self, _s) -> bool:
        return False


class ClientLanguageHint(unittest.TestCase):
    """The gateway sends 'en' on every call; the service must not decode Turkish speech with the English prompt."""

    def session(self, honor: bool, hint: bytes) -> list:
        fake = FakeRecognizer()
        handler = type("H", (srv.Handler,), {"recognizer": fake, "honor_client_language": honor})
        server = FakeZip(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with socket.create_connection(server.server_address, timeout=5) as sock:
            f = sock.makefile("rwb")
            f.readline()  # ready
            for kind, payload in ((b"L", hint), (b"A", b"\x00\x00" * 160), (b"E", b"")):
                f.write(kind + struct.pack(">I", len(payload)) + payload)
            f.flush()
            f.readline()  # final
        return fake.languages

    def test_the_hint_is_ignored_by_default(self) -> None:
        self.assertEqual(self.session(False, b"en"), [("language", "auto")])

    def test_the_hint_is_used_when_the_service_is_told_to_honor_it(self) -> None:
        self.assertEqual(self.session(True, b"en"), [("language", "en")])


class ServerHelpers(unittest.TestCase):
    def test_frame_roundtrip_and_eof(self) -> None:
        raw = b"L" + struct.pack(">I", 2) + b"tr" + b"E" + struct.pack(">I", 0)
        f = io.BytesIO(raw)
        self.assertEqual(srv.read_frame(f), (b"L", b"tr"))
        self.assertEqual(srv.read_frame(f), (b"E", b""))
        self.assertIsNone(srv.read_frame(f))

    def test_truncated_payload_means_client_left(self) -> None:
        self.assertIsNone(srv.read_frame(io.BytesIO(b"A" + struct.pack(">I", 10) + b"abc")))

    def test_oversized_frame_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            srv.read_frame(io.BytesIO(b"A" + struct.pack(">I", srv.MAX_FRAME + 1)))

    def test_language_control_frame(self) -> None:
        self.assertEqual(srv.parse_language(b"tr"), "tr")
        self.assertEqual(srv.parse_language(b"EN"), "en")
        self.assertEqual(srv.parse_language(b"tr-TR"), "tr")
        self.assertEqual(srv.parse_language(b"en_US"), "en")
        for bad in (b"", b"auto", b"\xff\xfe", b"t", b"12"):
            self.assertIsNone(srv.parse_language(bad))

    def test_partials_are_deduplicated(self) -> None:
        t = srv.PartialTracker()
        self.assertIsNone(t.update(""))
        self.assertEqual(t.update(" merhaba "), "merhaba")
        self.assertIsNone(t.update("merhaba"))
        self.assertEqual(t.update("merhaba dunya"), "merhaba dunya")
        self.assertIsNone(t.update("merhaba dunya"))

    def test_pcm_trim_and_text_of(self) -> None:
        self.assertEqual(srv.trim_pcm(b"\x01\x02\x03"), b"\x01\x02")
        self.assertEqual(srv.text_of(" abc "), "abc")
        self.assertEqual(srv.text_of(type("R", (), {"text": " x "})()), "x")


if __name__ == "__main__":
    unittest.main()
