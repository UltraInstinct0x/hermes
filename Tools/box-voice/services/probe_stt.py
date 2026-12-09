#!/usr/bin/env python3
"""Stream a 16 kHz mono wav to a resident STT service (zipformer 8851 / nemotron 8853) and time it.

Prints time to first partial, time to final after 'E', partial count and final text length.
The text itself is printed only with --show.  Standard library only.
"""
from __future__ import annotations

import argparse
import json
import select
import socket
import struct
import sys
import time
import wave

FRAME_MS = 160


def frame(kind: bytes, payload: bytes = b"") -> bytes:
    return kind + struct.pack(">I", len(payload)) + payload


def read_pcm(path: str) -> bytes:
    with wave.open(path, "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            sys.exit("need a 16 kHz mono 16-bit wav")
        return w.readframes(w.getnframes())


class Listener:
    """Collects the server's JSON lines without blocking the sender."""

    def __init__(self, sock: socket.socket, t0: float) -> None:
        self.sock, self.t0, self.buf = sock, t0, b""
        self.first_partial: float | None = None
        self.partials = 0
        self.final: str | None = None

    def poll(self, timeout: float = 0.0) -> None:
        if select.select([self.sock], [], [], timeout)[0]:
            data = self.sock.recv(65536)
            if not data:
                if self.final is None:
                    sys.exit("connection closed before final")
                return
            self.buf += data
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            msg = json.loads(line)
            if msg["type"] == "partial":
                self.partials += 1
                if self.first_partial is None:
                    self.first_partial = time.monotonic() - self.t0
            elif msg["type"] == "final":
                self.final = msg.get("text", "")
            elif msg["type"] == "error":
                sys.exit("service error: " + str(msg.get("error")))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("wav")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8853)
    p.add_argument("--language", default=None, help="send an 'L' control frame (nemotron only), e.g. tr or en")
    p.add_argument("--fast", action="store_true", help="do not pace at real time")
    p.add_argument("--show", action="store_true", help="print the final text")
    args = p.parse_args()

    pcm = read_pcm(args.wav)
    step = 16000 * 2 * FRAME_MS // 1000
    sock = socket.create_connection((args.host, args.port), timeout=5)
    sock.settimeout(60)
    if args.language:
        sock.sendall(frame(b"L", args.language.encode()))

    t0 = time.monotonic()
    listener = Listener(sock, t0)
    for i, off in enumerate(range(0, len(pcm), step)):
        sock.sendall(frame(b"A", pcm[off:off + step]))
        listener.poll()
        if not args.fast:
            wait = (i + 1) * FRAME_MS / 1000 - (time.monotonic() - t0)
            if wait > 0:
                listener.poll(wait)
    sock.sendall(frame(b"E"))
    t_end = time.monotonic()
    while listener.final is None and time.monotonic() - t_end < 60:
        listener.poll(0.05)
    if listener.final is None:
        sys.exit("no final within 60 s")
    fp = listener.first_partial
    print(f"audio_s={len(pcm) / 32000:.2f}")
    print("time_to_first_partial_s=" + (f"{fp:.3f}" if fp is not None else "none"))
    print(f"time_to_final_after_E_s={time.monotonic() - t_end:.3f}")
    print(f"partials={listener.partials}")
    print(f"final_chars={len(listener.final)}")
    if args.show:
        print(listener.final)


if __name__ == "__main__":
    main()
