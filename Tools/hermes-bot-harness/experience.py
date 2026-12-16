"""Passive, profile-scoped experience capture (PR 1b, docs/neo-experience-capture.md).

Records refs, keyed fingerprints, counts and classes for authorized Board task execution. It never stores
prompt bodies, tool results, messages, hidden reasoning or secrets. Capture is off by default, runs behind a
non-blocking queue, and a failure never raises into a turn or a task.

The module is self-contained (stdlib only) so its CLI works without the Hermes runtime:

    python experience.py health --store .../experience.sqlite3
    python experience.py prune --store .../experience.sqlite3 --profile hermesbot
    python experience.py delete --store .../experience.sqlite3 --profile hermesbot --task t_abc
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
import queue
import re
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = 1
RETENTION_DAYS = 180
MAX_BYTES = 200 * 1024 * 1024
DEFAULT_QUEUE_SIZE = 512
VISIBILITY_SCOPE = "profile"

SOURCE_CLASSES = ("board_task", "task_execution", "cross_profile_session", "personal_chat",
                  "third_party", "corporate")
# v1 stores authorized Board tasks and their execution records only. Cross-profile sources appear as
# source.used / taint classes, never as content. Personal chat records are deferred, not designed out.
V1_SOURCE_CLASSES = ("board_task", "task_execution", "cross_profile_session")
TAINT_CLASSES = ("cross_profile_session", "personal_chat", "third_party", "corporate")
PERMISSIONS = ("capture", "evaluation", "training_capability", "training_personal", "export")
LEARNING_PERMISSIONS = ("evaluation", "training_capability", "training_personal")
PERMISSION_STATES = ("allowed", "denied", "unknown")
DEFAULT_PERMISSIONS = {
    "capture": "allowed",
    "evaluation": "unknown",
    "training_capability": "unknown",
    "training_personal": "unknown",
    "export": "denied",
}
EVENT_TYPES = (
    "run.bound", "task.body.revision", "llm.call", "context.injected", "tool.observed",
    "tool.result.transformed", "context.compaction", "intervention.shadow", "intervention.enforce",
    "goal.verdict", "verification", "task.blocked", "decision.approval", "source.used",
    "invalidation", "superseded",
)
EVENT_FIELDS = (
    "schema_version", "event_id", "event_type", "observed_at", "occurred_at", "source",
    "source_event_ref", "profile_ref", "board_ref", "task_ref", "run_ref", "session_ref", "turn_ref",
    "tool_call_ref", "parent_event_ref", "related_event_refs", "revision_refs", "evidence_refs",
    "source_class", "derived_from_classes", "visibility_scope", "permissions", "learning_eligibility",
    "metadata",
)

SAFE_LABEL = re.compile(r"^[A-Za-z0-9_.:@/+=#-]{1,400}$")
META_KEY = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
BOARD = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
TASK_ID = re.compile(r"^[A-Za-z0-9_.:/@=-]{1,120}$")
RUN_ID = re.compile(r"^[0-9]{1,20}$")
UUID_EVENT = re.compile(r"^[0-9a-f]{32,64}$")
SESSION_LINK = re.compile(r"^@session:(?:(?P<profile>[^/]+)/)?(?P<session>[^/]+)$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")

SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"sk_(?:live|test)_[A-Za-z0-9]{10,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"gho_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"(?i)\b(?:password|passwd|api[_-]?key|secret|token|authorization)\s*[:=]\s*\S{4,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}"),
)
SENSITIVE_ARG_KEY = re.compile(r"(?i)(password|passwd|secret|token|api[_-]?key|authorization|cookie|credential)")
GOAL_STOP_PREFIXES = {
    "Goal-mode judge ruled the goal unachievable:": "judge-blocked",
    "Goal-mode worker's output looked complete but it never called kanban_complete": "not-finalized",
    "Goal-mode worker exhausted its turn budget": "budget-exhausted",
}


def contains_secret(value) -> bool:
    if isinstance(value, str):
        return any(pattern.search(value) for pattern in SECRET_PATTERNS)
    if isinstance(value, dict):
        return any(contains_secret(key) or contains_secret(item) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return any(contains_secret(item) for item in value)
    return False


def eligible(event: dict, purpose: str) -> bool:
    """Only an explicit 'allowed' permission grants a purpose. Unknown is denied."""
    if purpose not in PERMISSIONS:
        return False
    permissions = event.get("permissions") if isinstance(event, dict) else None
    return isinstance(permissions, dict) and permissions.get(purpose) == "allowed"


def _eligibility(permissions: dict) -> str:
    allowed = [name for name in LEARNING_PERMISSIONS if permissions.get(name) == "allowed"]
    return ",".join(allowed) if allowed else "excluded"


def _label(value, default="unknown", limit=120) -> str:
    if isinstance(value, str):
        text = value.strip()
        if text and len(text) <= limit and SAFE_LABEL.fullmatch(text) is not None:
            return text
    return default


def _number(value, low=0, high=10**12):
    if type(value) is bool:
        return None
    if isinstance(value, (int, float)) and math.isfinite(value) and low <= abs(value) <= high:
        return int(value) if isinstance(value, int) or float(value).is_integer() else round(float(value), 3)
    return None


def _count(value):
    return value if type(value) is int and 0 <= value <= 10**12 else None


def _epoch(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
        return float(value)
    return None


def make_event(event_type: str, *, source: str, source_event_ref: str, profile_ref: str,
               source_class: str = "task_execution", observed_at=None, occurred_at=None, board_ref=None,
               task_ref=None, run_ref=None, session_ref=None, turn_ref=None, tool_call_ref=None,
               parent_event_ref=None, related_event_refs=None, revision_refs=None, evidence_refs=None,
               visibility_scope: str = VISIBILITY_SCOPE, permissions=None, metadata=None,
               derived_from_classes=None, event_id=None) -> dict:
    """Build one event in the v1 contract. Ingest fills event_id and defaults when omitted."""
    merged = dict(DEFAULT_PERMISSIONS)
    if isinstance(permissions, dict):
        merged.update({key: value for key, value in permissions.items() if key in PERMISSIONS})
    return {
        "schema_version": SCHEMA_VERSION,
        "event_id": event_id or uuid.uuid4().hex,
        "event_type": event_type,
        "observed_at": time.time() if observed_at is None else observed_at,
        "occurred_at": occurred_at,
        "source": source,
        "source_event_ref": source_event_ref,
        "profile_ref": profile_ref,
        "board_ref": board_ref,
        "task_ref": task_ref,
        "run_ref": run_ref,
        "session_ref": session_ref,
        "turn_ref": turn_ref,
        "tool_call_ref": tool_call_ref,
        "parent_event_ref": parent_event_ref,
        "related_event_refs": list(related_event_refs or []),
        "revision_refs": dict(revision_refs or {}),
        "evidence_refs": list(evidence_refs or []),
        "source_class": source_class,
        "derived_from_classes": list(derived_from_classes or []),
        "visibility_scope": visibility_scope,
        "permissions": merged,
        "learning_eligibility": _eligibility(merged),
        "metadata": dict(metadata or {}),
    }


@dataclass(frozen=True)
class IngestResult:
    status: str  # stored | duplicate | rejected
    reason: str | None = None


class KeyedFingerprints:
    """Per-profile local HMAC key. Fingerprints prove identity but cannot rebuild content."""

    def __init__(self, path: Path | None = None, key: bytes | None = None):
        self.path = Path(path) if path is not None else None
        self._key = key
        self._lock = threading.Lock()

    def _load(self) -> bytes:
        if self._key is not None:
            return self._key
        with self._lock:
            if self._key is not None:
                return self._key
            if self.path is None:
                self._key = secrets.token_bytes(32)
                return self._key
            try:
                data = self.path.read_bytes()
            except FileNotFoundError:
                data = b""
            if len(data) < 32:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                try:
                    fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    data = self.path.read_bytes()
                else:
                    data = secrets.token_hex(32).encode()
                    with os.fdopen(fd, "wb") as handle:
                        handle.write(data)
            if len(data) < 32:
                raise ValueError("experience key is too short")
            self._key = data[:128]
            return self._key

    def fp(self, *parts) -> str:
        encoded = json.dumps(parts, separators=(",", ":"), ensure_ascii=False, default=str).encode()
        return hmac.new(self._load(), encoded, hashlib.sha256).hexdigest()

    def forget(self) -> None:
        """Crypto-shred: removing the key makes every stored fingerprint of this profile unjoinable."""
        with self._lock:
            self._key = None
            if self.path is not None:
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass

    def readable_bytes(self) -> bool:
        return self.path is not None and self.path.exists()


SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    schema_version INTEGER NOT NULL,
    event_id TEXT NOT NULL UNIQUE,
    event_type TEXT NOT NULL,
    observed_at REAL NOT NULL,
    occurred_at REAL,
    source TEXT NOT NULL,
    source_event_ref TEXT NOT NULL,
    profile_ref TEXT NOT NULL,
    board_ref TEXT,
    task_ref TEXT,
    run_ref TEXT,
    session_ref TEXT,
    turn_ref TEXT,
    tool_call_ref TEXT,
    parent_event_ref TEXT,
    related_event_refs TEXT NOT NULL,
    revision_refs TEXT NOT NULL,
    evidence_refs TEXT NOT NULL,
    source_class TEXT NOT NULL,
    derived_from_classes TEXT NOT NULL,
    visibility_scope TEXT NOT NULL,
    permissions TEXT NOT NULL,
    learning_eligibility TEXT NOT NULL,
    metadata TEXT NOT NULL,
    payload_bytes INTEGER NOT NULL,
    UNIQUE(source, source_event_ref)
);
CREATE INDEX IF NOT EXISTS events_task_run ON events(board_ref, task_ref, run_ref);
CREATE INDEX IF NOT EXISTS events_observed ON events(observed_at);
CREATE TABLE IF NOT EXISTS run_taints (
    board_ref TEXT NOT NULL,
    task_ref TEXT NOT NULL,
    run_ref TEXT NOT NULL,
    source_class TEXT NOT NULL,
    recorded_at REAL NOT NULL,
    PRIMARY KEY (board_ref, task_ref, run_ref, source_class)
);
CREATE TABLE IF NOT EXISTS capture_health (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    updated_at REAL,
    stored INTEGER NOT NULL DEFAULT 0,
    deduped INTEGER NOT NULL DEFAULT 0,
    rejected INTEGER NOT NULL DEFAULT 0,
    dropped INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    saturated INTEGER NOT NULL DEFAULT 0,
    events INTEGER NOT NULL DEFAULT 0,
    bytes INTEGER NOT NULL DEFAULT 0
);
"""

