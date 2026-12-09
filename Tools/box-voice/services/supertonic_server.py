#!/usr/bin/env python3
"""Resident Supertonic 3 multilingual TTS for Hermes (31 languages incl. tr and en), streamed sentence by sentence.

Supertonic has no native streaming API, so this service splits the text with the package's own `chunk_text` and
synthesizes one chunk at a time, sending each as soon as it is ready. One chunk per sentence, so the first
audio does not wait for the whole reply.

Wire protocol (loopback TCP, one connection = one request), identical to ema_server.py so the plugin side is thin:
  client -> server   one JSON line: {"text": "...", "speed": 1.0, "voice": "F1", "lang": "tr"}   (voice, lang optional;
                     no lang = the model decides)
  server -> client   frames: 1-byte type, 4-byte big-endian length, payload
                       'H' JSON {"sample_rate": 44100, "channels": 1}   (once, first)
                       'P' int16 little-endian mono PCM                 (zero or more)
                       'D' empty = finished
                       'X' UTF-8 error text (then the connection closes)
  Barge-in: the client just closes the socket; generation stops before the next chunk.
Inline style tags (<laugh>, <breath>, <sigh>, ...) are passed to the model untouched.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import select
import socketserver
import struct
import threading
import time

import numpy as np
from supertonic import TTS
from supertonic.utils import chunk_text

DEFAULT_VOICE = "F1"
DEFAULT_THREADS = 4
DEFAULT_STEPS = 5  # measured on the box: 5 steps = RTF 0.46, 12 steps = 0.89 (see README)
MAX_CHUNK_CHARS = 300
MIN_CHUNK_CHARS = 18  # "Evet." alone sounds clipped; it rides with its neighbour
SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")
UNIT_END = re.compile(r"(?<=[.!?…,;:])\s+")
MIN_UNIT_CHARS = 14
FIRST_CHUNK_CHARS = 40  # the first chunk is ready in about a second at 5 steps
MIN_NEXT_CHUNK_CHARS = 60
GROWTH = 2.0  # synthesis takes about half the playing time, so a chunk up to 2x the previous one arrives in time
log = logging.getLogger("supertonic-tts")


def frame(kind: bytes, payload: bytes = b"") -> bytes:
    return kind + struct.pack(">I", len(payload)) + payload


def pcm16(wave: np.ndarray) -> bytes:
    return (np.clip(np.asarray(wave).reshape(-1), -1.0, 1.0) * 32767).astype("<i2").tobytes()


def sentence_chunks(text: str) -> list[str]:
    """One chunk per sentence (the first audio waits for one sentence only); tiny sentences join the previous one and
    a sentence over the package limit is split by the package's own chunk_text."""
    chunks: list[str] = []
    for sentence in SENTENCE_END.split(text.strip()):
        sentence = sentence.strip()
        if not sentence:
            continue
        if chunks and len(sentence) < MIN_CHUNK_CHARS:
            chunks[-1] += " " + sentence
        elif len(sentence) > MAX_CHUNK_CHARS:
            chunks.extend(c for c in chunk_text(sentence, MAX_CHUNK_CHARS) if c.strip())
        else:
            chunks.append(sentence)
    return chunks


def clause_units(text: str) -> list[str]:
    """Pieces cut after . ! ? , ; : ; a piece under MIN_UNIT_CHARS rides with its neighbour so nothing sounds clipped."""
    units: list[str] = []
    for part in UNIT_END.split(text.strip()):
        part = part.strip()
        if not part:
            continue
        if units and len(units[-1]) < MIN_UNIT_CHARS:
            units[-1] += " " + part
        else:
            units.append(part)
    if len(units) > 1 and len(units[-1]) < MIN_UNIT_CHARS:
        units[-2] += " " + units.pop()
    return units


