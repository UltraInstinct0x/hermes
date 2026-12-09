"""SupertonicProvider against a fake supertonic server (real loopback sockets), plus the server's pure helpers.

The server module is imported with the supertonic package (and numpy when absent) stubbed: only its splitter is tested here.
"""
from __future__ import annotations

import importlib.util
import json
import socketserver
import struct
import sys
import threading
import types
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_provider import PLUGIN_DIR, FakeZip, load_plugin  # noqa: E402

TABLE = str(PLUGIN_DIR / "data" / "aliases.json")


def _load_server():
    if importlib.util.find_spec("numpy") is None:
        sys.modules.setdefault("numpy", types.ModuleType("numpy"))
    package = sys.modules.setdefault("supertonic", types.ModuleType("supertonic"))
    package.TTS = getattr(package, "TTS", None)
    utils = sys.modules.setdefault("supertonic.utils", types.ModuleType("supertonic.utils"))
    if not hasattr(utils, "chunk_text"):
        utils.chunk_text = lambda text, limit: [text[i:i + limit] for i in range(0, len(text), limit)]
    spec = importlib.util.spec_from_file_location("supertonic_server", PLUGIN_DIR / "services" / "supertonic_server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


srv = _load_server()


def frame(kind: bytes, payload: bytes = b"") -> bytes:
    return kind + struct.pack(">I", len(payload)) + payload


def make_handler(pcm_chunks: list[bytes], seen: list):
    class H(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            seen.append(json.loads(self.rfile.readline()))
            self.wfile.write(frame(b"H", b'{"sample_rate": 44100, "channels": 1}'))
            for pcm in pcm_chunks:
                self.wfile.write(frame(b"P", pcm))
            self.wfile.write(frame(b"D"))

    return H


class SupertonicProvider(unittest.TestCase):
    def serve(self, handler):
        s = FakeZip(("127.0.0.1", 0), handler)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        return s.server_address[1]

    def serve_chunks(self, pcm_chunks: list[bytes]):
        seen: list = []
        return self.serve(make_handler(pcm_chunks, seen)), seen

    def provider(self, port: int):
        mod = load_plugin(1, TABLE, BOX_VOICE_SUPERTONIC_PORT=str(port))
        return mod.SupertonicProvider()

    def test_streams_the_chunks_in_order_at_44100(self) -> None:
        port, _ = self.serve_chunks([b"\x01\x00" * 4, b"\x02\x00" * 2])
        p = self.provider(port)
        self.assertEqual((p.streams_pcm, p.stream_sample_rate, p.name), (True, 44_100, "supertonic"))
        self.assertEqual(list(p.stream("Merhaba")), [b"\x01\x00" * 4, b"\x02\x00" * 2])

    def test_voice_and_language_reach_the_service_and_unknown_voice_does_not(self) -> None:
        port, seen = self.serve_chunks([b"\x00\x00"])
        p = self.provider(port)
        list(p.stream("Hello", voice="M2", language="en", speed=1.1))
        list(p.stream("Merhaba", voice="not-a-voice"))
        self.assertEqual(seen[0], {"text": "Hello", "speed": 1.1, "voice": "M2", "lang": "en"})
        self.assertEqual(seen[1], {"text": "Merhaba", "speed": 1.0})

    def test_style_tags_are_passed_through_untouched(self) -> None:
        port, seen = self.serve_chunks([b"\x00\x00"])
        list(self.provider(port).stream("Bu <laugh> komikti."))
        self.assertEqual(seen[0]["text"], "Bu <laugh> komikti.")

    def test_synthesize_writes_a_wav_at_the_service_rate(self) -> None:
        port, _ = self.serve_chunks([b"\x01\x00" * 100])
        out = self.provider(port).synthesize("x", "/tmp/supertonic-test.mp3")
        self.assertTrue(out.endswith(".wav"))
        with wave.open(out) as w:
            self.assertEqual((w.getframerate(), w.getnchannels(), w.getnframes()), (44_100, 1, 100))

    def test_service_error_frame_raises(self) -> None:
        class Bad(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                self.rfile.readline()
                self.wfile.write(frame(b"X", b"boom"))

        with self.assertRaisesRegex(RuntimeError, "supertonic: boom"):
            list(self.provider(self.serve(Bad)).stream("x"))

    def test_unavailable_when_the_service_is_down(self) -> None:
        self.assertFalse(self.provider(1).is_available())


class ServerSplitter(unittest.TestCase):
    def test_sentence_mode_is_one_chunk_per_sentence_and_tiny_ones_ride_along(self) -> None:
        text = "Merhaba Ayşe, hava güzel. Evet. İstersen bakabiliriz, sence nasıl olur? Bu <laugh> komikti."
        self.assertEqual(srv.split_for_streaming(text, "sentence"), [
            "Merhaba Ayşe, hava güzel. Evet.",
            "İstersen bakabiliriz, sence nasıl olur?",
            "Bu <laugh> komikti.",
        ])

    def test_growing_mode_opens_with_the_first_clause(self) -> None:
        text = "Takvimine baktım, yarın saat on dörtte ürün ekibiyle bir toplantın var ve öncesinde boşluğun yok."
        self.assertEqual(srv.split_for_streaming(text), [
            "Takvimine baktım,",
            "yarın saat on dörtte ürün ekibiyle bir toplantın var ve öncesinde boşluğun yok.",
        ])

    def test_growing_mode_keeps_a_short_reply_whole_and_a_tiny_clause_with_its_neighbour(self) -> None:
        self.assertEqual(srv.split_for_streaming("Tamam, hemen bakıyorum."), ["Tamam, hemen bakıyorum."])
        self.assertEqual(srv.split_for_streaming("Evet, tamam. Şimdi bakıyorum."), ["Evet, tamam. Şimdi bakıyorum."])

    def test_growing_mode_chunks_grow_by_at_most_the_growth_factor(self) -> None:
        clauses = ["Birinci bölümde kısa bir giriş var,", "ikinci bölümde ayrıntılar anlatılıyor,", "üçüncü bölümde sonuçlar tartışılıyor,",
                   "dördüncü bölümde öneriler sıralanıyor,", "beşinci bölümde ise kaynaklar listeleniyor,", "ve en sonda kısa bir özet yer alıyor."]
        chunks = srv.split_for_streaming(" ".join(clauses))
        self.assertGreater(len(chunks), 2)
        self.assertLessEqual(len(chunks[0]), 40 + max(len(c) for c in clauses))  # a clause is never cut, so it may overshoot once
        for previous, chunk in zip(chunks, chunks[1:-1]):
            self.assertLessEqual(len(chunk), max(60, int(len(previous) * 2.0)) + max(len(c) for c in clauses))
        self.assertEqual(" ".join(chunks), " ".join(clauses))

    def test_a_clause_without_punctuation_is_not_cut(self) -> None:
        text = "bu cümlede hiç virgül yok ama yine de oldukça uzun bir cümle olduğu için tek parça kalıyor"
        self.assertEqual(srv.split_for_streaming(text), [text])

    def test_empty_and_whitespace_give_no_chunks(self) -> None:
        self.assertEqual(srv.split_for_streaming("  \n "), [])

    def test_frame_layout_matches_the_ema_protocol(self) -> None:
        self.assertEqual(srv.frame(b"D"), b"D\x00\x00\x00\x00")
        self.assertEqual(srv.frame(b"P", b"ab"), b"P\x00\x00\x00\x02ab")


if __name__ == "__main__":
    unittest.main()