_COLUMNS = (
    "seq", "schema_version", "event_id", "event_type", "observed_at", "occurred_at", "source",
    "source_event_ref", "profile_ref", "board_ref", "task_ref", "run_ref", "session_ref", "turn_ref",
    "tool_call_ref", "parent_event_ref", "related_event_refs", "revision_refs", "evidence_refs",
    "source_class", "derived_from_classes", "visibility_scope", "permissions", "learning_eligibility",
    "metadata", "payload_bytes",
)
_JSON_COLUMNS = ("related_event_refs", "revision_refs", "evidence_refs", "derived_from_classes",
                 "permissions", "metadata")


class ExperienceStore:
    """Profile-scoped SQLite store. Refs, keyed fingerprints, counts and classes only."""

    def __init__(self, path: Path, profile: str, max_bytes: int = MAX_BYTES):
        self.path = Path(path)
        self.profile = profile
        self.max_bytes = max(1024, int(max_bytes))

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.path.exists():
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        db = sqlite3.connect(self.path, timeout=0.2)
        db.executescript(SCHEMA)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        return db

    # -- validation ---------------------------------------------------------------------------

    def _valid_metadata(self, value, depth=0) -> bool:
        if value is None or isinstance(value, bool):
            return True
        if type(value) is int:
            return abs(value) <= 10**12
        if isinstance(value, float):
            return math.isfinite(value) and abs(value) <= 10**12
        if isinstance(value, str):
            return len(value) <= 200 and SAFE_LABEL.fullmatch(value) is not None
        if isinstance(value, list):
            return len(value) <= 64 and depth < 3 and all(self._valid_metadata(item, depth + 1) for item in value)
        if isinstance(value, dict):
            return (len(value) <= 32 and depth < 3 and all(
                isinstance(key, str) and META_KEY.fullmatch(key) is not None
                and self._valid_metadata(item, depth + 1) for key, item in value.items()))
        return False

    def _valid_refs(self, event: dict, error: list) -> None:
        for field in ("board_ref", "task_ref", "run_ref", "session_ref", "turn_ref", "tool_call_ref",
                      "parent_event_ref"):
            value = event.get(field)
            if value is not None and not (isinstance(value, str) and len(value) <= 200
                                           and SAFE_LABEL.fullmatch(value)):
                error.append(field)
        for field, limit in (("related_event_refs", 64), ("evidence_refs", 64)):
            values = event.get(field)
            if not isinstance(values, list) or len(values) > limit or any(
                    not isinstance(item, str) or len(item) > 400 or SAFE_LABEL.fullmatch(item) is None
                    for item in values):
                error.append(field)
        refs = event.get("revision_refs")
        if not isinstance(refs, dict) or len(refs) > 16 or any(
                not isinstance(key, str) or META_KEY.fullmatch(key) is None or not self._valid_metadata(value)
                for key, value in refs.items()):
            error.append("revision_refs")
        for field in ("derived_from_classes",):
            values = event.get(field)
            if not isinstance(values, list) or len(values) > 8 or any(
                    item not in TAINT_CLASSES for item in values):
                error.append(field)

    def _normalise(self, event: dict):
        if not isinstance(event, dict):
            return None, "not_mapping"
        if any(key not in EVENT_FIELDS for key in event):
            return None, "unknown_field"
        if event.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
            return None, "schema_version"
        event_type = event.get("event_type")
        if event_type not in EVENT_TYPES:
            return None, "event_type"
        source = event.get("source")
        if not isinstance(source, str) or len(source) > 80 or SAFE_LABEL.fullmatch(source) is None:
            return None, "source"
        ref = event.get("source_event_ref")
        if not isinstance(ref, str) or not ref or len(ref) > 400 or SAFE_LABEL.fullmatch(ref) is None:
            return None, "source_event_ref"
        profile = event.get("profile_ref")
        if profile != self.profile:
            return None, "profile"
        source_class = event.get("source_class")
        if event_type == "source.used":
            # Provenance of a source the task consulted: cross-profile or the profile's own personal
            # chat (class only, keyed refs, sizes). No content is ever stored.
            if source_class not in ("cross_profile_session", "personal_chat"):
                return None, "source_class"
        elif source_class not in ("board_task", "task_execution"):
            return None, "source_class"
        observed_at = event.get("observed_at")
        if not isinstance(observed_at, (int, float)) or isinstance(observed_at, bool) \
                or not math.isfinite(observed_at):
            return None, "observed_at"
        occurred_at = event.get("occurred_at")
        if occurred_at is not None and (not isinstance(occurred_at, (int, float))
                                        or isinstance(occurred_at, bool) or not math.isfinite(occurred_at)):
            return None, "occurred_at"
        event_id = event.get("event_id")
        if event_id is None:
            event_id = uuid.uuid4().hex
        elif not isinstance(event_id, str) or UUID_EVENT.fullmatch(event_id) is None:
            return None, "event_id"
        permissions = dict(DEFAULT_PERMISSIONS)
        given = event.get("permissions")
        if isinstance(given, dict):
            if any(key not in PERMISSIONS or value not in PERMISSION_STATES for key, value in given.items()):
                return None, "permissions"
            permissions.update(given)
        elif given is not None:
            return None, "permissions"
        visibility = event.get("visibility_scope", VISIBILITY_SCOPE)
        if visibility != VISIBILITY_SCOPE:
            return None, "visibility_scope"
        metadata = event.get("metadata", {})
        if not isinstance(metadata, dict) or not self._valid_metadata(metadata):
            return None, "metadata"
        normalized = {
            "schema_version": SCHEMA_VERSION,
            "event_id": event_id,
            "event_type": event_type,
            "observed_at": float(observed_at),
            "occurred_at": None if occurred_at is None else float(occurred_at),
            "source": source,
            "source_event_ref": ref,
            "profile_ref": self.profile,
            "board_ref": event.get("board_ref"),
            "task_ref": event.get("task_ref"),
            "run_ref": event.get("run_ref"),
            "session_ref": event.get("session_ref"),
            "turn_ref": event.get("turn_ref"),
            "tool_call_ref": event.get("tool_call_ref"),
            "parent_event_ref": event.get("parent_event_ref"),
            "related_event_refs": sorted(set(event.get("related_event_refs") or [])),
            "revision_refs": dict(event.get("revision_refs") or {}),
            "evidence_refs": sorted(set(event.get("evidence_refs") or [])),
            "source_class": source_class,
            "derived_from_classes": sorted(set(event.get("derived_from_classes") or [])),
            "visibility_scope": visibility,
            "permissions": permissions,
            "learning_eligibility": _eligibility(permissions),
            "metadata": dict(metadata),
        }
        if event_type == "verification" and not normalized["evidence_refs"]:
            normalized["metadata"].setdefault("evidence", "unknown")
        errors: list[str] = []
        self._valid_refs(normalized, errors)
        if errors:
            return None, errors[0]
        if event_type in ("invalidation", "superseded") and not normalized["parent_event_ref"]:
            return None, "parent_event_ref"
        if contains_secret(normalized):
            return None, "secret"
        return normalized, None

    # -- write side ---------------------------------------------------------------------------

    def _bump_health(self, db: sqlite3.Connection, *, stored=0, deduped=0, rejected=0,
                     dropped=None, failed=None, saturated=None) -> None:
        counts = db.execute("SELECT COUNT(*), COALESCE(SUM(payload_bytes), 0) FROM events").fetchone()
        row = db.execute(
            "SELECT dropped, failed, saturated FROM capture_health WHERE id = 1").fetchone() or (0, 0, 0)
        db.execute(
            """INSERT INTO capture_health
               (id, updated_at, stored, deduped, rejected, dropped, failed, saturated, events, bytes)
               VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                 updated_at=excluded.updated_at,
                 stored=stored + excluded.stored,
                 deduped=deduped + excluded.deduped,
                 rejected=rejected + excluded.rejected,
                 dropped=excluded.dropped, failed=excluded.failed, saturated=excluded.saturated,
                 events=excluded.events, bytes=excluded.bytes""",
            (time.time(), stored, deduped, rejected,
             row[0] if dropped is None else dropped, row[1] if failed is None else failed,
             row[2] if saturated is None else saturated, counts[0], counts[1]),
        )

    def _run_taints(self, db: sqlite3.Connection, board, task, run) -> list[str]:
        if not all(isinstance(item, str) and item for item in (board, task, run)):
            return []
        rows = db.execute(
            "SELECT source_class FROM run_taints WHERE board_ref=? AND task_ref=? AND run_ref=?",
            (board, task, run)).fetchall()
        return [row[0] for row in rows]

    def _apply_taint_to_existing(self, db: sqlite3.Connection, board, task, run) -> None:
        taints = set(self._run_taints(db, board, task, run))
        if not taints:
            return
        rows = db.execute(
            "SELECT seq, derived_from_classes FROM events WHERE board_ref=? AND task_ref=? AND run_ref=?",
            (board, task, run)).fetchall()
        for seq, current in rows:
            classes = set(json.loads(current or "[]"))
            merged = sorted(classes | taints)
            if merged != sorted(classes):
                db.execute("UPDATE events SET derived_from_classes=? WHERE seq=?",
                           (json.dumps(merged, separators=(",", ":")), seq))

    def _enforce_max_bytes(self, db: sqlite3.Connection, max_bytes: int) -> int:
        total = db.execute("SELECT COALESCE(SUM(payload_bytes), 0) FROM events").fetchone()[0]
        if total <= max_bytes or max_bytes <= 0:
            return 0
        rows = db.execute("SELECT seq, payload_bytes FROM events ORDER BY seq").fetchall()
        running = total
        remove_until = 0
        for seq, size in rows:
            if running <= max_bytes:
                break
            running -= size or 0
            remove_until = seq
        if remove_until:
            db.execute("DELETE FROM events WHERE seq <= ?", (remove_until,))
            return db.execute("SELECT changes()").fetchone()[0]
        return 0

    def ingest(self, event: dict) -> IngestResult:
        normalized, error = self._normalise(event)
        if error is not None:
            try:
                with closing(self._connect()) as db, db:
                    self._bump_health(db, rejected=1)
            except Exception:  # noqa: BLE001
                pass
            return IngestResult("rejected", error)
        payload = dict(normalized)
        payload["metadata"] = json.dumps(normalized["metadata"], sort_keys=True, separators=(",", ":"))
        for field in _JSON_COLUMNS:
            payload[field] = json.dumps(normalized[field], sort_keys=True, separators=(",", ":"))
        payload["derived_from_classes"] = json.dumps(normalized["derived_from_classes"], separators=(",", ":"))
        with closing(self._connect()) as db, db:
            taints = self._run_taints(db, normalized["board_ref"], normalized["task_ref"],
                                      normalized["run_ref"])
            derived = set(normalized["derived_from_classes"]) | set(taints)
            if normalized["event_type"] == "source.used" and normalized["source_class"] in TAINT_CLASSES:
                derived.add(normalized["source_class"])
            payload["derived_from_classes"] = json.dumps(sorted(derived), separators=(",", ":"))
            payload["payload_bytes"] = len(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                                      ensure_ascii=False).encode())
            columns = ",".join(_COLUMNS[1:-1])
            placeholders = ",".join("?" for _ in _COLUMNS[1:-1])
            try:
                cursor = db.execute(
                    f"INSERT INTO events ({columns}, payload_bytes) VALUES ({placeholders}, ?) "
                    "ON CONFLICT(source, source_event_ref) DO NOTHING",
                    tuple(payload[field] for field in _COLUMNS[1:-1]) + (payload["payload_bytes"],))
            except sqlite3.IntegrityError:
                return IngestResult("rejected", "event_id")
            if cursor.rowcount == 0:
                self._bump_health(db, deduped=1)
                return IngestResult("duplicate")
            if normalized["event_type"] == "source.used" and normalized["board_ref"] \
                    and normalized["task_ref"] and normalized["run_ref"]:
                for source_class in sorted(derived & set(TAINT_CLASSES)):
                    db.execute(
                        "INSERT INTO run_taints (board_ref, task_ref, run_ref, source_class, recorded_at) "
                        "VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                        (normalized["board_ref"], normalized["task_ref"], normalized["run_ref"],
                         source_class, time.time()))
                self._apply_taint_to_existing(db, normalized["board_ref"], normalized["task_ref"],
                                              normalized["run_ref"])
            self._enforce_max_bytes(db, self.max_bytes)
            self._bump_health(db, stored=1)
        return IngestResult("stored")

    # -- retention and deletion ---------------------------------------------------------------

    def prune(self, *, now=None, retention_days: float = RETENTION_DAYS,
              max_bytes: int = MAX_BYTES) -> dict:
        now = time.time() if now is None else now
        cutoff = now - max(0.0, float(retention_days)) * 86400
        with closing(self._connect()) as db, db:
            expired = db.execute("DELETE FROM events WHERE observed_at < ?", (cutoff,)).rowcount
            capped = self._enforce_max_bytes(db, max_bytes)
            self._bump_health(db)
            counts = db.execute("SELECT COUNT(*), COALESCE(SUM(payload_bytes), 0) FROM events").fetchone()
        return {"expired": int(expired or 0), "capped": int(capped or 0),
                "events": int(counts[0]), "bytes": int(counts[1])}

    def delete_events(self, *, task_ref=None, run_ref=None, before=None, board_ref=None) -> int:
        """Authorized deletion by task, run, board or time range. A bare profile delete is not offered here."""
        if all(value is None for value in (task_ref, run_ref, before, board_ref)):
            raise ValueError("an explicit task, run, board or time selector is required")
        clauses, args = [], []
        for column, value in (("task_ref", task_ref), ("run_ref", run_ref), ("board_ref", board_ref)):
            if value is not None:
                clauses.append(f"{column}=?")
                args.append(str(value))
        if before is not None:
            clauses.append("observed_at < ?")
            args.append(float(before))
        where = " AND ".join(clauses)
        taint_clauses, taint_args = [], []
        for column, value in (("board_ref", board_ref), ("task_ref", task_ref), ("run_ref", run_ref)):
            if value is not None:
                taint_clauses.append(f"{column}=?")
                taint_args.append(str(value))
        if before is not None:
            taint_clauses.append("recorded_at < ?")
            taint_args.append(float(before))
        with closing(self._connect()) as db, db:
            removed = db.execute(f"DELETE FROM events WHERE {where}", args).rowcount
            if taint_clauses:
                db.execute(f"DELETE FROM run_taints WHERE {' AND '.join(taint_clauses)}", taint_args)
            self._bump_health(db)
        return int(removed or 0)

    def persist_worker_counters(self, *, dropped=0, failed=0, saturated=False) -> None:
        try:
            with closing(self._connect()) as db, db:
                self._bump_health(db, dropped=int(dropped), failed=int(failed), saturated=1 if saturated else 0)
        except Exception:  # noqa: BLE001
            pass

    # -- read side ----------------------------------------------------------------------------

    def read_events(self, *, task_ref=None, run_ref=None, event_type=None, board_ref=None,
                    source=None) -> list[dict]:
        clauses, args = [], []
        for column, value in (("task_ref", task_ref), ("run_ref", run_ref), ("event_type", event_type),
                              ("board_ref", board_ref), ("source", source)):
            if value is not None:
                clauses.append(f"{column}=?")
                args.append(value)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with closing(self._connect()) as db:
            rows = db.execute(f"SELECT {', '.join(_COLUMNS)} FROM events{where} ORDER BY seq", args).fetchall()
        events = []
        for row in rows:
            item = dict(zip(_COLUMNS, row))
            for column in _JSON_COLUMNS:
                item[column] = json.loads(item[column]) if item[column] else ({} if column in
                    ("revision_refs", "permissions", "metadata") else [])
            item.pop("seq", None)
            item.pop("payload_bytes", None)
            events.append(item)
        return events

    def health(self) -> dict:
        if not self.path.exists():
            return {"profile": self.profile, "path": str(self.path), "updated_at": None,
                    "stored": 0, "deduped": 0, "rejected": 0, "dropped": 0, "failed": 0,
                    "saturated": False, "events": 0, "bytes": 0}
        try:
            with closing(self._connect()) as db:
                row = db.execute(
                    "SELECT updated_at, stored, deduped, rejected, dropped, failed, saturated, events, bytes "
                    "FROM capture_health WHERE id=1").fetchone() or (None, 0, 0, 0, 0, 0, 0, 0, 0)
            return {"profile": self.profile, "path": str(self.path), "updated_at": row[0],
                    "stored": row[1], "deduped": row[2], "rejected": row[3], "dropped": row[4],
                    "failed": row[5], "saturated": bool(row[6]), "events": row[7], "bytes": row[8]}
        except Exception as exc:  # noqa: BLE001
            return {"profile": self.profile, "path": str(self.path), "error": type(exc).__name__}