def growing_chunks(text: str) -> list[str]:
    """Short first chunk, then chunks that grow: the first audio waits for one clause, and each next chunk is at most
    GROWTH times the previous one, so it is synthesized before the previous one has finished playing (no gap).
    Cuts happen only at punctuation; a clause with none stays whole."""
    chunks: list[str] = []
    current, cap = "", FIRST_CHUNK_CHARS
    for unit in clause_units(text):
        candidate = (current + " " + unit).strip()
        if current and len(candidate) > cap:
            chunks.append(current)
            cap = min(MAX_CHUNK_CHARS, max(MIN_NEXT_CHUNK_CHARS, int(len(current) * GROWTH)))
            current = unit
        else:
            current = candidate
    if current:
        chunks.append(current)
    out: list[str] = []
    for chunk in chunks:
        out.extend([c for c in chunk_text(chunk, MAX_CHUNK_CHARS) if c.strip()] if len(chunk) > MAX_CHUNK_CHARS else [chunk])
    return out


def split_for_streaming(text: str, mode: str = "growing") -> list[str]:
    return sentence_chunks(text) if mode == "sentence" else growing_chunks(text)


def client_gone(sock) -> bool:
    """True once the peer closed (barge-in). The client sends nothing after its request line, so readable = closed."""
    readable, _, _ = select.select([sock], [], [], 0)
    if not readable:
        return False
    try:
        return sock.recv(1, 0x2) == b""  # MSG_PEEK
    except OSError:
        return True


class Engine:
    def __init__(self, steps: int) -> None:
        self.tts = TTS(auto_download=True)
        self.steps = steps
        self.styles = {name: self.tts.get_voice_style(voice_name=name) for name in self.tts.voice_style_names}
        self.lock = threading.Lock()  # one synthesis at a time keeps latency predictable on a shared CPU

    def synth(self, text: str, voice: str, speed: float, lang: str | None) -> bytes:
        style = self.styles.get(voice) or self.styles[DEFAULT_VOICE]
        wave, _ = self.tts.synthesize(text, voice_style=style, total_steps=self.steps, speed=speed, lang=lang or None)
        return pcm16(wave)

    def warm(self) -> None:
        for lang in ("tr", "en"):
            self.synth("Merhaba, hazırım." if lang == "tr" else "Hello, I am ready.", DEFAULT_VOICE, 1.0, lang)


def make_handler(engine: Engine, split_mode: str = "growing"):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            started = time.perf_counter()
            try:
                request = json.loads(self.rfile.readline().decode("utf-8"))
                text = str(request.get("text") or "").strip()
                voice = str(request.get("voice") or DEFAULT_VOICE)
                speed = float(request.get("speed") or 1.0)
                lang = request.get("lang") or None
                self.wfile.write(frame(b"H", json.dumps({"sample_rate": engine.tts.sample_rate, "channels": 1}).encode()))
                first = True
                for chunk in split_for_streaming(text, split_mode):
                    if client_gone(self.connection):
                        log.info("client left (barge-in) after %.2fs", time.perf_counter() - started)
                        return
                    with engine.lock:
                        audio = engine.synth(chunk, voice, speed, lang)
                    if first:
                        log.info("first audio %.2fs, %d chars, lang=%s", time.perf_counter() - started, len(chunk), lang)
                        first = False
                    self.wfile.write(frame(b"P", audio))
                self.wfile.write(frame(b"D"))
            except (BrokenPipeError, ConnectionResetError):
                log.info("client closed the connection")
            except Exception as err:  # noqa: BLE001 - one bad request must not take the service down
                log.exception("synthesis failed")
                try:
                    self.wfile.write(frame(b"X", str(err).encode()))
                except OSError:
                    pass

    return Handler


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8854)
    parser.add_argument("--steps", type=int, default=DEFAULT_STEPS)
    parser.add_argument("--threads", type=int, default=DEFAULT_THREADS, help="onnxruntime intra-op threads (default ORT uses every core and collapses under CI load)")
    parser.add_argument("--split", choices=("growing", "sentence"), default="growing", help="growing: short first clause, then growing chunks; sentence: one chunk per sentence")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    started = time.perf_counter()
    os.environ.setdefault("SUPERTONIC_INTRA_OP_THREADS", str(args.threads))
    engine = Engine(args.steps)
    engine.warm()
    log.info("supertonic-tts model loaded + warm in %.1fs; listening on %s:%d", time.perf_counter() - started, args.host, args.port)
    Server((args.host, args.port), make_handler(engine, args.split)).serve_forever()


if __name__ == "__main__":
    main()
