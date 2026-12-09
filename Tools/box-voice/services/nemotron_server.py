#!/usr/bin/env python3
"""Resident streaming STT (sherpa-onnx, Nemotron 3.5 ASR streaming 0.6B INT8 transducer) for Hermes.

Same wire protocol as zip_server.py, so the box-voice plugin selects it by config alone.
Loopback TCP, one connection = one utterance:
  client -> server   frames: 1-byte type, 4-byte big-endian length, payload
                       'L' payload = utf-8 language code ('tr', 'en'); optional, only before the first 'A'
                       'A' payload = 16 kHz mono s16le PCM (any chunk size)
                       'E' payload empty = end of speech, flush and send the final
  server -> client   JSON lines
                       {"type":"ready"}
                       {"type":"partial","text":"..."}   (only when the hypothesis text changed)
                       {"type":"endpoint"}               (recognizer heard end of an utterance)
                       {"type":"final","text":"..."}     (answer to 'E'; connection then closes)
                       {"type":"error","error":"..."}

One OnlineRecognizer is built once and shared; decoding is serialised with a lock (the recognizer
is not safe for concurrent decode_stream), each connection owns its OnlineStream.
Audio and transcript text are never logged beyond lengths.
sherpa-onnx and numpy are imported lazily so the pure helpers import in plain Python.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import socketserver
import struct
import threading
import time
import wave
from pathlib import Path
from typing import Optional

SAMPLE_RATE = 16_000
FEATURE_DIM = 128
MAX_FRAME = 1 << 20  # 1 MiB; a frame is normally ~5 KB (160 ms)
DEFAULT_LANGUAGE = "auto"  # the model identifies tr/en itself (measured WER on Turkish equals language=tr); a client L frame overrides
TAIL_SILENCE_S = 0.5
RETRY_LANGUAGES = ("tr", "en")  # an utterance that decodes to nothing is tried once more in each, the speaker's languages
RETRY_MIN_BYTES = SAMPLE_RATE * 2 // 2  # half a second of audio: shorter is noise, not worth a second decode
RETRY_MIN_RMS = 400  # room noise sits around 100; speech on a phone is in the thousands. A quiet clip is not retried (it would invent words)
MAX_BUFFER_BYTES = SAMPLE_RATE * 2 * 60  # one utterance is buffered for the retry, never more than a minute
DUMP_KEEP = 24
_LANG_RE = re.compile(r"^[a-z]{2,3}$")
log = logging.getLogger("nemotron-stt")


# --------------------------------------------------------------------------- pure helpers


def read_exact(rfile, n: int) -> Optional[bytes]:
    """Read exactly n bytes, or None if the peer closed first."""
    buf = b""
    while len(buf) < n:
        chunk = rfile.read(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


def parse_header(head: bytes) -> tuple[bytes, int]:
    """5-byte frame header -> (kind, payload length)."""
    return head[:1], struct.unpack(">I", head[1:])[0]


def read_frame(rfile) -> Optional[tuple[bytes, bytes]]:
    """One frame as (kind, payload); None when the client went away; ValueError when oversized."""
    head = read_exact(rfile, 5)
    if head is None:
        return None
    kind, length = parse_header(head)
    if length > MAX_FRAME:
        raise ValueError("frame too large")
    payload = read_exact(rfile, length) if length else b""
    if payload is None:
        return None
    return kind, payload


def parse_language(payload: bytes) -> Optional[str]:
    """Language from an 'L' frame: 'tr', 'en', 'tr-TR' -> primary subtag. Anything else -> None (ignored)."""
    code = payload.decode("utf-8", errors="ignore").strip().lower().replace("_", "-").split("-")[0]
    return code if _LANG_RE.match(code) else None


def trim_pcm(payload: bytes) -> bytes:
    """Drop a dangling odd byte so s16le decoding never fails."""
    return payload[: len(payload) - len(payload) % 2]


class PartialTracker:
    """Emit a partial only when the (stripped) hypothesis text is non-empty and changed."""

    def __init__(self) -> None:
        self._last = ""

    def update(self, text: str) -> Optional[str]:
        text = (text or "").strip()
        if text and text != self._last:
            self._last = text
            return text
        return None


def text_of(result) -> str:
    return (result if isinstance(result, str) else result.text).strip()


# --------------------------------------------------------------------------- recognizer


def build_recognizer(model_dir: Path, threads: int):
    """Same construction as nemotron-asr-test/asr.py build(), plus the Zipformer endpoint rules."""
    import sherpa_onnx

    return sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=str(model_dir / "tokens.txt"),
        encoder=str(model_dir / "encoder.int8.onnx"),
        decoder=str(model_dir / "decoder.int8.onnx"),
        joiner=str(model_dir / "joiner.int8.onnx"),
        num_threads=threads,
        sample_rate=SAMPLE_RATE,
        feature_dim=FEATURE_DIM,
        enable_endpoint_detection=True,
        # same turn rule as zip_server: ~0.8 s of silence once text exists, or 2 s before any
        rule1_min_trailing_silence=2.0,
        rule2_min_trailing_silence=0.8,
        rule3_min_utterance_length=20.0,
    )


def new_stream(rec, language: str):
    stream = rec.create_stream()
    try:
        stream.set_option("language", language)
    except Exception:  # noqa: BLE001 - a build without the option still decodes
        log.warning("set_option(language) failed; using the model default")
    return stream


def warm_up(rec) -> None:
    """One decode pass so the first real utterance does not pay graph start-up."""
    import numpy as np

    stream = new_stream(rec, DEFAULT_LANGUAGE)
    stream.accept_waveform(SAMPLE_RATE, np.zeros(SAMPLE_RATE, dtype=np.float32))
    stream.input_finished()
    while rec.is_ready(stream):
        rec.decode_stream(stream)


# --------------------------------------------------------------------------- server


class Handler(socketserver.StreamRequestHandler):
    recognizer = None
    default_language = DEFAULT_LANGUAGE
    honor_client_language = False
    retry_empty = True
    dump_dir: Optional[str] = None
    decode_lock = threading.Lock()  # one recognizer shared by all connections

    def send(self, obj: dict) -> bool:
        try:
            self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())
            self.wfile.flush()
            return True
        except OSError:
            return False

    def redecode(self, audio: bytes, language: str) -> str:
        """The whole utterance again, in one language (used only when the first pass heard nothing)."""
        import numpy as np

        rec = self.recognizer
        samples = np.frombuffer(audio, dtype="<i2").astype(np.float32) / 32768.0
        with self.decode_lock:
            stream = new_stream(rec, language)
            stream.accept_waveform(SAMPLE_RATE, samples)
            stream.accept_waveform(SAMPLE_RATE, np.zeros(int(SAMPLE_RATE * TAIL_SILENCE_S), dtype=np.float32))
            stream.input_finished()
            while rec.is_ready(stream):
                rec.decode_stream(stream)
            return text_of(rec.get_result(stream))

    def dump_utterance(self, audio: bytes, text: str, language: str) -> None:
        """Keep the last few utterances (audio and what was heard) to replay what actually arrived (off unless --dump-dir)."""
        if not self.dump_dir or len(audio) < RETRY_MIN_BYTES:
            return
        os.makedirs(self.dump_dir, exist_ok=True)
        stem = os.path.join(self.dump_dir, time.strftime("%H%M%S"))
        with wave.open(stem + ".wav", "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(audio)
        with open(stem + ".txt", "w", encoding="utf-8") as f:
            f.write(f"{language}\t{text}\n")
        for old in sorted(f for f in os.listdir(self.dump_dir) if f.endswith(".wav"))[:-DUMP_KEEP]:
            for ext in (".wav", ".txt"):
                try:
                    os.remove(os.path.join(self.dump_dir, old[:-4] + ext))
                except OSError:
                    pass

    def handle(self) -> None:
        import numpy as np

        rec = self.recognizer
        language = self.default_language
        stream = None
        audio = bytearray()
        partials = PartialTracker()
        t0 = time.monotonic()
        self.send({"type": "ready"})
        try:
            while True:
                try:
                    frame = read_frame(self.rfile)
                except ValueError as exc:
                    self.send({"type": "error", "error": str(exc)})
                    return
                if frame is None:  # client went away: nothing to flush
                    return
                kind, payload = frame
                if kind == b"L":
                    # The gateway sends its default STT language ("en") on every call, whatever the speaker uses: honouring
                    # it decoded Turkish speech with the English prompt (28 real sessions, 15 empty, the rest junk). The
                    # model identifies the language itself, so the hint is ignored unless the service is started with
                    # --honor-client-language.
                    if stream is None and self.honor_client_language:  # only honoured before audio starts
                        language = parse_language(payload) or language
                    continue
                if stream is None:
                    with self.decode_lock:
                        stream = new_stream(rec, language)
                if kind == b"A":
                    pcm = np.frombuffer(trim_pcm(payload), dtype="<i2")
                    if len(audio) < MAX_BUFFER_BYTES:
                        audio += pcm.tobytes()
                    with self.decode_lock:
                        stream.accept_waveform(SAMPLE_RATE, pcm.astype(np.float32) / 32768.0)
                        while rec.is_ready(stream):
                            rec.decode_stream(stream)
                        text = text_of(rec.get_result(stream))
                        endpoint = rec.is_endpoint(stream)
                    new_text = partials.update(text)
                    if new_text is not None and not self.send({"type": "partial", "text": new_text}):
                        return
                    if endpoint:
                        self.send({"type": "endpoint"})
                elif kind == b"E":
                    with self.decode_lock:
                        # tail padding so the last word leaves the model's look-ahead window
                        stream.accept_waveform(SAMPLE_RATE, np.zeros(int(SAMPLE_RATE * TAIL_SILENCE_S), dtype=np.float32))
                        stream.input_finished()
                        while rec.is_ready(stream):
                            rec.decode_stream(stream)
                        text = text_of(rec.get_result(stream))
                    heard = np.frombuffer(bytes(audio), dtype="<i2").astype(np.float32)
                    peak = int(np.abs(heard).max()) if heard.size else 0
                    rms = int(np.sqrt((heard ** 2).mean())) if heard.size else 0
                    note = ""
                    if not text and self.retry_empty and len(audio) >= RETRY_MIN_BYTES and rms >= RETRY_MIN_RMS:
                        for retry in RETRY_LANGUAGES:
                            if retry == language:
                                continue
                            text = self.redecode(bytes(audio), retry)
                            note += f" retry={retry}:{len(text)}"
                            if text:
                                break
                    if not text and rms >= RETRY_MIN_RMS:  # only what was loud enough to be speech but heard as nothing
                        self.dump_utterance(bytes(audio), text, language)
                    log.info("final %.2fs wall, lang=%s, %d chars, audio %.1fs peak=%d rms=%d%s", time.monotonic() - t0, language,
                             len(text), len(audio) / 2 / SAMPLE_RATE, peak, rms, note)
                    self.send({"type": "final", "text": text})
                    return
        except Exception as exc:  # noqa: BLE001 - a bad session must not take the service down
            log.exception("session failed")
            self.send({"type": "error", "error": str(exc)})


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--model-dir", type=Path, default=Path("/home/ubuntu/nemotron-asr-test/model"))
    p.add_argument("--host", default="127.0.0.1")  # loopback only; remote access goes through Hermes
    p.add_argument("--port", type=int, default=8853)
    p.add_argument("--threads", type=int, default=4)
    p.add_argument("--no-retry", action="store_true", help="do not decode an empty utterance again in tr and en")
    p.add_argument("--dump-dir", default=None, metavar="DIR", help="keep the last utterances (audio and heard text) in DIR (diagnostics only)")
    p.add_argument("--honor-client-language", action="store_true", help="use the language of a client L frame instead of --language")
    p.add_argument("--language", default=DEFAULT_LANGUAGE, help="default language when the client sends no 'L' frame")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

    t = time.monotonic()
    Handler.recognizer = build_recognizer(args.model_dir, args.threads)
    Handler.honor_client_language = args.honor_client_language
    Handler.retry_empty = not args.no_retry
    Handler.dump_dir = args.dump_dir
    wanted = args.language.strip().lower()
    Handler.default_language = wanted if wanted == "auto" else (parse_language(args.language.encode()) or DEFAULT_LANGUAGE)
    warm_up(Handler.recognizer)
    log.info("model loaded + warm in %.1fs; listening on %s:%d", time.monotonic() - t, args.host, args.port)
    with Server((args.host, args.port), Handler) as srv:
        srv.serve_forever()


if __name__ == "__main__":
    main()
