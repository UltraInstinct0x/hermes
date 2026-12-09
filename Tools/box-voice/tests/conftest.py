"""Hermes stand-ins, installed before pytest imports the plugin package.

The plugin's __init__.py imports `agent.transcription_provider` and `agent.tts_provider` from Hermes
core. pytest imports the package while it sets up the tests, so without Hermes (CI) the stubs must
already be in sys.modules. A real Hermes install is left alone.
"""
from __future__ import annotations

import sys
import types

if "agent.transcription_provider" not in sys.modules:
    try:
        import agent.transcription_provider  # noqa: F401  (a real Hermes install)
    except ImportError:
        agent = types.ModuleType("agent")
        agent.__path__ = []  # type: ignore[attr-defined]
        transcription = types.ModuleType("agent.transcription_provider")
        transcription.TranscriptionProvider = type("TranscriptionProvider", (), {})
        transcription.TranscriptionStreamSession = type("TranscriptionStreamSession", (), {})
        tts = types.ModuleType("agent.tts_provider")
        tts.TTSProvider = type("TTSProvider", (), {})
        sys.modules.update(
            {"agent": agent, "agent.transcription_provider": transcription, "agent.tts_provider": tts}
        )
