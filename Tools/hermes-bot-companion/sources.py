"""Fixed own-profile context sources, read safely and hashed locally.

Ported from proactive-primary/proactive_observe.py (read_source): no symlinks, regular files only,
at most 64 KiB, no control characters, never outside the profile home. Only the digests drive the
event ledger; text excerpts feed the worth-waking appraisal and are treated as untrusted there.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
from contextlib import closing
from datetime import datetime
from hashlib import sha256
from pathlib import Path

SOURCES = ("memories/MEMORY.md", "memories/USER.md", "cron/jobs.json")
# Only these files can make the companion think "context changed". cron/jobs.json is read for the
# worth-waking appraisal (what is scheduled) but never hashed: other workers add, rename, enable and
# disable jobs all day, and measured live (2026-10-10) those edits were the only "changes" that ever
# restarted the escalation and put "something changed" into the wake prompt. Real new owner activity
# needs no digest: a human row in the Bot Chat already resets the unanswered count (core.effective_nudges).
SIGNAL_SOURCES = ("memories/MEMORY.md", "memories/USER.md")
_MAX_BYTES = 65536
# Routine results (2026-10-13): what a cron job FOUND is the signal, not that the job exists. The newest
# `cron/output/<job id>/<YYYY-MM-DD_HH-MM-SS>.md` holds the run's "## Response"; jobs.json holds its status.
_JOB_ID = re.compile(r"[A-Za-z0-9_-]{4,64}")
_OUTPUT_NAME = re.compile(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.md")
ROUTINE_TEXT_MAX = 400
MAX_ROUTINES = 12
FAILING_STATUSES = ("error", "blocked_config")


def read_source(home: Path, relative: str) -> dict | None:
    if relative not in SOURCES:
        raise ValueError("unsupported observation source")
    return _read_safely(home, relative)


def _read_safely(home: Path, relative: str) -> dict | None:
    path = Path(home) / relative
    try:
        if path.parent.is_symlink() or path.is_symlink():
            return None
        path.resolve(strict=True).relative_to(Path(home).resolve(strict=True))
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_size > _MAX_BYTES or before.st_nlink != 1:
                return None
            body = os.read(fd, _MAX_BYTES + 1)
            after = os.fstat(fd)
            if (before.st_ino, before.st_size, before.st_mtime_ns) != (
                    after.st_ino, after.st_size, after.st_mtime_ns):
                return None
        finally:
            os.close(fd)
        text = body.decode("utf-8")
        if any(ord(c) < 32 and c not in "\n\t\r" for c in text):
            return None
        return {"digest": sha256(body).hexdigest(), "text": text}
    except (OSError, UnicodeError, ValueError):
        return None


def _epoch(value: object) -> float:
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _response(text: str) -> str:
    """The run's answer: what follows the "## Response" heading of a cron output file."""
    _, found, after = text.partition("\n## Response")
    return " ".join(after.split())[:ROUTINE_TEXT_MAX] if found else ""


def latest_output(home: Path, job_id: str) -> str:
    """The newest run's response text for one job ('' when none is readable)."""
    if _JOB_ID.fullmatch(job_id) is None:
        return ""
    folder = Path(home) / "cron" / "output" / job_id
    try:
        if folder.is_symlink() or not folder.is_dir():
            return ""
        names = sorted(n for n in os.listdir(folder) if _OUTPUT_NAME.fullmatch(n))
    except OSError:
        return ""
    if not names:
        return ""
    value = _read_safely(home, f"cron/output/{job_id}/{names[-1]}")
    return _response(value["text"]) if value else ""


def routine(home: Path, job: dict) -> dict | None:
    """One job as a signal: name, status, when it last ran, whether it is failing, what it found."""
    job_id, name = job.get("id"), job.get("name")
    if not isinstance(job_id, str) or _JOB_ID.fullmatch(job_id) is None or not isinstance(name, str):
        return None
    status = job.get("last_status") if isinstance(job.get("last_status"), str) else ""
    streak = job.get("failure_streak") if type(job.get("failure_streak")) is int else 0
    ran_at = job.get("last_run_at") if isinstance(job.get("last_run_at"), str) else ""
    return {"id": job_id, "name": name[:80], "status": status[:40], "ran_at": ran_at[:40],
            "ran_ts": _epoch(ran_at), "failing": status in FAILING_STATUSES or streak > 0,
            "enabled": job.get("enabled") is not False, "text": latest_output(home, job_id) if ran_at else ""}


def collect(home: Path) -> dict:
    """{'digests', 'memory', 'schedule', 'routines'}; missing sources skipped.

    `digests` holds SIGNAL_SOURCES only. `schedule` is appraisal context, never a change signal.
    `routines` are the jobs' latest results (status and response text): the input for routine issues
    (issues.sync_routines) and for the worth-waking review."""
    digests, memory, schedule, routines = {}, [], [], []
    for source in SOURCES:
        value = read_source(home, source)
        if value is None:
            continue
        if source in SIGNAL_SOURCES:
            digests[source] = value["digest"]
        if source.startswith("memories/"):
            memory.append({"source": Path(source).name, "text": value["text"]})
            continue
        try:
            doc = json.loads(value["text"])
        except ValueError:
            continue
        jobs = doc.get("jobs", []) if isinstance(doc, dict) else doc
        for job in (jobs if isinstance(jobs, list) else [])[:MAX_ROUTINES]:
            if isinstance(job, dict):
                row = {k: job[k] for k in ("name", "enabled", "schedule")
                       if isinstance(job.get(k), (str, bool, int, float))}
                if row:
                    schedule.append(row)
                result = routine(home, job)
                if result:
                    routines.append(result)
    return {"digests": digests, "memory": memory, "schedule": schedule, "routines": routines}


def _harness_chat_routes(home: Path) -> set[str]:
    from hermes_cli.config import load_config_readonly
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    token = set_hermes_home_override(home)
    try:
        plugins = load_config_readonly().get("plugins", {})
    finally:
        reset_hermes_home_override(token)
    entry = plugins.get("entries", {}).get("hermes-bot-harness", {})
    settings, legacy = entry.get("settings") or {}, entry.get("config") or {}
    profiles = settings.get("profiles", legacy.get("profiles", ["hermesbot"]))
    if not isinstance(profiles, list) or home.name not in profiles:
        return set()
    disabled = plugins.get("disabled")
    if isinstance(disabled, list) and "hermes-bot-harness" in disabled:
        return set()
    routes = settings.get("wake_chats", legacy.get("wake_chats", []))
    if not isinstance(routes, list):
        return set()
    return {
        "gateway-admitted:" + route[0] + ":" + sha256(json.dumps(route, separators=(",", ":")).encode()).hexdigest()
        for route in routes
        if isinstance(route, list) and len(route) == 3 and all(isinstance(item, str) and item for item in route)
    }


def harness_signals(home: Path, since: float, now: float) -> list[tuple[str, float]]:
    if home.parent.name != "profiles":
        return []
    path = home.parent.parent / "plugin-data" / "hermes-bot-harness" / home.name / "receipts.sqlite3"
    try:
        routes = _harness_chat_routes(home)
        if not routes:
            return []
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
            rows = db.execute(
                "SELECT dedupe_key, created_at, provenance FROM receipts WHERE source = 'chat' AND importance >= 3 "
                "AND expires_at > ? AND created_at > ? AND created_at <= ? ORDER BY id DESC",
                (now, since, now),
            )
            return [(key, created) for key, created, provenance in rows if provenance in routes]
    except (ImportError, AttributeError, TypeError, ValueError, OSError, sqlite3.Error, SystemExit):
        return []
