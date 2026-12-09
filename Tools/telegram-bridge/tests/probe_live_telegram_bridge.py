#!/usr/bin/env python3
"""Read-only live probe for the Telegram bridge (spec S09 A18-A21). Run by the owner on the box.

    probe_live_telegram_bridge.py --home <profile-home> --follow     tail gateway.log (bridge lines)
    probe_live_telegram_bridge.py --home <profile-home> --presence   print presence doc + verdict
    probe_live_telegram_bridge.py --deploy-check                     print the deploy/rollback checklist

It reads ``<home>/logs/gateway.log`` and ``<home>/runtime/presence.json`` ONLY. It makes no
network call, issues no Bot API request, never sends a Telegram message, never writes a
file and never prints a token. Cloud sessions must not run it against a real home.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parents[1]
if str(BRIDGE_DIR) not in sys.path:
    sys.path.append(str(BRIDGE_DIR))

MARKERS = (
    "telegram-bridge registered",
    "telegram-bridge self-check",
    "telegram-bridge inbound delivered",
    "telegram-bridge: typing:",
    "telegram-bridge on_stream_end",
    "code=TB-",
)

DEPLOY_CHECKLIST = """\
Deploy (box, profile home = ~/.hermes/profiles/<profile>):
  1. On the build machine: COPYFILE_DISABLE=1 tar -czf telegram-bridge.tgz -C box telegram-bridge
     (COPYFILE_DISABLE=1 keeps macOS ._ files and __MACOSX out of the archive)
  2. Copy the archive to the box, then: tar -xzf telegram-bridge.tgz -C <home>/plugins/
  3. Enable it: add telegram-bridge to plugins.enabled in the profile config (config.snippet.yaml)
  4. Pin the owner id with HERMES_BOT_OWNER_TELEGRAM_ID (environment or the systemd drop-in)
  5. export XDG_RUNTIME_DIR=/run/user/$(id -u)
     systemctl --user restart hermes-gateway.service      (ONLY this unit)
  6. Confirm: hermes logs gateway -n 200 shows 'telegram-bridge self-check: ...'
Rollback:
  1. rm -rf <home>/plugins/telegram-bridge ; remove it from plugins.enabled
  2. export XDG_RUNTIME_DIR=/run/user/$(id -u)
     systemctl --user restart hermes-gateway.service
  3. Confirm no Telegram session lane is created for an owner DM
Check: no ._ or __MACOSX entries under <home>/plugins/telegram-bridge
This probe performs none of these steps.
"""


def log_path(home: Path) -> Path:
    return home / "logs" / "gateway.log"


def bridge_lines(lines):
    return [line.rstrip("\n") for line in lines if any(marker in line for marker in MARKERS)]


def read_tail(path: Path, count: int = 200):
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            return bridge_lines(handle.readlines()[-count:])
    except OSError as exc:
        return [f"probe: cannot read {path.name}: {type(exc).__name__}"]


def follow(path: Path, *, poll_s: float = 1.0, max_polls: int | None = None, out=print) -> None:
    """Print existing bridge lines, then new ones as they are appended (Ctrl+C to stop)."""
    for line in read_tail(path):
        out(line)
    try:
        handle = path.open("r", encoding="utf-8", errors="replace")
    except OSError as exc:
        out(f"probe: cannot follow {path.name}: {type(exc).__name__}")
        return
    with handle:
        handle.seek(0, 2)
        polls = 0
        while max_polls is None or polls < max_polls:
            chunk = handle.readlines()
            for line in bridge_lines(chunk):
                out(line)
            polls += 1
            if not chunk:
                time.sleep(poll_s)


def presence_report(home: Path, now: float | None = None) -> dict:
    import presence

    path = presence.presence_path(home)
    surfaces = presence.read_surfaces(path)
    moment = time.time() if now is None else now
    return {
        "path": path.name,
        "surfaces": {name: round(moment - ts, 1) for name, ts in surfaces.items()},
        "fresh": presence.fresh_surfaces(surfaces, moment),
        "verdict": "silent" if presence.is_silent(surfaces, moment) else "rings",
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", help="profile home (HERMES_HOME of the bot profile)")
    parser.add_argument("--follow", action="store_true")
    parser.add_argument("--presence", action="store_true")
    parser.add_argument("--deploy-check", action="store_true")
    args = parser.parse_args(argv)

    if args.deploy_check:
        print(DEPLOY_CHECKLIST)
        return 0
    if not args.home or not (args.follow or args.presence):
        parser.error("--home plus --follow or --presence is required (or --deploy-check)")
    home = Path(args.home)
    if args.presence:
        print(json.dumps(presence_report(home), indent=2))
        return 0
    try:
        follow(log_path(home))
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
