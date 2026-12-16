"""Recovery ledger: one harness-owned store for stopped-card budgets, cursors and evidence.

PR 2b (docs/neo-autonomy.md v5.3 §3, docs/board.md §4.1). The ledger never writes a card's
status; the Board stays authoritative. Rows are keyed by Board and native ``tasks.id`` and are
reconciled from ``task_events`` whenever the two disagree. Budget authority lives here and
nowhere else (experience capture is passive evidence).
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

SCHEMA_VERSION = 1
HARNESS_VERSION = "0.7.0"
RECOVERY_MARKER = "recovery-supervisor"
RECOVERY_PREFIX = "recovery:"
DECISION_PREFIX = "decision:"
RULE_SOURCE = f"rule:recovery.error-class@{HARNESS_VERSION}"
GOAL_SOURCE = f"rule:recovery.goal-stop-prefix@{HARNESS_VERSION}+contract"
STEP_TAGS = ("unassisted", "native_retry", "harness_intervention", "recovery", "human")
FAILED_RECOVERY_OUTCOMES = ("failed", "exhausted", "unverified", "archived", "missing")

BOARD_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
PROFILE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
GOAL_STOPS = {
    "Goal-mode judge ruled the goal unachievable:": "judge-blocked",
    "Goal-mode worker's output looked complete but it never called kanban_complete": "not-finalized",
    "Goal-mode worker exhausted its turn budget": "budget-exhausted",
}

DEFAULT_ATTEMPTS_PER_CLASS = 3
DEFAULT_TOTAL_ATTEMPTS = 6  # proposal; Goku sets the number in recovery.total_attempts
DEFAULT_GOAL_MAX_TURNS = 6


def goal_stop_label(reason: Any) -> str | None:
    if not isinstance(reason, str):
        return None
    return next((label for prefix, label in GOAL_STOPS.items() if reason.startswith(prefix)), None)


@dataclass(frozen=True)
class RecoveryPolicy:
    enabled: bool = False
    profile: str = "hermesbot"
    boards: tuple[str, ...] = ("default",)
    worker: str = "hermesbot"
    approved_classes: frozenset[str] = frozenset()
    attempts_per_class: int = DEFAULT_ATTEMPTS_PER_CLASS
    total_attempts: int = DEFAULT_TOTAL_ATTEMPTS
    goal_max_turns: int = DEFAULT_GOAL_MAX_TURNS
    contract_test_passed: bool = False
    triage_enabled: bool = True

    @property
    def board(self) -> str:
        return self.boards[0]


def _positive_int(value: Any, default: int, maximum: int = 100) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return default
    return min(value, maximum)


def policy_from_settings(get_config: Callable[[str, Any], Any], profile: str = "hermesbot") -> RecoveryPolicy:
    raw = get_config("recovery", {})
    if not isinstance(raw, dict):
        raw = {}
    board = raw.get("board") or get_config("kanban_board", "default") or "default"
    boards = raw.get("boards")
    if not isinstance(boards, list) or not boards:
        boards = [board]
    boards = tuple(str(item) for item in boards if isinstance(item, str) and BOARD_RE.fullmatch(item))
    if not boards:
        boards = ("default",)
    worker = raw.get("worker")
    if not isinstance(worker, str) or not PROFILE_RE.fullmatch(worker):
        worker = profile
    approved = raw.get("approved_classes", [])
    if not isinstance(approved, list):
        approved = []
    approved_classes = frozenset(
        item.strip() for item in approved
        if isinstance(item, str) and 0 < len(item.strip()) <= 80 and "\n" not in item
    )
    return RecoveryPolicy(
        enabled=raw.get("enabled") is True,
        profile=profile,
        boards=boards,
        worker=worker,
        approved_classes=approved_classes,
        attempts_per_class=_positive_int(raw.get("attempts_per_class"), DEFAULT_ATTEMPTS_PER_CLASS),
        total_attempts=_positive_int(raw.get("total_attempts"), DEFAULT_TOTAL_ATTEMPTS),
        goal_max_turns=_positive_int(raw.get("goal_max_turns"), DEFAULT_GOAL_MAX_TURNS, maximum=20),
        contract_test_passed=raw.get("contract_test_passed") is True,
        triage_enabled=raw.get("triage_enabled", True) is True,
    )


def _schema() -> tuple[str, ...]:
    return (
        """CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS cards (
            board TEXT NOT NULL, task_id TEXT NOT NULL,
            epoch INTEGER NOT NULL DEFAULT 1,
            last_completed_event_id INTEGER NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL,
            PRIMARY KEY (board, task_id))""",
        """CREATE TABLE IF NOT EXISTS evidence (
            board TEXT NOT NULL, task_id TEXT NOT NULL,
            kind TEXT NOT NULL, ref TEXT NOT NULL,
            run_id INTEGER, outcome TEXT, exit_kind TEXT, exit_code INTEGER,
            reason_class TEXT, payload TEXT, recorded_at REAL NOT NULL,
            PRIMARY KEY (board, task_id, kind, ref))""",
        """CREATE TABLE IF NOT EXISTS classifications (
            board TEXT NOT NULL, block_event_id INTEGER NOT NULL,
            task_id TEXT NOT NULL, trigger_kind TEXT NOT NULL, trigger_event_id INTEGER,
            run_id INTEGER, failure_class TEXT, class_source TEXT,
            decision TEXT, recorded_at REAL NOT NULL,
            PRIMARY KEY (board, block_event_id))""",
        """CREATE TABLE IF NOT EXISTS recoveries (
            board TEXT NOT NULL, block_event_id INTEGER NOT NULL,
            recovery_task_id TEXT NOT NULL,
            original_task_id TEXT NOT NULL,
            original_run_id INTEGER,
            trigger_kind TEXT NOT NULL, trigger_event_id INTEGER,
            failure_class TEXT, class_source TEXT,
            epoch INTEGER NOT NULL,
            probe TEXT, intervention TEXT, verification_evidence TEXT,
            completion_event_id INTEGER,
            outcome TEXT, outcome_reason TEXT,
            unblocked INTEGER NOT NULL DEFAULT 0,
            decision_task_id TEXT,
            created_at REAL NOT NULL, finished_at REAL,
            PRIMARY KEY (board, block_event_id),
            UNIQUE (board, recovery_task_id))""",
        """CREATE TABLE IF NOT EXISTS attempts (
            attempt_id TEXT PRIMARY KEY,
            board TEXT NOT NULL, original_task_id TEXT NOT NULL,
            epoch INTEGER NOT NULL,
            error_class TEXT, class_source TEXT,
            step_tag TEXT NOT NULL,
            recovery_task_id TEXT, recovery_block_event_id INTEGER,
            run_id INTEGER, turn_key TEXT, operation_id TEXT UNIQUE,
            probe TEXT, intervention TEXT,
            outcome TEXT, verification TEXT, verification_evidence TEXT,
            rule_id TEXT, rule_revision TEXT, rule_mode TEXT, applied INTEGER,
            refs TEXT, created_at REAL NOT NULL, ended_at REAL)""",
        """CREATE UNIQUE INDEX IF NOT EXISTS attempts_turn_uq
            ON attempts (recovery_task_id, run_id, turn_key)
            WHERE step_tag = 'recovery' AND turn_key IS NOT NULL""",
        """CREATE TABLE IF NOT EXISTS decisions (
            board TEXT NOT NULL, original_task_id TEXT NOT NULL,
            event_id INTEGER NOT NULL,
            block_event_id INTEGER, trigger_kind TEXT NOT NULL, trigger_event_id INTEGER,
            failure_class TEXT, class_source TEXT,
            decision_task_id TEXT NOT NULL, new_card INTEGER NOT NULL DEFAULT 0,
            superseded INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            PRIMARY KEY (board, original_task_id, event_id))""",
        """CREATE TABLE IF NOT EXISTS cursors (
            board TEXT NOT NULL, stream TEXT NOT NULL,
            last_event_id INTEGER NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL,
            PRIMARY KEY (board, stream))""",
        """CREATE TABLE IF NOT EXISTS triage (
            board TEXT NOT NULL, task_id TEXT NOT NULL, event_id INTEGER NOT NULL,
            outcome TEXT, reason TEXT, created_at REAL NOT NULL,
            PRIMARY KEY (board, task_id, event_id))""",
    )


def _row(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


class RecoveryLedger:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._ready = False
        self._ready_lock = None  # imports-free; sqlite's file lock serialises DDL anyway

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        conn = sqlite3.connect(self.path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _read(self):
        self.initialize()
        with self._connect() as conn:
            yield conn

    @contextmanager
    def _write(self):
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.rollback()
                raise
            else:
                conn.commit()

    def initialize(self) -> None:
        if self._ready:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._write() as conn:
            for statement in _schema():
                conn.execute(statement)
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
        try:
            self.path.chmod(0o600)
        except OSError:
            pass
        self._ready = True

    # -- meta / watcher timestamp -------------------------------------------------------------

    def set_meta(self, key: str, value: str) -> None:
        with self._write() as conn:
            conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self._read() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def last_successful_run(self) -> float | None:
        raw = self.get_meta("last_successful_run")
        try:
            return float(raw) if raw is not None else None
        except (TypeError, ValueError):
            return None

    def mark_successful_run(self, now: float | None = None) -> float:
        stamp = float(time.time() if now is None else now)
        self.set_meta("last_successful_run", str(stamp))
        return stamp

    # -- coded evidence -----------------------------------------------------------------------

    def record_worker_exit(self, board: str, task_id: str, run_id: int | None, *,
                           outcome: str = "", exit_kind: str = "", exit_code: int | None = None,
                           retry_status: str = "", now: float | None = None) -> None:
        if not board or not task_id:
            return
        ref = f"run:{run_id if run_id is not None else 0}:exit"
        payload = json.dumps({"retry_status": str(retry_status or "")}, separators=(",", ":"))
        with self._write() as conn:
            conn.execute(
                "INSERT INTO evidence (board, task_id, kind, ref, run_id, outcome, exit_kind, exit_code, "
                "reason_class, payload, recorded_at) VALUES (?, ?, 'worker_exited', ?, ?, ?, ?, ?, NULL, ?, ?) "
                "ON CONFLICT(board, task_id, kind, ref) DO UPDATE SET "
                "outcome=excluded.outcome, exit_kind=excluded.exit_kind, exit_code=excluded.exit_code, "
                "payload=excluded.payload, recorded_at=excluded.recorded_at",
                (board, task_id, ref, run_id, outcome, exit_kind, exit_code, payload, float(now or time.time())),
            )

    def record_blocked(self, board: str, task_id: str, run_id: int | None, reason: Any, *,
                       contract_test_passed: bool = False, now: float | None = None) -> str:
        label = goal_stop_label(reason) if contract_test_passed else None
        reason_class = label or "other"
        ref = f"run:{run_id if run_id is not None else 0}:block"
        with self._write() as conn:
            conn.execute(
                "INSERT INTO evidence (board, task_id, kind, ref, run_id, outcome, exit_kind, exit_code, "
                "reason_class, payload, recorded_at) VALUES (?, ?, 'task_blocked', ?, ?, 'blocked', NULL, NULL, ?, NULL, ?) "
                "ON CONFLICT(board, task_id, kind, ref) DO UPDATE SET "
                "reason_class=CASE WHEN excluded.reason_class != 'other' THEN excluded.reason_class "
                "ELSE evidence.reason_class END, recorded_at=excluded.recorded_at",
                (board, task_id, ref, run_id, reason_class, float(now or time.time())),
            )
        return reason_class

    def _evidence(self, board: str, task_id: str, kind: str, ref: str) -> dict | None:
        with self._read() as conn:
            row = conn.execute(
                "SELECT * FROM evidence WHERE board=? AND task_id=? AND kind=? AND ref=?",
                (board, task_id, kind, ref),
            ).fetchone()
        return _row(row)

    def worker_exit_evidence(self, board: str, task_id: str, run_id: int | None) -> dict | None:
        return self._evidence(board, task_id, "worker_exited", f"run:{run_id if run_id is not None else 0}:exit")

    def blocked_evidence(self, board: str, task_id: str, run_id: int | None) -> dict | None:
        return self._evidence(board, task_id, "task_blocked", f"run:{run_id if run_id is not None else 0}:block")

    # -- epoch / cursors ----------------------------------------------------------------------

    def card_row(self, board: str, task_id: str) -> dict | None:
        with self._read() as conn:
            row = conn.execute("SELECT * FROM cards WHERE board=? AND task_id=?", (board, task_id)).fetchone()
        return _row(row)

    def update_card(self, board: str, task_id: str, epoch: int, last_completed_event_id: int, *,
                    now: float | None = None) -> None:
        stamp = float(now if now is not None else time.time())
        with self._write() as conn:
            conn.execute(
                "INSERT INTO cards (board, task_id, epoch, last_completed_event_id, updated_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(board, task_id) DO UPDATE SET "
                "epoch=excluded.epoch, last_completed_event_id=excluded.last_completed_event_id, updated_at=excluded.updated_at",
                (board, task_id, int(epoch), int(last_completed_event_id), stamp),
            )

    def cards(self, board: str) -> list[dict]:
        with self._read() as conn:
            rows = conn.execute("SELECT * FROM cards WHERE board=? ORDER BY task_id", (board,)).fetchall()
        return [dict(row) for row in rows]

    def cursor(self, board: str, stream: str) -> int:
        with self._read() as conn:
            row = conn.execute("SELECT last_event_id FROM cursors WHERE board=? AND stream=?", (board, stream)).fetchone()
        return int(row["last_event_id"]) if row else 0

    def save_cursor(self, board: str, stream: str, event_id: int, *, now: float | None = None) -> None:
        stamp = float(now if now is not None else time.time())
        with self._write() as conn:
            conn.execute(
                "INSERT INTO cursors (board, stream, last_event_id, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(board, stream) DO UPDATE SET last_event_id=excluded.last_event_id, updated_at=excluded.updated_at",
                (board, stream, int(event_id), stamp),
            )

    # -- classifications ----------------------------------------------------------------------

    def record_classification(self, board: str, block_event_id: int, task_id: str, *,
                              trigger_kind: str, trigger_event_id: int | None, run_id: int | None,
                              failure_class: str | None, class_source: str, decision: str,
                              now: float | None = None) -> dict:
        with self._write() as conn:
            conn.execute(
                "INSERT INTO classifications (board, block_event_id, task_id, trigger_kind, trigger_event_id, "
                "run_id, failure_class, class_source, decision, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(board, block_event_id) DO UPDATE SET "
                "trigger_kind=excluded.trigger_kind, trigger_event_id=excluded.trigger_event_id, "
                "run_id=excluded.run_id, failure_class=excluded.failure_class, "
                "class_source=excluded.class_source, decision=excluded.decision, recorded_at=excluded.recorded_at",
                (board, int(block_event_id), task_id, trigger_kind, trigger_event_id, run_id,
                 failure_class, class_source, decision, float(now or time.time())),
            )
            row = conn.execute("SELECT * FROM classifications WHERE board=? AND block_event_id=?",
                               (board, int(block_event_id))).fetchone()
        return dict(row)

    def classification(self, board: str, block_event_id: int) -> dict | None:
        with self._read() as conn:
            row = conn.execute("SELECT * FROM classifications WHERE board=? AND block_event_id=?",
                               (board, int(block_event_id))).fetchone()
        return _row(row)

    # -- recoveries ---------------------------------------------------------------------------

    def recovery_for_block(self, board: str, block_event_id: int) -> dict | None:
        with self._read() as conn:
            row = conn.execute("SELECT * FROM recoveries WHERE board=? AND block_event_id=?",
                               (board, int(block_event_id))).fetchone()
        return _row(row)

    def recovery_for_task(self, board: str, recovery_task_id: str) -> dict | None:
        with self._read() as conn:
            row = conn.execute("SELECT * FROM recoveries WHERE board=? AND recovery_task_id=?",
                               (board, recovery_task_id)).fetchone()
        return _row(row)

    def recoveries_for_board(self, board: str) -> list[dict]:
        with self._read() as conn:
            rows = conn.execute("SELECT * FROM recoveries WHERE board=? ORDER BY created_at",
                                (board,)).fetchall()
        return [dict(row) for row in rows]

    def recoveries_for_original(self, board: str, original_task_id: str, epoch: int | None = None) -> list[dict]:
        sql = "SELECT * FROM recoveries WHERE board=? AND original_task_id=?"
        params: list[Any] = [board, original_task_id]
        if epoch is not None:
            sql += " AND epoch=?"
            params.append(int(epoch))
        sql += " ORDER BY created_at"
        with self._read() as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def insert_recovery(self, board: str, block_event_id: int, recovery_task_id: str,
                        original_task_id: str, *, original_run_id: int | None, trigger_kind: str,
                        trigger_event_id: int | None, failure_class: str | None, class_source: str,
                        epoch: int, now: float | None = None) -> dict:
        stamp = float(now if now is not None else time.time())
        with self._write() as conn:
            conn.execute(
                "INSERT INTO recoveries (board, block_event_id, recovery_task_id, original_task_id, "
                "original_run_id, trigger_kind, trigger_event_id, failure_class, class_source, epoch, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(board, block_event_id) DO UPDATE SET recovery_task_id=excluded.recovery_task_id",
                (board, int(block_event_id), recovery_task_id, original_task_id, original_run_id,
                 trigger_kind, trigger_event_id, failure_class, class_source, int(epoch), stamp),
            )
            row = conn.execute("SELECT * FROM recoveries WHERE board=? AND block_event_id=?",
                               (board, int(block_event_id))).fetchone()
        return dict(row)

    def update_recovery(self, board: str, block_event_id: int, **fields: Any) -> None:
        allowed = {"probe", "intervention", "verification_evidence", "outcome", "outcome_reason",
                   "completion_event_id", "finished_at", "unblocked", "decision_task_id",
                   "failure_class", "class_source", "recovery_task_id"}
        assignments = [f"{key}=?" for key in fields if key in allowed]
        if not assignments:
            return
        values = [fields[key] for key in fields if key in allowed]
        with self._write() as conn:
            conn.execute(f"UPDATE recoveries SET {', '.join(assignments)} WHERE board=? AND block_event_id=?",
                         (*values, board, int(block_event_id)))

    def finish_recovery(self, board: str, block_event_id: int, outcome: str, *,
                        outcome_reason: str | None = None, verification_evidence: str | None = None,
                        completion_event_id: int | None = None, decision_task_id: str | None = None,
                        unblocked: int = 0, now: float | None = None) -> None:
        self.update_recovery(
            board, block_event_id, outcome=outcome, outcome_reason=outcome_reason,
            verification_evidence=verification_evidence, completion_event_id=completion_event_id,
            decision_task_id=decision_task_id, unblocked=int(bool(unblocked)),
            finished_at=float(now if now is not None else time.time()),
        )

    # -- attempts / lineage -------------------------------------------------------------------

    def _prior_ids(self, conn: sqlite3.Connection, board: str, original_task_id: str, epoch: int) -> list[str]:
        rows = conn.execute(
            "SELECT attempt_id FROM attempts WHERE board=? AND original_task_id=? AND epoch=? ORDER BY rowid",
            (board, original_task_id, int(epoch)),
        ).fetchall()
        return [row["attempt_id"] for row in rows]

    def record_run_attempt(self, board: str, original_task_id: str, epoch: int, run_id: int, *,
                           step_tag: str, error_class: str | None, class_source: str, outcome: str,
                           now: float | None = None) -> str | None:
        attempt_id = f"run:{board}:{original_task_id}:{run_id}"
        stamp = float(now if now is not None else time.time())
        with self._write() as conn:
            existing = conn.execute("SELECT attempt_id FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            if existing:
                return attempt_id
            refs = self._prior_ids(conn, board, original_task_id, epoch)
            conn.execute(
                "INSERT INTO attempts (attempt_id, board, original_task_id, epoch, error_class, class_source, "
                "step_tag, run_id, outcome, refs, created_at, ended_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (attempt_id, board, original_task_id, int(epoch), error_class, class_source, step_tag,
                 int(run_id), outcome, json.dumps(refs), stamp, stamp),
            )
        return attempt_id

    def reserve_attempt(self, board: str, recovery_task_id: str, run_id: int, turn_key: str, *,
                        operation_id: str, probe: str, intervention: str,
                        attempts_per_class: int, total_attempts: int,
                        now: float | None = None) -> dict:
        stamp = float(now if now is not None else time.time())
        with self._write() as conn:
            recovery = conn.execute("SELECT * FROM recoveries WHERE board=? AND recovery_task_id=?",
                                    (board, recovery_task_id)).fetchone()
            if recovery is None:
                return {"ok": False, "code": "not_recovery_worker",
                        "error": "this card is not a Recovery card in the ledger"}
            if recovery["outcome"] is not None:
                return {"ok": False, "code": "recovery_closed", "error": "this Recovery is already closed"}
            existing = conn.execute(
                "SELECT * FROM attempts WHERE step_tag='recovery' AND recovery_task_id=? AND run_id=? AND turn_key=?",
                (recovery_task_id, int(run_id), turn_key),
            ).fetchone()
            if existing is not None:
                return {"ok": True, "attempt": dict(existing), "reused": True}
            existing_op = conn.execute("SELECT * FROM attempts WHERE operation_id=?", (operation_id,)).fetchone()
            if existing_op is not None:
                return {"ok": True, "attempt": dict(existing_op), "reused": True}
            cls = recovery["failure_class"]
            class_used = conn.execute(
                "SELECT COUNT(*) AS n FROM attempts WHERE board=? AND original_task_id=? AND epoch=? "
                "AND error_class=? AND step_tag='recovery'",
                (board, recovery["original_task_id"], recovery["epoch"], cls),
            ).fetchone()["n"]
            total_used = conn.execute(
                "SELECT COUNT(*) AS n FROM attempts WHERE board=? AND original_task_id=? AND epoch=? "
                "AND step_tag='recovery'",
                (board, recovery["original_task_id"], recovery["epoch"]),
            ).fetchone()["n"]
            if class_used >= attempts_per_class:
                return {"ok": False, "code": "attempt_budget", "attempts_used": class_used,
                        "error": "attempt budget exhausted for this error class"}
            if total_used >= total_attempts:
                return {"ok": False, "code": "total_budget", "attempts_used": total_used,
                        "error": "total attempt cap exhausted for this card and epoch"}
            # A reserved attempt that never got a verification is a failed attempt; keep it.
            conn.execute(
                "UPDATE attempts SET outcome='failed', verification='unverified', ended_at=? "
                "WHERE step_tag='recovery' AND recovery_task_id=? AND outcome='reserved'",
                (stamp, recovery_task_id),
            )
            refs = self._prior_ids(conn, board, recovery["original_task_id"], recovery["epoch"])
            attempt_id = "att_" + uuid.uuid4().hex[:16]
            conn.execute(
                "INSERT INTO attempts (attempt_id, board, original_task_id, epoch, error_class, class_source, "
                "step_tag, recovery_task_id, recovery_block_event_id, run_id, turn_key, operation_id, probe, "
                "intervention, outcome, refs, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'recovery', ?, ?, ?, ?, ?, ?, ?, 'reserved', ?, ?)",
                (attempt_id, board, recovery["original_task_id"], recovery["epoch"], cls,
                 recovery["class_source"], recovery_task_id, recovery["block_event_id"], int(run_id),
                 turn_key, operation_id, probe, intervention, json.dumps(refs), stamp),
            )
            conn.execute(
                "UPDATE recoveries SET probe=COALESCE(probe, ?), intervention=COALESCE(intervention, ?) "
                "WHERE board=? AND block_event_id=?",
                (probe, intervention, board, recovery["block_event_id"]),
            )
            row = conn.execute("SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            return {"ok": True, "attempt": dict(row), "reused": False,
                    "attempts_used": class_used + 1, "attempts_left": max(0, attempts_per_class - class_used - 1),
                    "total_used": total_used + 1, "total_left": max(0, total_attempts - total_used - 1)}

    def record_verification(self, board: str, recovery_task_id: str, run_id: int, *,
                            passed: bool, evidence: str, now: float | None = None) -> dict:
        stamp = float(now if now is not None else time.time())
        with self._write() as conn:
            recovery = conn.execute("SELECT * FROM recoveries WHERE board=? AND recovery_task_id=?",
                                    (board, recovery_task_id)).fetchone()
            if recovery is None:
                return {"ok": False, "code": "not_recovery_worker"}
            if recovery["outcome"] is not None:
                return {"ok": False, "code": "recovery_closed", "error": "this Recovery is already closed"}
            attempt = conn.execute(
                "SELECT * FROM attempts WHERE step_tag='recovery' AND recovery_task_id=? AND run_id=? "
                "ORDER BY rowid DESC LIMIT 1", (recovery_task_id, int(run_id)),
            ).fetchone()
            if attempt is None:
                return {"ok": False, "code": "no_attempt", "error": "reserve an attempt first"}
            if attempt["outcome"] != "reserved":
                return {"ok": False, "code": "already_verified",
                        "error": "this attempt already has a verification result"}
            outcome = "success" if passed else "failed"
            verification = "passed" if passed else "failed"
            conn.execute(
                "UPDATE attempts SET outcome=?, verification=?, verification_evidence=?, ended_at=? "
                "WHERE attempt_id=?",
                (outcome, verification, evidence, stamp, attempt["attempt_id"]),
            )
            if passed:
                conn.execute(
                    "UPDATE recoveries SET verification_evidence=? WHERE board=? AND block_event_id=?",
                    (evidence, board, recovery["block_event_id"]),
                )
            row = conn.execute("SELECT * FROM attempts WHERE attempt_id=?", (attempt["attempt_id"],)).fetchone()
            return {"ok": True, "attempt": dict(row), "passed": bool(passed)}

    def passed_verification(self, board: str, recovery_task_id: str, run_id: int | None) -> str | None:
        if run_id is None:
            return None
        with self._read() as conn:
            row = conn.execute(
                "SELECT * FROM attempts WHERE step_tag='recovery' AND recovery_task_id=? AND run_id=? "
                "ORDER BY rowid DESC LIMIT 1", (recovery_task_id, int(run_id)),
            ).fetchone()
        if row is None:
            return None
        return row["verification_evidence"] if row["outcome"] == "success" and row["verification"] == "passed" else None

    def fail_reserved_attempts(self, board: str, recovery_task_id: str, *, verification: str = "unverified",
                               now: float | None = None) -> None:
        stamp = float(now if now is not None else time.time())
        with self._write() as conn:
            conn.execute(
                "UPDATE attempts SET outcome='failed', verification=?, ended_at=? "
                "WHERE step_tag='recovery' AND recovery_task_id=? AND outcome='reserved'",
                (verification, stamp, recovery_task_id),
            )

    def record_rule_firing(self, board: str, recovery_task_id: str, *, rule: str, mode: str,
                           verdict: str, revision: str = HARNESS_VERSION, turn_key: str = "",
                           tool_call_id: str = "", now: float | None = None) -> str | None:
        if mode not in ("shadow", "enforce"):
            return None
        stamp = float(now if now is not None else time.time())
        safe = lambda value: re.sub(r"[^A-Za-z0-9_.-]", "", str(value or ""))[:60]
        attempt_id = f"rule:{board}:{recovery_task_id}:{safe(rule)}:{safe(mode)}:{safe(verdict)}:" \
                     f"{safe(turn_key)}:{safe(tool_call_id)}"
        with self._write() as conn:
            recovery = conn.execute("SELECT * FROM recoveries WHERE board=? AND recovery_task_id=?",
                                    (board, recovery_task_id)).fetchone()
            if recovery is None:
                return None
            existing = conn.execute("SELECT attempt_id FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            if existing:
                return attempt_id
            refs = self._prior_ids(conn, board, recovery["original_task_id"], recovery["epoch"])
            conn.execute(
                "INSERT INTO attempts (attempt_id, board, original_task_id, epoch, error_class, class_source, "
                "step_tag, recovery_task_id, recovery_block_event_id, probe, outcome, rule_id, rule_revision, "
                "rule_mode, applied, refs, created_at, ended_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'harness_intervention', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (attempt_id, board, recovery["original_task_id"], recovery["epoch"], recovery["failure_class"],
                 recovery["class_source"], recovery_task_id, recovery["block_event_id"], rule,
                 "applied" if mode == "enforce" else "shadow_observed",
                 f"{safe(rule)}:{safe(verdict)}", str(revision), mode, 1 if mode == "enforce" else 0,
                 json.dumps(refs), stamp, stamp),
            )
        return attempt_id

    def lineage(self, board: str, original_task_id: str, epoch: int | None = None) -> list[dict]:
        sql = "SELECT * FROM attempts WHERE board=? AND original_task_id=?"
        params: list[Any] = [board, original_task_id]
        if epoch is not None:
            sql += " AND epoch=?"
            params.append(int(epoch))
        sql += " ORDER BY rowid"
        with self._read() as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def attempts_for_recovery(self, board: str, recovery_task_id: str) -> list[dict]:
        with self._read() as conn:
            rows = conn.execute(
                "SELECT * FROM attempts WHERE board=? AND recovery_task_id=? AND step_tag='recovery' ORDER BY rowid",
                (board, recovery_task_id),
            ).fetchall()
        return [dict(row) for row in rows]

    # -- decisions ----------------------------------------------------------------------------

    def decision(self, board: str, original_task_id: str, event_id: int) -> dict | None:
        with self._read() as conn:
            row = conn.execute(
                "SELECT * FROM decisions WHERE board=? AND original_task_id=? AND event_id=?",
                (board, original_task_id, int(event_id)),
            ).fetchone()
        return _row(row)

    def insert_decision(self, board: str, original_task_id: str, event_id: int, *,
                        block_event_id: int | None, trigger_kind: str, trigger_event_id: int | None,
                        failure_class: str | None, class_source: str | None, decision_task_id: str,
                        new_card: bool, superseded: bool = False, now: float | None = None) -> dict:
        stamp = float(now if now is not None else time.time())
        with self._write() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO decisions (board, original_task_id, event_id, block_event_id, "
                "trigger_kind, trigger_event_id, failure_class, class_source, decision_task_id, new_card, "
                "superseded, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (board, original_task_id, int(event_id), block_event_id, trigger_kind, trigger_event_id,
                 failure_class, class_source, decision_task_id, 1 if new_card else 0,
                 1 if superseded else 0, stamp),
            )
            row = conn.execute(
                "SELECT * FROM decisions WHERE board=? AND original_task_id=? AND event_id=?",
                (board, original_task_id, int(event_id)),
            ).fetchone()
        return dict(row)

    def decisions_for_original(self, board: str, original_task_id: str) -> list[dict]:
        with self._read() as conn:
            rows = conn.execute(
                "SELECT * FROM decisions WHERE board=? AND original_task_id=? ORDER BY created_at",
                (board, original_task_id),
            ).fetchall()
        return [dict(row) for row in rows]

    # -- triage -------------------------------------------------------------------------------

    def triage_seen(self, board: str, task_id: str, event_id: int) -> dict | None:
        with self._read() as conn:
            row = conn.execute("SELECT * FROM triage WHERE board=? AND task_id=? AND event_id=?",
                               (board, task_id, int(event_id))).fetchone()
        return _row(row)

    def record_triage(self, board: str, task_id: str, event_id: int, outcome: str, reason: str = "",
                      now: float | None = None) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO triage (board, task_id, event_id, outcome, reason, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (board, task_id, int(event_id), outcome, reason[:200], float(now or time.time())),
            )

    def triage_rows(self, board: str, task_id: str) -> list[dict]:
        with self._read() as conn:
            rows = conn.execute("SELECT * FROM triage WHERE board=? AND task_id=? ORDER BY event_id",
                                (board, task_id)).fetchall()
        return [dict(row) for row in rows]