# -- event content helpers (in memory only; nothing here is stored verbatim) --------------------------

def _result_text(result) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, (bytes, bytearray)):
        return bytes(result).decode("utf-8", "replace")
    if result is None:
        return ""
    try:
        return json.dumps(result, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        return f"<{type(result).__name__}>"


def sanitized_args(args) -> dict:
    if not isinstance(args, dict):
        return {"_type": type(args).__name__}

    def clip(value, depth=0):
        if isinstance(value, str):
            return value[:4096] + (f"...[{len(value)}]" if len(value) > 4096 else "")
        if value is None or isinstance(value, bool) or isinstance(value, int):
            return value
        if isinstance(value, float):
            return value if math.isfinite(value) else None
        if isinstance(value, dict) and depth < 2:
            return {str(key)[:64]: clip(item, depth + 1) for key, item in list(value.items())[:64]
                    if not SENSITIVE_ARG_KEY.search(str(key))}
        if isinstance(value, (list, tuple)) and depth < 2:
            return [clip(item, depth + 1) for item in list(value)[:64]]
        return f"<{type(value).__name__}>"

    out = {}
    for key in list(args)[:64]:
        name = str(key)
        out[name[:64]] = "[redacted]" if SENSITIVE_ARG_KEY.search(name) else clip(args[key])
    return out


def classify_result(tool_name: str, result, status: str, error_type: str = "") -> str:
    """A class only: empty, denied, unavailable, timeout, no_match, partial, error, blocked, ok."""
    status_norm = _label(status, default="unknown", limit=24).lower()
    if status_norm == "blocked":
        return "blocked"
    error_label = _label(error_type, default="", limit=60).lower()
    if error_label:
        if "timeout" in error_label or "timed_out" in error_label:
            return "timeout"
        if "denied" in error_label or "permission" in error_label or "forbidden" in error_label:
            return "denied"
        if "unavailable" in error_label or "not_found" in error_label or "missing" in error_label:
            return "unavailable"
    text = _result_text(result)
    stripped = text.strip()
    parsed = None
    if stripped:
        try:
            parsed = json.loads(stripped)
        except ValueError:
            parsed = None
    shape = None
    if isinstance(parsed, dict):
        for key in ("results", "messages", "items", "rows"):
            if isinstance(parsed.get(key), list) and not parsed[key]:
                shape = "empty"
                break
        if shape is None and parsed.get("success") is False:
            shape = "error"
    elif parsed is not None and isinstance(parsed, (list, tuple)) and not parsed:
        shape = "empty"
    lower = stripped[:4096].lower()
    if not stripped or stripped in ("{}", "[]", "null") or shape == "empty":
        return "empty"
    if re.search(r"permission denied|not permitted|forbidden|not authorized|approval (?:denied|required)|"
                 r"\bdenied\b", lower):
        return "denied"
    if re.search(r"not available|unavailable|no such tool|not found in this session|cannot open|"
                 r"not installed|missing credential", lower):
        return "unavailable"
    if re.search(r"timed? out|timeout|deadline exceeded", lower):
        return "timeout"
    if re.search(r"no matches|no match|no results|nothing matched|found no|0 results", lower):
        return "no_match"
    if re.search(r"truncated|partial result|was omitted|incomplete output", lower):
        return "partial"
    if status_norm == "error" or shape == "error" or error_label:
        return "error"
    return "ok"


def _parse_session_ref(link) -> tuple[str | None, str | None]:
    if not isinstance(link, str) or not link:
        return None, None
    match = SESSION_LINK.match(link)
    if match:
        return match.group("profile") or None, match.group("session")
    if "/" in link and not link.startswith("@"):
        profile, _, session = link.partition("/")
        if profile and session:
            return profile, session
    return None, link


def session_search_sources(args, result, own_profile: str) -> dict:
    """Return classes, keyed provenance refs and sizes for session_search hits. Never content."""
    args = args if isinstance(args, dict) else {}
    raw_profile = args.get("profile")
    explicit_profile = raw_profile.strip() or None if isinstance(raw_profile, str) else None
    if isinstance(args.get("session_id"), str) and args["session_id"].startswith("@session:"):
        _, embedded = _parse_session_ref(args["session_id"])
        embedded_profile = args["session_id"][len("@session:"):].rpartition("/")[0]
        if embedded_profile and embedded_profile != args["session_id"]:
            explicit_profile = explicit_profile or embedded_profile
    data = None
    text = _result_text(result)
    try:
        parsed = json.loads(text) if text.strip() else None
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        data = parsed
    hits = []
    entries = []
    if data is not None:
        if isinstance(data.get("results"), list):
            entries = [entry for entry in data["results"] if isinstance(entry, dict)]
        if isinstance(data.get("session_id"), str):
            entries.append({"session_id": data.get("session_id"), "link": data.get("link"),
                            "source": (data.get("session_meta") or {}).get("source")
                            if isinstance(data.get("session_meta"), dict) else None})
    for entry in entries[:16]:
        profile, session_id = _parse_session_ref(entry.get("link")) if entry.get("link") else (None, None)
        if not session_id:
            raw_sid = entry.get("session_id")
            if isinstance(raw_sid, str) and raw_sid:
                profile, session_id = _parse_session_ref(raw_sid)
        if not session_id:
            continue
        profile = profile or explicit_profile or own_profile
        source = _label(entry.get("source"), default="", limit=40)
        content = entry.get("content")
        snippet = entry.get("snippet")
        chars = 0
        for value in (content, snippet):
            if isinstance(value, str):
                chars += len(value)
        if isinstance(entry.get("original_content_chars"), int):
            chars = max(chars, entry["original_content_chars"])
        if profile != own_profile:
            source_class = "cross_profile_session"
        elif source == "kanban":
            source_class = "task_execution"
        else:
            source_class = "personal_chat"
        hits.append({"profile": profile, "session": session_id, "source_class": source_class,
                     "chars": int(chars)})
    classes = sorted({hit["source_class"] for hit in hits if hit["source_class"] in TAINT_CLASSES})
    taints = [name for name in ("cross_profile_session", "personal_chat", "third_party", "corporate")
              if name in classes]
    return {"classes": taints, "hits": hits, "result_chars": len(text), "hit_count": len(hits)}


def goal_verdict_from(response) -> dict:
    """Parse the goal judge's verdict enum in memory. Reason and content are discarded."""
    content = ""
    if isinstance(response, dict):
        message = response.get("assistant_message")
        if isinstance(message, dict):
            content = message.get("content") if isinstance(message.get("content"), str) else ""
        elif isinstance(message, str):
            content = message
        elif isinstance(response.get("content"), str):
            content = response["content"]
    elif isinstance(response, str):
        content = response
    if not content.strip():
        return {"verdict": "unknown", "parse_ok": False}
    data = None
    start, end = content.find("{"), content.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(content[start:end + 1])
        except ValueError:
            data = None
    if not isinstance(data, dict):
        return {"verdict": "unknown", "parse_ok": False}
    raw = data.get("verdict")
    if isinstance(raw, str) and raw.strip().lower() in ("done", "blocked", "continue", "wait", "skipped"):
        return {"verdict": raw.strip().lower(), "parse_ok": True}
    if raw is None and "done" in data:
        done = data.get("done")
        if isinstance(done, str):
            done = done.strip().lower() in ("true", "yes", "1", "done")
        return {"verdict": "done" if bool(done) else "continue", "parse_ok": True}
    return {"verdict": "unknown", "parse_ok": True}


# -- collector ---------------------------------------------------------------------------------------

def _revision_from_plugin() -> str:
    try:
        text = (Path(__file__).with_name("plugin.yaml")).read_text(encoding="utf-8")
    except OSError:
        return "unknown"
    match = re.search(r'(?m)^version:\s*"?([0-9][A-Za-z0-9_.-]{0,30})"?\s*$', text)
    return match.group(1) if match else "unknown"


def _agent_revision(root: Path | None, env) -> str:
    for key in ("HERMES_AGENT_SHA", "HERMES_CODE_SHA"):
        value = env.get(key)
        if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{7,40}", value):
            return value
    if root is not None:
        try:
            data = json.loads((root / "gateway_state.json").read_text(encoding="utf-8"))
            value = data.get("code_sha") if isinstance(data, dict) else None
            if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{7,40}", value):
                return value
        except (OSError, ValueError):
            pass
    return "unknown"


@dataclass
class _Pending:
    kind: str
    observed_at: float
    data: dict


class ExperienceCapture:
    """Hook-facing capture: cheap submits to a bounded queue; a background thread builds and ingests."""

    def __init__(self, *, profile: str, store_path: Path, key_path: Path | None = None,
                 root: Path | None = None, boards=(), settings: dict | None = None, env=None,
                 store: ExperienceStore | None = None, fps: KeyedFingerprints | None = None,
                 clock=time.time, queue_size: int | None = None):
        settings = settings if isinstance(settings, dict) else {}
        self.profile = profile
        self.root = Path(root) if root is not None else Path(store_path).parent
        self.boards = frozenset(board for board in boards if isinstance(board, str) and BOARD.fullmatch(board))
        self.settings = settings
        self.env = os.environ if env is None else env
        self.clock = clock
        self.retention_days = self._setting_number("retention_days", RETENTION_DAYS, low=0, high=3650)
        self.max_bytes = int(self._setting_number("max_bytes", MAX_BYTES, low=1024, high=10**12))
        self.store = store or ExperienceStore(store_path, profile, max_bytes=self.max_bytes)
        self.fps = fps or KeyedFingerprints(key_path or Path(store_path).with_suffix(".key"))
        size = queue_size if queue_size is not None else int(
            self._setting_number("queue_size", DEFAULT_QUEUE_SIZE, low=1, high=8192))
        self.queue: queue.Queue = queue.Queue(maxsize=max(1, size))
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._run, name="hermes-bot-experience", daemon=True)
        self._lock = threading.Lock()
        self.counters = {"stored": 0, "deduped": 0, "rejected": 0, "dropped": 0, "failed": 0, "queued": 0}
        self._saturated = False
        self._seen_sessions: set[str] = set()
        self._revisions: dict | None = None
        self._writes = 0
        self.thread.start()

    def _setting_number(self, key, default, *, low, high):
        value = self.settings.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            return max(low, min(high, value))
        return default

    # -- counters -------------------------------------------------------------------------------

    def _count(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self.counters[name] += amount

    def health(self) -> dict:
        stored = self.store.health()
        with self._lock:
            counters = dict(self.counters)
            saturated = self._saturated
        report = {
            "profile": self.profile, "enabled": True, "saturated": bool(saturated or stored.get("saturated")),
            "queue_depth": self.queue.qsize(), "dropped": counters["dropped"],
            "failed": counters["failed"], "queued": counters["queued"],
            "stored": counters["stored"], "deduped": counters["deduped"], "rejected": counters["rejected"],
            "store": {key: stored.get(key) for key in
                      ("events", "bytes", "stored", "deduped", "rejected", "dropped", "failed",
                       "saturated", "error") if key in stored},
        }
        return report

    # -- submit path (hook thread; must stay cheap and never raise) -----------------------------

    def _submit(self, kind: str, data: dict) -> None:
        if self.closed.is_set():
            self._count("dropped")
            return
        item = _Pending(kind, self.clock(), data)
        try:
            self.queue.put_nowait(item)
        except queue.Full:
            with self._lock:
                self.counters["dropped"] += 1
                self._saturated = True
            return
        self._count("queued")

    def _run(self) -> None:
        while not self.closed.is_set() or not self.queue.empty():
            try:
                item = self.queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                events = self._build(item)
                for event in events:
                    result = self.store.ingest(event)
                    if result.status == "stored":
                        self._count("stored")
                    elif result.status == "duplicate":
                        self._count("deduped")
                    else:
                        self._count("rejected")
                self._writes += 1
                if self._writes % 64 == 0:
                    try:
                        self.store.prune(now=self.clock(), retention_days=self.retention_days,
                                         max_bytes=self.max_bytes)
                    except Exception as exc:  # noqa: BLE001
                        self._count("failed")
                        _log("experience prune failed", exc)
            except Exception as exc:  # noqa: BLE001
                self._count("failed")
                _log("experience capture failed", exc)
            finally:
                self.queue.task_done()

    def flush(self) -> None:
        self.queue.join()

    def close(self) -> None:
        self.closed.set()
        if threading.current_thread() is not self.thread:
            self.thread.join(timeout=2.0)
        with self._lock:
            counters = dict(self.counters)
            saturated = self._saturated
        self.store.persist_worker_counters(dropped=counters["dropped"], failed=counters["failed"],
                                           saturated=saturated)

    # -- worker context -------------------------------------------------------------------------

    def _board_db(self, board: str) -> Path | None:
        if not isinstance(board, str) or BOARD.fullmatch(board) is None:
            return None
        if board == "default":
            return self.root / "kanban.db"
        return self.root / "kanban" / "boards" / board / "kanban.db"

    def worker_ctx(self) -> dict | None:
        env = self.env
        board = env.get("HERMES_KANBAN_BOARD") or ""
        task = env.get("HERMES_KANBAN_TASK") or ""
        run = env.get("HERMES_KANBAN_RUN_ID") or ""
        if board not in self.boards or TASK_ID.fullmatch(task) is None or RUN_ID.fullmatch(run) is None:
            return None
        expected = self._board_db(board)
        pinned = env.get("HERMES_KANBAN_DB")
        if pinned and expected is not None:
            try:
                if Path(pinned).resolve() != expected.resolve():
                    return None
            except OSError:
                return None
        return {"board": board, "task": task, "run": run, "db": expected}

    def _read(self, db_path: Path | None, sql: str, args: tuple = ()) -> list[tuple]:
        if db_path is None or not db_path.exists():
            return []
        try:
            with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.02)) as db:
                until = time.monotonic() + 0.02
                db.set_progress_handler(lambda: time.monotonic() >= until, 1000)
                return db.execute(sql, args).fetchall()
        except sqlite3.Error:
            return []

    def _latest_event(self, db_path, task_id: str, kind: str, run_id=None):
        if run_id is not None and str(run_id).isdigit():
            rows = self._read(db_path, "SELECT id, created_at FROM task_events WHERE task_id=? AND kind=? "
                                       "AND run_id=? ORDER BY id DESC LIMIT 1", (task_id, kind, int(run_id)))
            if rows:
                return rows[0]
        rows = self._read(db_path, "SELECT id, created_at FROM task_events WHERE task_id=? AND kind=? "
                                   "ORDER BY id DESC LIMIT 1", (task_id, kind))
        return rows[0] if rows else (None, None)

    def _latest_body_edit(self, db_path, task_id: str):
        rows = self._read(db_path, "SELECT id, created_at, payload FROM task_events WHERE task_id=? "
                                   "AND kind='edited' ORDER BY id DESC LIMIT 20", (task_id,))
        for row_id, created_at, payload in rows:
            fields = None
            if isinstance(payload, str):
                try:
                    data = json.loads(payload)
                except ValueError:
                    data = None
                if isinstance(data, dict):
                    fields = data.get("fields")
            if isinstance(fields, list) and "body" in fields:
                return row_id, _epoch(created_at)
        return None, None

    def _task_body(self, db_path, task_id: str):
        rows = self._read(db_path, "SELECT body FROM tasks WHERE id=? LIMIT 1", (task_id,))
        if not rows:
            return None, False
        body = rows[0][0]
        return body if isinstance(body, str) else "", True

    def _block_kind(self, db_path, task_id: str):
        rows = self._read(db_path, "SELECT block_kind FROM tasks WHERE id=? LIMIT 1", (task_id,))
        if not rows:
            return None
        return _label(rows[0][0], default="unknown", limit=40) if rows[0][0] else None

    def _revision_refs(self) -> dict:
        if self._revisions is None:
            fingerprint = self.fps.fp("config", json.dumps(
                {"boards": sorted(self.boards), "retention_days": self.retention_days,
                 "max_bytes": self.max_bytes}, sort_keys=True, separators=(",", ":")))
            self._revisions = {"agent_revision": _agent_revision(self.root, self.env),
                               "harness_version": _revision_from_plugin(), "config_fp": fingerprint}
        return dict(self._revisions)

    def _event(self, item: _Pending, event_type: str, *, source: str, ref: str, source_class="task_execution",
               ctx: dict | None = None, occurred_at=None, session_ref=None, turn_ref=None, tool_call_ref=None,
               metadata=None, evidence_refs=None, related=None, parent=None, permissions=None,
               derived=None) -> dict:
        ctx = ctx or {}
        return make_event(
            event_type, source=source, source_event_ref=ref, profile_ref=self.profile,
            source_class=source_class, observed_at=item.observed_at, occurred_at=occurred_at,
            board_ref=ctx.get("board"), task_ref=ctx.get("task"), run_ref=ctx.get("run"),
            session_ref=session_ref, turn_ref=turn_ref, tool_call_ref=tool_call_ref,
            parent_event_ref=parent, related_event_refs=related, revision_refs=self._revision_refs(),
            evidence_refs=evidence_refs, permissions=permissions, metadata=metadata, derived_from_classes=derived)

    def _ref(self, ctx: dict, *parts) -> str:
        pieces = [ctx.get("board", ""), ctx.get("task", ""), ctx.get("run", "")]
        pieces.extend(str(part) for part in parts)
        return ":".join(piece for piece in pieces if piece != "")[:400]

    # -- hook-facing methods --------------------------------------------------------------------

    def turn(self, *, session_id="", turn_id="", contribution=None, **kwargs) -> None:
        try:
            ctx = self.worker_ctx()
            if ctx is None or not isinstance(session_id, str) or not session_id \
                    or SAFE_LABEL.fullmatch(session_id) is None:
                return
            with self._lock:
                seen_key = f"{ctx['board']}:{ctx['task']}:{ctx['run']}:{session_id}"
                first = seen_key not in self._seen_sessions
                if first:
                    if len(self._seen_sessions) > 4096:
                        self._seen_sessions.clear()
                    self._seen_sessions.add(seen_key)
            text = contribution if isinstance(contribution, str) and contribution else None
            if not first and text is None:
                return
            self._submit("turn", {"ctx": ctx, "session_id": session_id, "turn_id": str(turn_id or ""),
                                  "first": first, "contribution": text})
        except Exception as exc:  # noqa: BLE001
            self._count("failed")
            _log("experience turn hook failed", exc)

    def tool(self, *, tool_name="", args=None, result=None, session_id="", turn_id="", tool_call_id="",
             status="", duration_ms=None, error_type="", **kwargs) -> None:
        try:
            ctx = self.worker_ctx()
            if ctx is None or not isinstance(tool_name, str) or not tool_call_id \
                    or not isinstance(session_id, str):
                return
            self._submit("tool", {"ctx": ctx, "tool_name": tool_name, "args": args, "result": result,
                                  "session_id": session_id, "turn_id": str(turn_id or ""),
                                  "tool_call_id": str(tool_call_id), "status": str(status or ""),
                                  "duration_ms": duration_ms, "error_type": str(error_type or "")})
        except Exception as exc:  # noqa: BLE001
            self._count("failed")
            _log("experience tool hook failed", exc)

    def tool_transformed(self, *, tool_name="", result=None, replacement=None, session_id="", turn_id="",
                         tool_call_id="", **kwargs) -> None:
        try:
            ctx = self.worker_ctx()
            if ctx is None or not tool_call_id or not isinstance(session_id, str):
                return
            self._submit("transform", {"ctx": ctx, "tool_name": tool_name, "result": result,
                                       "replacement": replacement, "session_id": session_id,
                                       "turn_id": str(turn_id or ""), "tool_call_id": str(tool_call_id)})
        except Exception as exc:  # noqa: BLE001
            self._count("failed")
            _log("experience transform hook failed", exc)

    def compaction(self, *, session_id="", old_session_id="", kind="", reason="", before_tokens=None,
                   after_tokens=None, messages_removed=None, **kwargs) -> None:
        try:
            ctx = self.worker_ctx()
            if ctx is None or not session_id:
                return
            self._submit("compaction", {"ctx": ctx, "session_id": str(session_id),
                                        "old_session_id": str(old_session_id or ""), "kind": kind,
                                        "reason": reason, "before_tokens": before_tokens,
                                        "after_tokens": after_tokens, "messages_removed": messages_removed})
        except Exception as exc:  # noqa: BLE001
            self._count("failed")
            _log("experience compaction hook failed", exc)

    def rule(self, rule="", provenance="", session_id="", turn_id="", tool_call_id="", **kwargs) -> None:
        try:
            ctx = self.worker_ctx()
            if ctx is None:
                return
            self._submit("rule", {"ctx": ctx, "rule": str(rule), "provenance": str(provenance),
                                  "session_id": str(session_id or ""), "turn_id": str(turn_id or ""),
                                  "tool_call_id": str(tool_call_id or "")})
        except Exception as exc:  # noqa: BLE001
            self._count("failed")
            _log("experience rule hook failed", exc)

    def api_call(self, *, session_id="", turn_id="", api_request_id="", usage=None, context_length=None,
                 message_count=None, finish_reason=None, api_duration=None, started_at=None, provider="",
                 model="", api_call_count=None, assistant_content_chars=None, assistant_tool_call_count=None,
                 **kwargs) -> None:
        try:
            ctx = self.worker_ctx()
            if ctx is None or not isinstance(api_request_id, str) or not api_request_id or not session_id:
                return
            self._submit("api", {"ctx": ctx, "session_id": str(session_id), "turn_id": str(turn_id or ""),
                                 "api_request_id": api_request_id, "usage": usage,
                                 "context_length": context_length, "message_count": message_count,
                                 "finish_reason": finish_reason, "api_duration": api_duration,
                                 "started_at": started_at, "provider": provider, "model": model,
                                 "api_call_count": api_call_count,
                                 "assistant_content_chars": assistant_content_chars,
                                 "assistant_tool_call_count": assistant_tool_call_count})
        except Exception as exc:  # noqa: BLE001
            self._count("failed")
            _log("experience api hook failed", exc)

    def aux_call(self, *, aux_task="", session_id="", turn_id="", api_request_id="", response=None, usage=None,
                 model="", provider="", retry_count=None, api_call_count=None, **kwargs) -> None:
        try:
            if aux_task != "goal_judge":
                return
            ctx = self.worker_ctx()
            if ctx is None or not isinstance(api_request_id, str) or not api_request_id:
                return
            self._submit("aux", {"ctx": ctx, "session_id": str(session_id or ""), "turn_id": str(turn_id or ""),
                                 "api_request_id": api_request_id, "response": response, "usage": usage,
                                 "model": model, "provider": provider, "retry_count": retry_count,
                                 "api_call_count": api_call_count})
        except Exception as exc:  # noqa: BLE001
            self._count("failed")
            _log("experience auxiliary hook failed", exc)

    def approval_response(self, *, choice="", decided_by="", surface="", pattern_key="", request_id="",
                          session_id="", turn_id="", tool_call_id="", **kwargs) -> None:
        try:
            ctx = self.worker_ctx()
            if ctx is None:
                return
            self._submit("approval", {"ctx": ctx, "choice": choice, "decided_by": decided_by,
                                      "surface": surface, "pattern_key": pattern_key, "request_id": request_id,
                                      "session_id": str(session_id or ""), "turn_id": str(turn_id or ""),
                                      "tool_call_id": str(tool_call_id or "")})
        except Exception as exc:  # noqa: BLE001
            self._count("failed")
            _log("experience approval hook failed", exc)

    def task_updated(self, *, task_id="", board="", assignee="", run_id=None, changed_fields=None,
                     **kwargs) -> None:
        try:
            if board not in self.boards or TASK_ID.fullmatch(str(task_id)) is None:
                return
            fields = [_label(field, default="", limit=40) for field in (changed_fields or [])]
            fields = sorted({field for field in fields if field})
            self._submit("task_updated", {"board": board, "task_id": str(task_id), "run_id": run_id,
                                          "changed_fields": fields})
        except Exception as exc:  # noqa: BLE001
            self._count("failed")
            _log("experience task update hook failed", exc)

    def task_completed(self, *, task_id="", board="", run_id=None, summary="", **kwargs) -> None:
        try:
            if board not in self.boards or TASK_ID.fullmatch(str(task_id)) is None:
                return
            chars = len(summary) if isinstance(summary, str) else 0
            self._submit("task_completed", {"board": board, "task_id": str(task_id), "run_id": run_id,
                                            "summary_chars": chars})
        except Exception as exc:  # noqa: BLE001
            self._count("failed")
            _log("experience completion hook failed", exc)

    def task_blocked(self, *, task_id="", board="", run_id=None, reason="", **kwargs) -> None:
        try:
            if board not in self.boards or TASK_ID.fullmatch(str(task_id)) is None:
                return
            text = reason if isinstance(reason, str) else ""
            reason_class = next((label for prefix, label in GOAL_STOP_PREFIXES.items()
                                 if text.startswith(prefix)), "other")
            self._submit("task_blocked", {"board": board, "task_id": str(task_id), "run_id": run_id,
                                          "reason_class": reason_class})
        except Exception as exc:  # noqa: BLE001
            self._count("failed")
            _log("experience block hook failed", exc)

    # -- build (writer thread) ------------------------------------------------------------------

    def _build(self, item: _Pending) -> list[dict]:
        builder = getattr(self, f"_build_{item.kind}", None)
        if builder is None:
            return []
        return builder(item)

    def _build_turn(self, item: _Pending) -> list[dict]:
        data = item.data
        ctx, session_id, turn_id = data["ctx"], data["session_id"], data["turn_id"]
        events = []
        if data["first"]:
            db_path = ctx.get("db")
            rows = self._read(db_path, "SELECT id, created_at, payload FROM task_events WHERE task_id=? "
                                       "AND run_id=? AND kind='owner_admitted' ORDER BY id DESC LIMIT 1",
                              (ctx["task"], int(ctx["run"]))) if db_path is not None else []
            if rows and isinstance(rows[0][2], str):
                try:
                    payload = json.loads(rows[0][2])
                except ValueError:
                    payload = None
                recovered = None
                if isinstance(payload, dict):
                    bound_session = payload.get("session_id")
                    if isinstance(bound_session, str) and SAFE_LABEL.fullmatch(bound_session):
                        recovered = bound_session
                if recovered is not None:
                    session_id = recovered
                    events.append(self._event(
                        item, "run.bound", source="task_events.owner_admitted",
                        ref=f"task_events:{rows[0][0]}", ctx=ctx, occurred_at=_epoch(rows[0][1]),
                        session_ref=session_id, metadata={"pair": "run_session",
                                                          "request_present": bool(
                                                              isinstance(payload, dict) and payload.get("request_id"))}))
                else:
                    events.append(self._event(
                        item, "run.bound", source="worker.env", ref=self._ref(ctx, "run_bound", session_id),
                        ctx=ctx, session_ref=session_id,
                        metadata={"pair": "run_session", "request_state": "unknown"}))
            else:
                events.append(self._event(
                    item, "run.bound", source="worker.env", ref=self._ref(ctx, "run_bound", session_id),
                    ctx=ctx, session_ref=session_id, metadata={"pair": "run_session", "request_state": "unknown"}))
            body, present = self._task_body(ctx.get("db"), ctx["task"])
            if present:
                body_fp = self.fps.fp("task_body", body)
                latest = self._latest_body_edit(ctx.get("db"), ctx["task"])
                ref = f"task_events:{latest[0]}" if latest[0] is not None else f"task_body:{body_fp[:16]}"
                events.append(self._event(
                    item, "task.body.revision", source="tasks.body", ref=ref, ctx=ctx,
                    occurred_at=latest[1], metadata={"body_chars": len(body), "body_fp": body_fp,
                                                     "origin": "worker_start"}))
        if data["contribution"] is not None:
            text = data["contribution"]
            events.append(self._event(
                item, "context.injected", source="pre_llm_call",
                ref=self._ref(ctx, session_id, turn_id, "pre_llm_call", "turn-view"), ctx=ctx,
                session_ref=session_id, turn_ref=turn_id or None,
                metadata={"source_id": "hermes-bot-harness:turn-view", "chars": len(text),
                          "fp": self.fps.fp("injected_context", text)}))
        return events

    def _build_tool(self, item: _Pending) -> list[dict]:
        data = item.data
        ctx, session_id, turn_id, tool_call_id = (data["ctx"], data["session_id"], data["turn_id"],
                                                  data["tool_call_id"])
        result_text = _result_text(data["result"])
        args_fp = self.fps.fp("tool_args", json.dumps(sanitized_args(data["args"]), sort_keys=True,
                                                      separators=(",", ":"), ensure_ascii=False, default=str))
        result_fp = self.fps.fp("tool_result", result_text)
        duration = _count(data.get("duration_ms"))
        metadata = {
            "tool": _label(data["tool_name"], default="unknown", limit=64),
            "side_effect": _label(_side_effect(data["tool_name"]), default="unknown", limit=24),
            "status": _label(data.get("status"), default="unknown", limit=24),
            "result_class": classify_result(data["tool_name"], data["result"], data.get("status") or "",
                                            data.get("error_type") or ""),
            "result_chars": min(len(result_text), 10**9),
            "result_fp": result_fp, "args_fp": args_fp,
        }
        if duration is not None:
            metadata["duration_ms"] = min(duration, 86400000)
        error_type = _label(data.get("error_type"), default="", limit=60)
        if error_type:
            metadata["error_type"] = error_type
        events = [self._event(
            item, "tool.observed", source="post_tool_call",
            ref=self._ref(ctx, session_id, turn_id, tool_call_id, "post_tool_call"), ctx=ctx,
            session_ref=session_id, turn_ref=turn_id or None, tool_call_ref=tool_call_id,
            metadata=metadata)]
        if data["tool_name"] == "session_search":
            sources = session_search_sources(data["args"], data["result"], self.profile)
            if sources["classes"]:
                tool_call_fp = self.fps.fp("source_tool_call", session_id, turn_id, tool_call_id)
                refs = []
                for hit in sources["hits"][:16]:
                    if hit["source_class"] not in TAINT_CLASSES:
                        continue
                    refs.append({
                        "class": hit["source_class"],
                        "profile_fp": self.fps.fp("source_profile", hit["profile"]),
                        "session_fp": self.fps.fp("source_session", hit["profile"], hit["session"]),
                        "tool_call_fp": tool_call_fp,
                        "chars": min(hit["chars"], 10**9),
                    })
                primary = "cross_profile_session" if "cross_profile_session" in sources["classes"] \
                    else sources["classes"][0]
                denied = {"capture": "allowed", "evaluation": "denied", "training_capability": "denied",
                          "training_personal": "denied", "export": "denied"}
                events.append(self._event(
                    item, "source.used", source="post_tool_call:session_search",
                    ref=self._ref(ctx, session_id, turn_id, tool_call_id, "source.used"), ctx=ctx,
                    source_class=primary, session_ref=session_id, turn_ref=turn_id or None,
                    tool_call_ref=tool_call_id, permissions=denied, derived=sources["classes"],
                    metadata={"method": "session_search", "classes": sources["classes"],
                              "hit_count": min(sources["hit_count"], 10**6),
                              "result_chars": min(sources["result_chars"], 10**9), "hits": refs}))
        return events

    def _build_transform(self, item: _Pending) -> list[dict]:
        data = item.data
        ctx, session_id = data["ctx"], data["session_id"]
        turn_id, tool_call_id = data["turn_id"], data["tool_call_id"]
        before = _result_text(data["result"])
        replacement = data.get("replacement")
        if isinstance(replacement, str):
            changed = replacement != data["result"] if isinstance(data["result"], str) else True
            after_chars = len(replacement)
            after_fp = self.fps.fp("tool_result_after", replacement)
        else:
            changed, after_chars, after_fp = None, None, None
        metadata = {"before_chars": min(len(before), 10**9), "changed": changed}
        if after_chars is not None:
            metadata["after_chars"] = min(after_chars, 10**9)
            metadata["after_fp"] = after_fp
        return [self._event(
            item, "tool.result.transformed", source="transform_tool_result",
            ref=self._ref(ctx, session_id, turn_id, tool_call_id, "transform_tool_result"), ctx=ctx,
            session_ref=session_id, turn_ref=turn_id or None, tool_call_ref=tool_call_id,
            metadata=metadata)]

    def _build_compaction(self, item: _Pending) -> list[dict]:
        data = item.data
        ctx, session_id = data["ctx"], data["session_id"]
        kind = _label(data.get("kind"), default="unknown", limit=40)
        reason = _label(data.get("reason"), default="unknown", limit=40)
        before, after = _count(data.get("before_tokens")), _count(data.get("after_tokens"))
        removed = _count(data.get("messages_removed"))
        old_session = _label(data.get("old_session_id"), default="", limit=200)
        metadata = {"kind": kind, "reason": reason}
        for key, value in (("before_tokens", before), ("after_tokens", after), ("messages_removed", removed)):
            if value is not None:
                metadata[key] = value
        if old_session:
            metadata["previous_session"] = old_session
        return [self._event(
            item, "context.compaction", source="post_compaction",
            ref=self._ref(ctx, session_id, old_session or "-", kind, str(before), str(after), str(removed)),
            ctx=ctx, session_ref=session_id, metadata=metadata)]

    def _build_rule(self, item: _Pending) -> list[dict]:
        data = item.data
        ctx = data["ctx"]
        parts = data["provenance"].split(":", 2)
        if len(parts) != 3:
            return []
        rule, mode, verdict = (_label(part, default="unknown", limit=60) for part in parts)
        if mode not in ("shadow", "enforce"):
            return []
        event_type = "intervention.enforce" if mode == "enforce" else "intervention.shadow"
        return [self._event(
            item, event_type, source="rules",
            ref=self._ref(ctx, data["session_id"], data["turn_id"], data["tool_call_id"], rule, mode, verdict),
            ctx=ctx, session_ref=data["session_id"] or None, turn_ref=data["turn_id"] or None,
            tool_call_ref=data["tool_call_id"] or None,
            metadata={"rule": rule, "mode": mode, "verdict": verdict, "applied": mode == "enforce"})]

    def _build_api(self, item: _Pending) -> list[dict]:
        data = item.data
        ctx = data["ctx"]
        usage = {}
        if isinstance(data.get("usage"), dict):
            for key, value in list(data["usage"].items())[:30]:
                count = _count(value) if type(value) is int else None
                if isinstance(key, str) and META_KEY.fullmatch(key) and count is not None:
                    usage[key] = count
        metadata = {"provider": _label(data.get("provider"), limit=60),
                    "model": _label(data.get("model"), limit=80), "usage": usage}
        for key in ("context_length", "message_count", "api_call_count", "assistant_content_chars",
                    "assistant_tool_call_count"):
            value = _count(data.get(key))
            if value is not None:
                metadata[key] = value
        duration = _number(data.get("api_duration"), low=0, high=10**9)
        if duration is not None:
            metadata["api_duration"] = duration
        finish = _label(data.get("finish_reason"), default="", limit=40)
        if finish:
            metadata["finish_reason"] = finish
        started = _number(data.get("started_at"), low=0, high=10**11)
        attempt = _count(data.get("api_call_count"))
        suffix = str(attempt) if attempt is not None else "0"
        return [self._event(
            item, "llm.call", source="post_api_request",
            ref=self._ref(ctx, data["session_id"], data["turn_id"], data["api_request_id"], suffix), ctx=ctx,
            occurred_at=started, session_ref=data["session_id"], turn_ref=data["turn_id"] or None,
            metadata=metadata)]

    def _build_aux(self, item: _Pending) -> list[dict]:
        data = item.data
        ctx = data["ctx"]
        parsed = goal_verdict_from(data.get("response"))
        usage = {}
        if isinstance(data.get("usage"), dict):
            for key, value in list(data["usage"].items())[:20]:
                count = _count(value) if type(value) is int else None
                if isinstance(key, str) and META_KEY.fullmatch(key) and count is not None:
                    usage[key] = count
        retry = _count(data.get("retry_count"))
        attempt = _count(data.get("api_call_count"))
        if attempt is None and retry is not None:
            attempt = retry + 1
        metadata = {"verdict": parsed["verdict"], "parse_ok": parsed["parse_ok"], "turns_used": None,
                    "turns_used_state": "unknown", "model": _label(data.get("model"), limit=80),
                    "usage": usage}
        if retry is not None:
            metadata["retry_count"] = min(retry, 10**6)
        if attempt is not None:
            metadata["attempt"] = min(attempt, 10**6)
        return [self._event(
            item, "goal.verdict", source="post_auxiliary_call.goal_judge",
            ref=self._ref(ctx, "aux", data["api_request_id"], str(attempt if attempt is not None else 0)), ctx=ctx,
            session_ref=data["session_id"] or None, turn_ref=data["turn_id"] or None,
            metadata=metadata)]

    def _build_approval(self, item: _Pending) -> list[dict]:
        data = item.data
        ctx = data["ctx"]
        choice = _label(data.get("choice"), default="unknown", limit=40)
        pattern = data.get("pattern_key")
        pattern_fp = self.fps.fp("approval_pattern", str(pattern)) if isinstance(pattern, str) and pattern \
            else "none"
        request_fp = self.fps.fp("approval_request", str(data["request_id"])) \
            if isinstance(data.get("request_id"), str) and data["request_id"] else "none"
        ref = self._ref(ctx, data["session_id"], data["turn_id"], data["tool_call_id"],
                        data.get("request_id") or pattern_fp, choice)
        metadata = {"choice": choice,
                    "decided_by": _label(data.get("decided_by"), default="unknown", limit=40),
                    "surface": _label(data.get("surface"), default="unknown", limit=60),
                    "pattern_fp": pattern_fp, "request_fp": request_fp, "inferred": False}
        return [self._event(
            item, "decision.approval", source="post_approval_response", ref=ref, ctx=ctx,
            session_ref=data["session_id"] or None, turn_ref=data["turn_id"] or None,
            tool_call_ref=data["tool_call_id"] or None, metadata=metadata)]

    def _build_task_updated(self, item: _Pending) -> list[dict]:
        data = item.data
        ctx = {"board": data["board"], "task": data["task_id"],
               "run": str(data["run_id"]) if data.get("run_id") is not None else None}
        if "body" not in data.get("changed_fields", []):
            return []
        db_path = self._board_db(data["board"])
        body, present = self._task_body(db_path, data["task_id"])
        if not present:
            return []
        body_fp = self.fps.fp("task_body", body)
        latest = self._latest_body_edit(db_path, data["task_id"])
        ref = f"task_events:{latest[0]}" if latest[0] is not None else f"task_body:{body_fp[:16]}"
        return [self._event(
            item, "task.body.revision", source="on_kanban_task_updated", ref=ref, ctx=ctx,
            occurred_at=latest[1], metadata={"body_chars": len(body), "body_fp": body_fp,
                                             "changed_fields": data.get("changed_fields", []),
                                             "origin": "task_update"})]

    def _build_task_completed(self, item: _Pending) -> list[dict]:
        data = item.data
        ctx = {"board": data["board"], "task": data["task_id"],
               "run": str(data["run_id"]) if data.get("run_id") is not None else None}
        db_path = self._board_db(data["board"])
        latest = self._latest_event(db_path, data["task_id"], "completed", data.get("run_id"))
        ref = f"task_events:{latest[0]}" if latest[0] is not None else \
            self._ref(ctx, "completed", data.get("run_id") or "-")
        return [self._event(
            item, "verification", source="kanban_task_completed", ref=ref, ctx=ctx,
            occurred_at=_epoch(latest[1]), evidence_refs=[],
            metadata={"kind": "self_report", "verifier_class": "worker", "evidence": "unknown",
                      "summary_chars": min(int(data.get("summary_chars") or 0), 10**9)})]

    def _build_task_blocked(self, item: _Pending) -> list[dict]:
        data = item.data
        ctx = {"board": data["board"], "task": data["task_id"],
               "run": str(data["run_id"]) if data.get("run_id") is not None else None}
        db_path = self._board_db(data["board"])
        latest = self._latest_event(db_path, data["task_id"], "blocked", data.get("run_id"))
        ref = f"task_events:{latest[0]}" if latest[0] is not None else \
            self._ref(ctx, "blocked", data.get("run_id") or "-")
        metadata = {"reason_class": _label(data.get("reason_class"), default="other", limit=40)}
        block_kind = self._block_kind(db_path, data["task_id"])
        if block_kind:
            metadata["block_kind"] = block_kind
        return [self._event(
            item, "task.blocked", source="kanban_task_blocked", ref=ref, ctx=ctx,
            occurred_at=_epoch(latest[1]), metadata=metadata)]


