"""The STT provider end to end against a fake zip_server (real loopback sockets, the real wire protocol).

The Hermes base classes are replaced by minimal stand-ins so this runs without a Hermes install.
"""
from __future__ import annotations

import importlib.util
import json
import os
import socketserver
import struct
import sys
import threading
import types
import unittest
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
VERSION = json.loads((PLUGIN_DIR / "data" / "aliases.json").read_text(encoding="utf-8"))["version"]


def _install_hermes_stubs() -> None:
    agent = types.ModuleType("agent")
    agent.__path__ = []  # type: ignore[attr-defined]
    tp = types.ModuleType("agent.transcription_provider")
    tp.TranscriptionProvider = type("TranscriptionProvider", (), {})
    tp.TranscriptionStreamSession = type("TranscriptionStreamSession", (), {})
    tts = types.ModuleType("agent.tts_provider")
    tts.TTSProvider = type("TTSProvider", (), {})
    sys.modules.update({"agent": agent, "agent.transcription_provider": tp, "agent.tts_provider": tts})


class FakeZip(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def make_handler(final_text: str):
    class H(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            self.wfile.write(b'{"type":"ready"}\n')
            while True:
                head = self.rfile.read(5)
                if len(head) < 5:
                    return
                kind, n = head[:1], struct.unpack(">I", head[1:])[0]
                if n:
                    self.rfile.read(n)
                if kind == b"A":
                    self.wfile.write((json.dumps({"type": "partial", "text": final_text[:5]}) + "\n").encode())
                elif kind == b"E":
                    self.wfile.write((json.dumps({"type": "final", "text": final_text}, ensure_ascii=False) + "\n").encode())
                    return

    return H


def load_plugin(port: int, table_path: str, **env: str):
    os.environ.update({"BOX_VOICE_STT_PORT": str(port), "BOX_VOICE_ALIASES": table_path, **env})
    _install_hermes_stubs()
    name = f"hermes_plugins_boxvoice_{port}"
    spec = importlib.util.spec_from_file_location(name, PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)])
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = name
    mod.__path__ = [str(PLUGIN_DIR)]  # type: ignore[attr-defined]
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class ProviderAliasing(unittest.TestCase):
    def serve(self, text: str):
        srv = FakeZip(("127.0.0.1", 0), make_handler(text))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def run_utterance(self, mod) -> dict:
        provider = mod.ZipformerProvider()
        session = provider.open_stream_session(language="tr")
        session.push_audio(b"\x00\x00" * 160)
        return session.finalize()

    def test_final_is_corrected_and_marked(self) -> None:
        port = self.serve("cat sayfasini ac")
        mod = load_plugin(port, str(PLUGIN_DIR / "data" / "aliases.json"))
        res = self.run_utterance(mod)
        self.assertTrue(res["success"])
        self.assertEqual(res["transcript"], "chat sayfasini ac")
        self.assertEqual(res["raw_transcript"], "cat sayfasini ac")
        self.assertTrue(res["aliased"])
        self.assertEqual(res["provider"], "zipformer+alias(" + VERSION + "):chat-page")

    def test_negatives_are_untouched_but_the_table_is_named(self) -> None:
        for text in ("my cat is sleeping", "fed faiz oranini", "cad cizimini gonder"):
            port = self.serve(text)
            mod = load_plugin(port, str(PLUGIN_DIR / "data" / "aliases.json"))
            res = self.run_utterance(mod)
            self.assertEqual(res["transcript"], text)
            self.assertFalse(res["aliased"])
            self.assertTrue(res["provider"].startswith("zipformer+alias("))

    def test_kill_switch_returns_the_plain_provider_result(self) -> None:
        port = self.serve("cat sayfasini ac")
        mod = load_plugin(port, str(PLUGIN_DIR / "data" / "aliases.json"), BOX_VOICE_ALIASES_ENABLED="0")
        res = self.run_utterance(mod)
        self.assertEqual(res, {"success": True, "transcript": "cat sayfasini ac", "provider": "zipformer"})
        os.environ["BOX_VOICE_ALIASES_ENABLED"] = "1"

    def test_signal_none_keeps_the_provider_name_clean(self) -> None:
        port = self.serve("cat sayfasini ac")
        mod = load_plugin(port, str(PLUGIN_DIR / "data" / "aliases.json"), BOX_VOICE_ALIAS_SIGNAL="none")
        res = self.run_utterance(mod)
        self.assertEqual(res["provider"], "zipformer")
        self.assertEqual(res["transcript"], "chat sayfasini ac")
        os.environ["BOX_VOICE_ALIAS_SIGNAL"] = "provider"

    def test_missing_table_means_untouched_transcript(self) -> None:
        port = self.serve("cat sayfasini ac")
        mod = load_plugin(port, "/nonexistent/aliases.json")
        res = self.run_utterance(mod)
        self.assertEqual(res["transcript"], "cat sayfasini ac")
        self.assertEqual(res["provider"], "zipformer")

    def test_service_down_is_an_error_not_a_crash(self) -> None:
        mod = load_plugin(1, str(PLUGIN_DIR / "data" / "aliases.json"))
        with self.assertRaises(OSError):
            mod.ZipformerProvider().open_stream_session()


if __name__ == "__main__":
    unittest.main()
