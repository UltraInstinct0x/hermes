#!/usr/bin/env python3
"""Ask a resident TTS service (ema 8852 / supertonic 8854) for speech and time it. Standard library only.

Prints time to first audio, total time, audio seconds and chunk count; --out writes a wav to listen to.
"""
from __future__ import annotations

import argparse
import json
import socket
import struct
import sys
import time
import wave


def read_exact(sock: socket.socket, n: int) -> bytes | None:
    buf = b""
    while len(buf) < n:
        part = sock.recv(n - len(buf))
        if not part:
            return None
        buf += part
    return buf


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("text")
    parser.add_argument("--port", type=int, default=8854)
    parser.add_argument("--lang", default=None)
    parser.add_argument("--voice", default=None)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    request = {"text": args.text, "speed": 1.0}
    if args.lang:
        request["lang"] = args.lang
    if args.voice:
        request["voice"] = args.voice
    started = time.perf_counter()
    sock = socket.create_connection(("127.0.0.1", args.port), timeout=120)
    sock.sendall((json.dumps(request) + "\n").encode())
    rate, pcm, first, chunks = 48000, bytearray(), None, 0
    while True:
        head = read_exact(sock, 5)
        if head is None:
            sys.exit("connection closed early")
        kind, length = head[:1], struct.unpack(">I", head[1:])[0]
        payload = read_exact(sock, length) if length else b""
        if kind == b"H":
            rate = json.loads(payload)["sample_rate"]
        elif kind == b"P":
            first = first if first is not None else time.perf_counter() - started
            chunks += 1
            pcm += payload
        elif kind == b"X":
            sys.exit("service error: " + payload.decode(errors="replace"))
        elif kind == b"D":
            break
    total = time.perf_counter() - started
    audio = len(pcm) / 2 / rate
    print(f"time_to_first_audio_s={first if first is None else round(first, 3)}")
    print(f"total_s={round(total, 3)} audio_s={round(audio, 2)} chunks={chunks} sample_rate={rate}")
    if args.out:
        with wave.open(args.out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(bytes(pcm))


if __name__ == "__main__":
    main()