def _log(message: str, exc: BaseException) -> None:
    import logging

    logging.getLogger("hermes_bot_harness.experience").warning("%s: %s", message, type(exc).__name__)


def _side_effect(tool: str) -> str:
    if tool in {"terminal", "process_manage", "process", "execute_code"}:
        return "exec"
    if tool in {"delegate_task", "delegate_join"}:
        return "delegate"
    if tool in {"read_file", "search_files", "session_search", "kanban_list", "kanban_show",
                "mem0_search", "mem0_profile", "vault_read", "vault_search"}:
        return "read"
    if tool in {"write_file", "patch", "memory", "todo", "todo_write", "skill_manage", "vault_write",
                "mem0_add"} or tool.startswith("kanban_"):
        return "write"
    if tool in {"web_search", "web_extract", "send_message", "call_owner"} or tool.startswith("browser_"):
        return "network"
    return "unknown"


# -- CLI ---------------------------------------------------------------------------------------------

def _main_store(args) -> ExperienceStore:
    profile = getattr(args, "profile", None) or Path(args.store).parent.name
    if getattr(args, "profile", None) and args.profile != Path(args.store).parent.name:
        raise SystemExit("profile does not match the store path")
    return ExperienceStore(Path(args.store), profile)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    health = sub.add_parser("health")
    health.add_argument("--store", required=True)
    prune = sub.add_parser("prune")
    prune.add_argument("--store", required=True)
    prune.add_argument("--profile")
    prune.add_argument("--retention-days", type=float, default=RETENTION_DAYS)
    prune.add_argument("--max-bytes", type=int, default=MAX_BYTES)
    delete = sub.add_parser("delete")
    delete.add_argument("--store", required=True)
    delete.add_argument("--profile")
    delete.add_argument("--task")
    delete.add_argument("--run")
    delete.add_argument("--board")
    delete.add_argument("--before", type=float)
    args = parser.parse_args(argv)
    store = _main_store(args)
    if args.command == "health":
        print(json.dumps(store.health(), indent=2, sort_keys=True))
        return 0
    if args.command == "prune":
        print(json.dumps(store.prune(retention_days=args.retention_days, max_bytes=args.max_bytes),
                         indent=2, sort_keys=True))
        return 0
    removed = store.delete_events(task_ref=args.task, run_ref=args.run, board_ref=args.board,
                                  before=args.before)
    print(json.dumps({"deleted": removed, **store.health()}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
