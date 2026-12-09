"""Arming: which process may dispatch, and proof that it is really running.

Enabled is not armed. Two files under `<profile>/companion/proactivity/`:

- gateway-owner.json  {pid, process_start, started_at, profile}  written ONLY by the
  `gateway:startup` file hook (hooks/hermes-bot-companion/handler.py) in the process serving
  the profile. Same path and the `pid` / `started_at` keys as the old plugin, so the vault
  notes and an old stamp still read.
- heartbeat.json      {pid, process_start, at}  written every tick by the observer thread of
  that same process, and only when the marker names this process.

A process may dispatch iff the marker names it (pid AND process start time, so a reused pid is
not mistaken for the owner). `describe()` answers "armed?" for any process, including the CLI:
the owner pid is alive, its start time still matches, and its observer thread beat recently.
That is the honest version of the old `gateway_ready`, which was always false from the CLI.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HEARTBEAT_STALE_SECONDS = 120


def state_dir(home: Path) -> Path:
    return Path(home) / "companion" / "proactivity"


def process_start(pid: int | None = None) -> str:
    """A token that changes when a pid is reused. Linux /proc starttime; '' elsewhere."""
    pid = os.getpid() if pid is None else pid
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        # field 22 (starttime); the comm field may contain spaces, so split after the last ')'
        return raw.rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return ""


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _write_private(path: Path, value: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("companion state must not be symlinked")
    fd, tmp = tempfile.mkstemp(prefix=".companion-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _read(path: Path) -> dict | None:
    try:
        if path.is_symlink() or path.stat().st_size > 4096:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def stamp_gateway_owner(home: Path, *, now: datetime | None = None) -> None:
    """Called ONLY by the gateway:startup hook, inside the gateway process."""
    now = now or datetime.now(timezone.utc)
    _write_private(state_dir(home) / "gateway-owner.json", {
        "pid": os.getpid(), "process_start": process_start(),
        "started_at": now.isoformat(), "profile": Path(home).name})


def is_owner(home: Path) -> bool:
    """True when the marker names THIS process. A legacy marker (no process_start, written by
    the old plugin's hook) is accepted on pid alone and reported as legacy by describe()."""
    marker = _read(state_dir(home) / "gateway-owner.json")
    if not marker or type(marker.get("pid")) is not int or marker["pid"] != os.getpid():
        return False
    recorded = marker.get("process_start")
    return recorded in (None, "") or recorded == process_start()


def beat(home: Path, *, now: float) -> bool:
    """Owner only: prove the observer thread is running. Returns whether a beat was written."""
    if not is_owner(home):
        return False
    _write_private(state_dir(home) / "heartbeat.json",
                   {"pid": os.getpid(), "process_start": process_start(), "at": now})
    return True


def describe(home: Path, *, now: float) -> dict:
    """Why this profile is or is not armed, from any process."""
    marker = _read(state_dir(home) / "gateway-owner.json")
    if not marker or type(marker.get("pid")) is not int:
        return {"armed": False, "reason": "no_marker",
                "hint": "restart the profile's gateway so the gateway:startup hook stamps it"}
    pid = marker["pid"]
    out = {"armed": False, "pid": pid, "legacy_marker": not marker.get("process_start"),
           "started_at": marker.get("started_at")}
    if not pid_alive(pid):
        return {**out, "reason": "owner_not_running"}
    recorded = marker.get("process_start")
    if recorded and process_start(pid) and recorded != process_start(pid):
        return {**out, "reason": "pid_reused"}
    beat_doc = _read(state_dir(home) / "heartbeat.json")
    if (not beat_doc or beat_doc.get("pid") != pid
            or (recorded and beat_doc.get("process_start") != recorded)):
        return {**out, "reason": "marker_without_heartbeat",
                "hint": "the hook stamped this process but the plugin's observer is not running in it"}
    age = now - float(beat_doc.get("at", 0))
    out["heartbeat_age_seconds"] = round(age, 1)
    if age > HEARTBEAT_STALE_SECONDS:
        return {**out, "reason": "heartbeat_stale"}
    return {**out, "armed": True, "reason": "ok"}
