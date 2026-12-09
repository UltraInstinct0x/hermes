"""box-voice: Turkish streaming STT + TTS served by two resident loopback services on this box.

* STT  ``zipformer``  -> sherpa-onnx Zipformer, service ``zipformer-stt`` (127.0.0.1:8851)
* STT  ``nemotron``   -> sherpa-onnx Nemotron 3.5 (TR/EN), service ``nemotron-stt`` (127.0.0.1:8853)
* TTS  ``ema``        -> EMA Lightning,          service ``ema-tts``      (127.0.0.1:8852)
* TTS  ``supertonic`` -> Supertonic 3 (31 langs), service ``supertonic-tts`` (127.0.0.1:8854), sentence-streamed

Hermes' own Python has neither sherpa-onnx nor torch, and both models must stay loaded, so this
plugin is only a thin client: standard library only, nothing heavy imported here. Enable it per
profile (``plugins.enabled``) and select it with ``stt.provider: zipformer`` / ``tts.provider: ema``.
The wire protocols are documented at the top of ``zip_server.py`` and ``ema_server.py``.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import struct
import subprocess
import threading
import wave
from typing import Any, Iterator, Optional

from agent.transcription_provider import TranscriptionProvider, TranscriptionStreamSession
from agent.tts_provider import TTSProvider

try:  # the alias table lives next to this file; without it the provider simply does not alias
    from . import aliases as _aliases
except ImportError:  # pragma: no cover - loaded outside the Hermes plugin loader
    _aliases = None

logger = logging.getLogger(__name__)

STT_HOST = os.environ.get("BOX_VOICE_STT_HOST", "127.0.0.1")
STT_PORT = int(os.environ.get("BOX_VOICE_STT_PORT", "8851"))
NEMOTRON_HOST = os.environ.get("BOX_VOICE_NEMOTRON_HOST", "127.0.0.1")
NEMOTRON_PORT = int(os.environ.get("BOX_VOICE_NEMOTRON_PORT", "8853"))
TTS_HOST = os.environ.get("BOX_VOICE_TTS_HOST", "127.0.0.1")
TTS_PORT = int(os.environ.get("BOX_VOICE_TTS_PORT", "8852"))
TTS_RATE = 48_000
SUPERTONIC_HOST = os.environ.get("BOX_VOICE_SUPERTONIC_HOST", "127.0.0.1")
SUPERTONIC_PORT = int(os.environ.get("BOX_VOICE_SUPERTONIC_PORT", "8854"))
SUPERTONIC_RATE = 44_100
SUPERTONIC_VOICES = ("F1", "F2", "F3", "F4", "F5", "M1", "M2", "M3", "M4", "M5")
_CONNECT_TIMEOUT_S = 2.0
_FINAL_TIMEOUT_S = 20.0

# Correction table applied to FINAL transcripts (see aliases.py). Kill switch: BOX_VOICE_ALIASES_ENABLED=0.
_ALIASES_ON = os.environ.get("BOX_VOICE_ALIASES_ENABLED", "1").lower() not in ("0", "false", "no", "off")
_ALIAS_SOURCE = _aliases.TableSource() if _aliases is not None else None
# BOX_VOICE_ALIAS_SIGNAL=provider (default) appends "+alias(<version>)[:rules]" to the provider name so a
# client learns about the correction even though the gateway forwards only `transcript` and `provider`.
_ALIAS_SIGNAL = os.environ.get("BOX_VOICE_ALIAS_SIGNAL", "provider").lower()


def _with_aliases(result: dict[str, Any], label: str = "zipformer") -> dict[str, Any]:
    """Correct a FINAL result with the server-owned table. Never raises: a broken table must not cost the transcript."""
    if not _ALIASES_ON or _aliases is None or _ALIAS_SOURCE is None:
        return result
    try:
        out = _aliases.finalize_with_aliases(result, _ALIAS_SOURCE, label)
    except Exception:  # noqa: BLE001
        logger.exception("alias table failed; returning the raw transcript")
        return result
    if _ALIAS_SIGNAL != "provider":
        out["provider"] = label
    return out


def _port_open(host: str, port: int) -> bool:
    """Cheap liveness probe (loopback connect); the provider picker calls this on every paint."""
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def _frame(kind: bytes, payload: bytes = b"") -> bytes:
    return kind + struct.pack(">I", len(payload)) + payload


def _read_exact(sock: socket.socket, n: int) -> Optional[bytes]:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


# --------------------------------------------------------------------------- STT


class _SttSession(TranscriptionStreamSession):
    """One utterance: PCM goes out as frames, partial/final text comes back on a reader thread.

    Shared by every resident STT service that speaks the zip_server wire protocol; only the endpoint,
    the provider label and the optional 'L' (language) control frame differ.
    """

    def __init__(self, host: str, port: int, label: str, language: Optional[str] = None) -> None:
        self._label = label
        self._sock = socket.create_connection((host, port), timeout=_CONNECT_TIMEOUT_S)
        self._sock.settimeout(None)
        self._partial = ""
        self._final: Optional[str] = None
        self._error: Optional[str] = None
        self._done = threading.Event()
        self._send_lock = threading.Lock()
        if language:  # old services never see this frame: only providers that opt in pass a language
            self._sock.sendall(_frame(b"L", language.encode("utf-8")))
        threading.Thread(target=self._read_loop, name=f"{label}-stt-reader", daemon=True).start()

    def _read_loop(self) -> None:
        try:
            for raw in self._sock.makefile("rb"):
                msg = json.loads(raw)
                kind = msg.get("type")
                if kind == "partial":
                    self._partial = msg.get("text", "")
                elif kind == "final":
                    self._final = msg.get("text", "")
                    break
                elif kind == "error":
                    self._error = msg.get("error", "stt service error")
                    break
        except Exception as exc:  # reader must never raise into Hermes
            self._error = f"stt connection lost: {exc}"
        finally:
            self._done.set()

    def push_audio(self, chunk: bytes) -> None:
        if not chunk or self._done.is_set():
            return
        try:
            with self._send_lock:
                self._sock.sendall(_frame(b"A", chunk))
        except OSError as exc:
            self._error = self._error or f"stt send failed: {exc}"
            self._done.set()

    def partial_transcript(self) -> str:
        return self._partial

    def finalize(self) -> dict[str, Any]:
        try:
            if not self._done.is_set():
                with self._send_lock:
                    self._sock.sendall(_frame(b"E"))
            self._done.wait(_FINAL_TIMEOUT_S)
        except OSError as exc:
            self._error = self._error or str(exc)
        finally:
            try:
                self._sock.close()
            except OSError:
                pass
        if self._final is not None:
            return _with_aliases({"success": True, "transcript": self._final, "provider": self._label}, self._label)
        # a session that died mid-way still returns what the recognizer had heard
        return {"success": False, "transcript": self._partial, "provider": self._label,
                "error": self._error or f"{self._label}: no final result"}


class _ZipformerSession(_SttSession):
    def __init__(self) -> None:
        super().__init__(STT_HOST, STT_PORT, "zipformer")


class _NemotronSession(_SttSession):
    def __init__(self, language: Optional[str] = None) -> None:
        super().__init__(NEMOTRON_HOST, NEMOTRON_PORT, "nemotron", language)


def _transcribe_file(file_path: str, label: str, open_session) -> dict[str, Any]:
    """File path: decode to 16 kHz mono s16le with ffmpeg and stream it through the resident service."""
    fail = lambda msg: {"success": False, "transcript": "", "provider": label, "error": msg}  # noqa: E731
    try:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            return fail("ffmpeg not found")
        proc = subprocess.run(
            [ffmpeg, "-v", "error", "-i", file_path, "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
            capture_output=True, timeout=120)
        if proc.returncode != 0 or not proc.stdout:
            return fail(f"ffmpeg decode failed: {proc.stderr.decode(errors='replace')[:200]}")
        session = open_session()
        step = 16_000 * 2  # 1 s per frame
        for i in range(0, len(proc.stdout), step):
            session.push_audio(proc.stdout[i:i + step])
        return session.finalize()
    except Exception as exc:
        return fail(str(exc))


class ZipformerProvider(TranscriptionProvider):
    @property
    def name(self) -> str:
        return "zipformer"

    @property
    def display_name(self) -> str:
        return "Zipformer (Turkish, on-box)"

    def is_available(self) -> bool:
        return _port_open(STT_HOST, STT_PORT)

    def default_model(self) -> Optional[str]:
        return "duxx/turkish-stt-zipformer"

    @property
    def streaming_capable(self) -> bool:
        return self.is_available()

    def open_stream_session(self, *, language: Optional[str] = None, prompt: Optional[str] = None):
        return _ZipformerSession()

    def transcribe(self, file_path: str, *, model: Optional[str] = None,
                   language: Optional[str] = None, **extra: Any) -> dict[str, Any]:
        return _transcribe_file(file_path, "zipformer", _ZipformerSession)


class NemotronProvider(TranscriptionProvider):
    """Nemotron 3.5 ASR streaming (TR/EN), resident service ``nemotron-stt`` on 127.0.0.1:8853."""

    @property
    def name(self) -> str:
        return "nemotron"

    @property
    def display_name(self) -> str:
        return "Nemotron 3.5 (Turkish/English, on-box)"

    def is_available(self) -> bool:
        return _port_open(NEMOTRON_HOST, NEMOTRON_PORT)

    def default_model(self) -> Optional[str]:
        return "nvidia/nemotron-3.5-asr-streaming-0.6b"

    @property
    def streaming_capable(self) -> bool:
        return True

    def open_stream_session(self, *, language: Optional[str] = None, prompt: Optional[str] = None):
        return _NemotronSession(language)

    def transcribe(self, file_path: str, *, model: Optional[str] = None,
                   language: Optional[str] = None, **extra: Any) -> dict[str, Any]:
        return _transcribe_file(file_path, "nemotron", lambda: _NemotronSession(language))


# --------------------------------------------------------------------------- TTS


def _tts_pcm_chunks(host: str, port: int, label: str, request: dict[str, Any]) -> Iterator[bytes]:
    """Yield int16 mono PCM from a resident TTS service. Closing this generator closes the socket = barge-in."""
    sock = socket.create_connection((host, port), timeout=_CONNECT_TIMEOUT_S)
    try:
        sock.settimeout(60)
        sock.sendall((json.dumps(request) + "\n").encode())
        while True:
            head = _read_exact(sock, 5)
            if head is None:
                raise RuntimeError(f"{label} service closed the connection")
            kind, length = head[:1], struct.unpack(">I", head[1:])[0]
            payload = _read_exact(sock, length) if length else b""
            if payload is None:
                raise RuntimeError(f"{label} service closed the connection")
            if kind == b"P":
                yield payload
            elif kind == b"D":
                return
            elif kind == b"X":
                raise RuntimeError(f"{label}: {payload.decode(errors='replace')}")
    finally:
        sock.close()


def _write_wav(out: str, rate: int, chunks: Iterator[bytes]) -> str:
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        for pcm in chunks:
            w.writeframes(pcm)
    return out


class EmaProvider(TTSProvider):
    streams_pcm = True
    stream_sample_rate = TTS_RATE

    @property
    def name(self) -> str:
        return "ema"

    @property
    def display_name(self) -> str:
        return "EMA Lightning (Turkish, on-box)"

    def is_available(self) -> bool:
        return _port_open(TTS_HOST, TTS_PORT)

    def list_voices(self) -> list[dict[str, Any]]:
        return [{"id": "ema", "display": "EMA (single fixed voice)", "language": "tr"}]

    @property
    def voice_compatible(self) -> bool:
        return True

    def _pcm_chunks(self, text: str, speed: Optional[float]) -> Iterator[bytes]:
        yield from _tts_pcm_chunks(TTS_HOST, TTS_PORT, "ema", {"text": text, "speed": speed or 1.0})

    def stream(self, text: str, *, voice: Optional[str] = None, model: Optional[str] = None,
               format: str = "opus", **extra: Any) -> Iterator[bytes]:
        # The dispatcher asks for raw PCM when streams_pcm is set; other formats are not produced here.
        yield from self._pcm_chunks(text, extra.get("speed"))

    def synthesize(self, text: str, output_path: str, *, voice: Optional[str] = None,
                   model: Optional[str] = None, speed: Optional[float] = None,
                   format: str = "wav", **extra: Any) -> str:
        """File output: WAV (the service speaks PCM). Other formats are produced by Hermes' ffmpeg step."""
        return _write_wav(os.path.splitext(output_path)[0] + ".wav", TTS_RATE, self._pcm_chunks(text, speed))


