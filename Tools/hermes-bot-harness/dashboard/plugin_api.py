"""Cron run outcomes for Hermes Neo's Tasks feed: what each run of a Bot's routines did with its result.

Hermes keeps every cron run's delivery outcome in the profile's execution ledger
(``<profile home>/cron/executions.db``, column ``delivery_outcome``, ``cron/executions.py`` at the pinned
``eb729a56``), but its own runs route (``hermes_cli/web_routers/cron.py`` ``_owner_profile_executions``) answers
only ``status`` and ``error``. This route reads the ledger, the job store and the run sessions' admissions
read-only and answers a few fields per run, so the app can say "Sent you" or "Couldn't send" and tell a
follow-up a Bot set for itself from a routine the owner set.

Route, mounted by ``hermes serve`` under /api/plugins/hermes-bot-harness/ behind the dashboard's auth:
  GET runs?bot=<profile>&since=<epoch>&limit=<n>  -> {ok, bot, since, limit, runs: [...], jobs: [...]}

The Bot is named by ``bot``, never ``profile``: the gateway claims ``?profile=`` on plugin routes and sends the
request to that profile's own plugin host (``hermes_cli/web_server_plugin_profiles.py``), where this plugin
isn't enabled. This file runs in the launch profile (the root home) and opens the named profile's files itself.

Nothing is written: SQLite opens with ``mode=ro`` and a short timeout, ``jobs.json`` is read as a file, and
no Hermes helper that creates directories or migrates a schema is called. Only the fields below leave the box:
no prompts, no output, no errors, no delivery targets or origin chat ids.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Response

logger = logging.getLogger("hermes_bot_harness.runs")
router = APIRouter()

RUNS_LIMIT_DEFAULT = 50
RUNS_LIMIT_MAX = 200
JOBS_MAX = 200
SINCE_DEFAULT_S = 2 * 86400
# The ledger keeps the last 1000 terminal runs (MAX_TERMINAL_EXECUTIONS); a week is plenty for a feed.
SINCE_MAX_S = 7 * 86400
DB_TIMEOUT_S = 2.0
JOBS_FILE_MAX_BYTES = 8 * 1024 * 1024
# hermes_constants.PROFILE_ID_RE at eb729a56.
PROFILE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
# The scheduler admits each fire under ``cron:<job>:<execution>`` as this principal
# (persistence/sqlite/_state/keys.py); that admission is the run session's only link to its ledger row.
CRON_PRINCIPAL = "cron-owner"
CRON_REQUEST_PREFIX = "cron:"

NO_STORE = {"Cache-Control": "no-store"}


class RunsError(Exception):
    """A refusal; ``status`` is the HTTP status it means."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


# --- Hermes seams ------------------------------------------------------------------------------------------------


def _root() -> Path:
    """The Hermes root (``~/.hermes``), where ``profiles/<name>`` live."""
    from hermes_constants import get_default_hermes_root

    return Path(get_default_hermes_root())


def _profile_deleted(home: Path) -> bool:
    try:
        from hermes_constants import named_profile_is_deleted
    except ImportError:
        return False
    try:
        return bool(named_profile_is_deleted(home))
    except Exception:  # noqa: BLE001 - an unreadable tombstone isn't proof of deletion
        return False


# --- Reading -----------------------------------------------------------------------------------------------------


def profile_home(bot: Optional[str]) -> Tuple[str, Path]:
    """``(name, home)`` for a profile name as Hermes normalizes it; ``default`` is the root itself."""
    name = (bot or "default").strip()
    name = "default" if name.casefold() == "default" else name.lower()
    if name != "default" and not PROFILE_ID.match(name):
        raise RunsError(400, f"{name!r} is not a valid profile name.")
    root = _root()
    home = root if name == "default" else root / "profiles" / name
    if not home.is_dir() or (name != "default" and _profile_deleted(home)):
        raise RunsError(404, f"Profile '{name}' does not exist.")
    return name, home