class SupertonicProvider(TTSProvider):
    """Supertonic 3 (31 languages), streamed sentence by sentence by the resident supertonic-tts service."""
    streams_pcm = True
    stream_sample_rate = SUPERTONIC_RATE

    @property
    def name(self) -> str:
        return "supertonic"

    @property
    def display_name(self) -> str:
        return "Supertonic 3 (multilingual, on-box)"

    def is_available(self) -> bool:
        return _port_open(SUPERTONIC_HOST, SUPERTONIC_PORT)

    def list_voices(self) -> list[dict[str, Any]]:
        return [{"id": v, "display": f"Supertonic {v}", "language": "multi"} for v in SUPERTONIC_VOICES]

    @property
    def voice_compatible(self) -> bool:
        return True

    def _pcm_chunks(self, text: str, voice: Optional[str], speed: Optional[float],
                    language: Optional[str]) -> Iterator[bytes]:
        request: dict[str, Any] = {"text": text, "speed": speed or 1.0}
        if voice in SUPERTONIC_VOICES:
            request["voice"] = voice
        if language:
            request["lang"] = language
        yield from _tts_pcm_chunks(SUPERTONIC_HOST, SUPERTONIC_PORT, "supertonic", request)

    def stream(self, text: str, *, voice: Optional[str] = None, model: Optional[str] = None,
               format: str = "opus", **extra: Any) -> Iterator[bytes]:
        yield from self._pcm_chunks(text, voice, extra.get("speed"), extra.get("language") or extra.get("lang"))

    def synthesize(self, text: str, output_path: str, *, voice: Optional[str] = None,
                   model: Optional[str] = None, speed: Optional[float] = None,
                   format: str = "wav", **extra: Any) -> str:
        chunks = self._pcm_chunks(text, voice, speed, extra.get("language") or extra.get("lang"))
        return _write_wav(os.path.splitext(output_path)[0] + ".wav", SUPERTONIC_RATE, chunks)


def register(ctx) -> None:
    """Plugin entry point."""
    ctx.register_transcription_provider(ZipformerProvider())
    ctx.register_transcription_provider(NemotronProvider())
    ctx.register_tts_provider(EmaProvider())
    ctx.register_tts_provider(SupertonicProvider())