def _open_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=DB_TIMEOUT_S)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _epoch(text: Any) -> Optional[float]:
    """Ledger stamps are ISO text in the owner's zone, with its offset (``hermes_time.now().isoformat()``)."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        return datetime.fromisoformat(text.strip()).timestamp()
    except ValueError:
        return None


def _missing_table(exc: sqlite3.OperationalError) -> bool:
    return "no such table" in str(exc)


def read_executions(home: Path, since: float, limit: int) -> List[Dict[str, Any]]:
    """The newest ledger rows claimed at or after ``since``. No ledger (a profile that never ran a routine) is
    no rows. Stamps carry their offset, so instants are compared with ``julianday``, as ``list_executions``."""
    path = home / "cron" / "executions.db"
    if not path.is_file():
        return []
    conn = _open_ro(path)
    try:
        try:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(executions)")}
        except sqlite3.OperationalError as exc:
            if _missing_table(exc):
                return []
            raise
        if not columns:
            return []
        # A ledger from before delivery outcomes were recorded has no column for them.
        outcome = "delivery_outcome" if "delivery_outcome" in columns else "NULL AS delivery_outcome"
        rows = conn.execute(
            f"SELECT id, job_id, status, {outcome}, claimed_at, started_at, finished_at FROM executions"
            " WHERE julianday(claimed_at) >= julianday(?, 'unixepoch')"
            " ORDER BY julianday(claimed_at) DESC, claimed_at DESC, id DESC LIMIT ?",
            (float(since), int(limit)),
        ).fetchall()
    finally:
        conn.close()
    return [{
        "execution_id": str(row["id"]),
        "job_id": str(row["job_id"]),
        "status": str(row["status"] or ""),
        "delivery_outcome": row["delivery_outcome"] if isinstance(row["delivery_outcome"], str) else None,
        # A run not yet marked running has only its claim.
        "started_at": _epoch(row["started_at"]) or _epoch(row["claimed_at"]),
        "finished_at": _epoch(row["finished_at"]),
    } for row in rows]


def read_run_sessions(home: Path, runs: List[Dict[str, Any]]) -> Dict[str, str]:
    """Each run's session, by execution id, from the scheduler's admission (``cron_run_identity``). A run from
    before the unified runtime (``cron_<job>_<time>`` sessions) has none: it stays unknown here."""
    path = home / "state.db"
    requests = {f"{CRON_REQUEST_PREFIX}{run['job_id']}:{run['execution_id']}": run["execution_id"] for run in runs}
    if not requests or not path.is_file():
        return {}
    conn = _open_ro(path)
    try:
        marks = ",".join("?" for _ in requests)
        try:
            rows = conn.execute(
                "SELECT request_id, target_session_id FROM session_admissions"
                f" WHERE principal_id = ? AND request_id IN ({marks}) ORDER BY seq DESC",
                (CRON_PRINCIPAL, *requests),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if _missing_table(exc):
                return {}
            raise
    finally:
        conn.close()
    # Newest first, so a run's first admission is written last and wins: its first session, the one Hermes lists.
    sessions: Dict[str, str] = {}
    for row in rows:
        if isinstance(row["target_session_id"], str) and row["target_session_id"]:
            sessions[requests[row["request_id"]]] = row["target_session_id"]
    return sessions


def _deliver_lane(job: Dict[str, Any]) -> str:
    """``_normalize_deliver_value`` (cron/scheduler_delivery.py): falsy is ``local``, a list is joined."""
    deliver = job.get("deliver", "local")
    if deliver is None or deliver == "":
        return "local"
    if isinstance(deliver, (list, tuple)):
        parts = [str(part).strip() for part in deliver if str(part).strip()]
        return ",".join(parts) if parts else "local"
    return str(deliver).strip()


def read_jobs(home: Path, referenced: List[str]) -> List[Dict[str, Any]]:
    """Who set each job and whether its results stay on the box. ``set_by_bot``: the job carries an ``origin``,
    which only the cron tool stamps, from the chat it ran in (``cron/job_args.py`` ``_origin_from_env``);
    the dashboard and the CLI never do. ``local_only``: its deliver lane is ``local``, whose runs the ledger
    books ``suppressed`` whether or not the Bot said anything. Jobs the runs name come first."""
    path = home / "cron" / "jobs.json"
    if not path.is_file():
        return []
    if path.stat().st_size > JOBS_FILE_MAX_BYTES:
        raise RunsError(503, "The Bot's routines file is too large to read.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise RunsError(503, "Couldn't read the Bot's routines.") from None
    jobs = data.get("jobs") if isinstance(data, dict) else data
    if not isinstance(jobs, list):
        return []
    answers: Dict[str, Dict[str, Any]] = {}
    for job in jobs:
        if not isinstance(job, dict) or not isinstance(job.get("id"), str) or not job["id"]:
            continue
        origin = job.get("origin")
        answers.setdefault(job["id"], {
            "job_id": job["id"],
            "set_by_bot": isinstance(origin, dict) and bool(origin.get("platform")),
            "local_only": _deliver_lane(job) == "local",
        })
    order = list(dict.fromkeys([job_id for job_id in referenced if job_id in answers] + list(answers)))
    return [answers[job_id] for job_id in order[:JOBS_MAX]]


def runs(bot: Optional[str], since: Optional[float], limit: Optional[int], now: Optional[float] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    name, home = profile_home(bot)
    since = now - SINCE_DEFAULT_S if since is None else max(float(since), now - SINCE_MAX_S)
    limit = max(1, min(int(limit or RUNS_LIMIT_DEFAULT), RUNS_LIMIT_MAX))
    try:
        rows = read_executions(home, since, limit)
        sessions = read_run_sessions(home, rows)
        jobs = read_jobs(home, [row["job_id"] for row in rows])
    except (sqlite3.Error, OSError) as exc:
        logger.warning("cron runs for %s could not be read: %s", name, type(exc).__name__)
        raise RunsError(503, f"Couldn't read this Bot's cron runs ({type(exc).__name__}).") from None
    for row in rows:
        row["session_id"] = sessions.get(row["execution_id"])
    return {"ok": True, "bot": name, "since": since, "limit": limit, "runs": rows, "jobs": jobs}


@router.get("/runs")
def get_runs(response: Response, bot: Optional[str] = None, since: Optional[float] = None,
             limit: Optional[int] = None) -> Dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    try:
        return runs(bot, since, limit)
    except RunsError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc), headers=NO_STORE) from None
