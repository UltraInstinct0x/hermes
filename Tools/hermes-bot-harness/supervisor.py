"""Recovery supervisor: classify stopped cards once, one bounded Recovery, one Decision.

PR 2b (docs/neo-autonomy.md v5.3 §3, docs/board.md §4.1). The native cron job runs
``run_tick`` for the pilot Board. The Board stays authoritative; this module only reads and
appends through native helpers, and keeps attempt budgets, cursors and coded evidence in the
harness ledger (``recovery.py``). No card status is ever written directly here.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Mapping

try:  # plugin package import vs standalone cron script import
    from . import recovery as rec
    from . import work_routing as wr
except ImportError:  # pragma: no cover - exercised by recovery_cron.py
    import recovery as rec  # type: ignore
    import work_routing as wr  # type: ignore

LOGGER = logging.getLogger("hermes_bot_harness.supervisor")

DEFAULT_TIMEOUT = 180
DISALLOWED_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_text(value: Any, limit: int = 400) -> str:
    text = DISALLOWED_CHARS.sub("", str(value or ""))
    text = wr.redact(text).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def ledger_path(profile: str = "hermesbot") -> Path:
    from hermes_cli.kanban_db import kanban_home

    safe_profile = profile if rec.PROFILE_RE.fullmatch(str(profile or "")) else "hermesbot"
    return (Path(kanban_home()) / "plugin-data" / "hermes-bot-harness" / safe_profile
            / "recovery" / "ledger.sqlite3")


def _payload(event: Mapping[str, Any] | None) -> dict:
    if not event:
        return {}
    raw = event["payload"] if "payload" in event.keys() else None
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _is_recovery_marker(task: Mapping[str, Any]) -> bool:
    return (task["created_by"] == rec.RECOVERY_MARKER
            and str(task["idempotency_key"] or "").startswith(rec.RECOVERY_PREFIX))


def _is_decision_marker(task: Mapping[str, Any]) -> bool:
    return (task["created_by"] == rec.RECOVERY_MARKER
            and str(task["idempotency_key"] or "").startswith(rec.DECISION_PREFIX))


def _auto_decompose_disabled() -> bool:
    """True only when the live global config explicitly disables native auto-decompose."""
    try:
        from hermes_cli.config import load_config_readonly

        config = load_config_readonly()
        kanban = config.get("kanban") if isinstance(config, dict) else None
        return isinstance(kanban, dict) and kanban.get("auto_decompose") is False
    except Exception:
        return False


class Supervisor:
    def __init__(self, policy: rec.RecoveryPolicy, *, ledger: rec.RecoveryLedger | None = None,
                 board: str | None = None, board_db: Path | str | None = None,
                 decomposer: Callable[[str, str], Any] | None = None,
                 auto_decompose_gate: Callable[[], bool] | None = None,
                 now_fn: Callable[[], float] = time.time):
        self.policy = policy
        self.board = board or policy.board
        self.ledger = ledger or rec.RecoveryLedger(ledger_path())
        self.board_db = Path(board_db) if board_db is not None else None
        self.decomposer = decomposer
        self.auto_decompose_gate = auto_decompose_gate or _auto_decompose_disabled
        self.now_fn = now_fn

    # -- native helpers -----------------------------------------------------------------------

    def _conn(self):
        conn = wr._connect(self.board)
        return conn

    def _board_path(self) -> Path:
        if self.board_db is not None:
            return self.board_db
        return wr._expected_board_path(self.board)

    @staticmethod
    def _task(conn, task_id: str):
        return conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()

    @staticmethod
    def _max_event_id(conn) -> int:
        row = conn.execute("SELECT COALESCE(MAX(id), 0) AS n FROM task_events").fetchone()
        return int(row["n"] or 0)

    @staticmethod
    def _latest_event(conn, task_id: str, kind: str | None = None):
        if kind is None:
            return conn.execute("SELECT * FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT 1",
                                (task_id,)).fetchone()
        return conn.execute("SELECT * FROM task_events WHERE task_id=? AND kind=? ORDER BY id DESC LIMIT 1",
                            (task_id, kind)).fetchone()

    @staticmethod
    def _events_since(conn, task_id: str, event_id: int, kinds: tuple[str, ...] | None = None):
        sql = "SELECT * FROM task_events WHERE task_id=? AND id>?"
        params: list[Any] = [task_id, int(event_id)]
        if kinds:
            sql += " AND kind IN (" + ",".join("?" for _ in kinds) + ")"
            params.extend(kinds)
        sql += " ORDER BY id"
        return conn.execute(sql, params).fetchall()

    @staticmethod
    def _append_event(conn, task_id: str, kind: str, payload: dict, *, run_id: int | None = None) -> None:
        kb = wr._kanban()
        _, write_txn = wr._txn()
        with write_txn(conn):
            kb._append_event(conn, task_id, kind, payload, run_id=run_id)

    def _append_event_once(self, conn, task_id: str, kind: str, payload: dict, *, run_id: int | None = None) -> bool:
        key = payload.get("block_event_id") if isinstance(payload, dict) else None
        for event in conn.execute("SELECT * FROM task_events WHERE task_id=? AND kind=? ORDER BY id DESC",
                                  (task_id, kind)).fetchall():
            if key is not None and _payload(event).get("block_event_id") == key:
                return False
            if key is None and _payload(event) == payload:
                return False
        self._append_event(conn, task_id, kind, payload, run_id=run_id)
        return True

    # -- epoch reconciliation (Board wins) ----------------------------------------------------

    def _sync_epoch(self, conn, task_id: str) -> int:
        row = conn.execute(
            "SELECT COALESCE(MAX(id), 0) AS n FROM task_events WHERE task_id=? AND kind='completed'",
            (task_id,),
        ).fetchone()
        max_completed = int(row["n"] or 0)
        card = self.ledger.card_row(self.board, task_id)
        if card is None:
            self.ledger.update_card(self.board, task_id, 1, max_completed, now=self.now_fn())
            return 1
        last = int(card["last_completed_event_id"])
        epoch = int(card["epoch"])
        if max_completed > last:
            count = conn.execute(
                "SELECT COUNT(*) AS n FROM task_events WHERE task_id=? AND kind='completed' AND id>?",
                (task_id, last),
            ).fetchone()["n"]
            epoch += max(1, int(count or 0))
            self.ledger.update_card(self.board, task_id, epoch, max_completed, now=self.now_fn())
        elif max_completed < last:
            # The Board lost later events (restore/rollback): it wins. Move the marker back
            # without reducing the epoch or refilling any budget.
            self.ledger.update_card(self.board, task_id, epoch, max_completed, now=self.now_fn())
        return epoch

    # -- stop classification ------------------------------------------------------------------

    def _class_for_failed_run(self, conn, task_id: str, run) -> tuple[str | None, str]:
        """Class from the last run outcome plus exit_kind from harness evidence."""
        outcome = run["outcome"]
        if outcome == "timed_out":
            return "timed_out/none", rec.RULE_SOURCE
        if outcome == "spawn_failed":
            return "spawn_failed/none", rec.RULE_SOURCE
        if outcome == "gave_up":
            # _record_task_failure ends the run as gave_up only on spawn failure.
            return "spawn_failed/none", rec.RULE_SOURCE
        if outcome == "crashed":
            evidence = self.ledger.worker_exit_evidence(self.board, task_id, run["id"])
            exit_kind = (evidence or {}).get("exit_kind")
            if not exit_kind:
                try:
                    metadata = json.loads(run["metadata"] or "{}")
                except (TypeError, ValueError):
                    metadata = {}
                if isinstance(metadata, dict):
                    exit_kind = metadata.get("exit_kind")
            if not isinstance(exit_kind, str) or not exit_kind.strip():
                return None, "unknown"
            return f"crashed/{exit_kind.strip()}", rec.RULE_SOURCE
        return None, "unknown"

    def _stop_evidence(self, conn, task_id: str) -> dict:
        run = conn.execute("SELECT * FROM task_runs WHERE task_id=? ORDER BY id DESC LIMIT 1",
                           (task_id,)).fetchone()
        run_id = int(run["id"]) if run is not None and run["id"] is not None else None
        gave_up = self._latest_event(conn, task_id, "gave_up")
        raw_block = None
        for event in conn.execute(
            "SELECT * FROM task_events WHERE task_id=? AND kind='blocked' ORDER BY id DESC", (task_id,)
        ).fetchall():
            if not _payload(event).get("classified_in_place"):
                raw_block = event
                break
        if run is not None and run["outcome"] == "blocked" and raw_block is not None:
            payload = _payload(raw_block)
            evidence = self.ledger.blocked_evidence(self.board, task_id, run_id)
            label = None
            if evidence and evidence.get("reason_class") in rec.GOAL_STOPS.values():
                label = evidence["reason_class"]
            if label is None and self.policy.contract_test_passed:
                label = rec.goal_stop_label(payload.get("reason"))
            failure_class = f"blocked/{label}" if label else None
            return {
                "trigger_kind": "goal_blocked",
                "trigger_event_id": int(raw_block["id"]),
                "run_id": run_id,
                "failure_class": failure_class,
                "class_source": rec.GOAL_SOURCE if label else "unknown",
                "trigger_outcome": "blocked",
                "reason": clean_text(payload.get("reason"), 300),
            }
        if gave_up is not None and (raw_block is None or int(gave_up["id"]) > int(raw_block["id"])):
            payload = _payload(gave_up)
            trigger_outcome = payload.get("trigger_outcome")
            if trigger_outcome not in ("spawn_failed", "timed_out", "crashed"):
                if run is not None and run["outcome"] in ("crashed", "timed_out"):
                    trigger_outcome = run["outcome"]
                elif run is not None and run["outcome"] == "gave_up" and trigger_outcome == "spawn_failed":
                    pass
                elif run is not None and run["outcome"] == "spawn_failed":
                    trigger_outcome = "spawn_failed"
                else:
                    trigger_outcome = None
            failure_class, class_source = None, "unknown"
            if trigger_outcome == "timed_out":
                failure_class, class_source = "timed_out/none", rec.RULE_SOURCE
            elif trigger_outcome == "spawn_failed":
                failure_class, class_source = "spawn_failed/none", rec.RULE_SOURCE
            elif trigger_outcome == "crashed":
                evidence = self.ledger.worker_exit_evidence(self.board, task_id, run_id)
                exit_kind = (evidence or {}).get("exit_kind")
                if not exit_kind and run is not None:
                    try:
                        metadata = json.loads(run["metadata"] or "{}")
                    except (TypeError, ValueError):
                        metadata = {}
                    if isinstance(metadata, dict):
                        exit_kind = metadata.get("exit_kind")
                if isinstance(exit_kind, str) and exit_kind.strip():
                    failure_class, class_source = f"crashed/{exit_kind.strip()}", rec.RULE_SOURCE
            return {
                "trigger_kind": "gave_up",
                "trigger_event_id": int(gave_up["id"]),
                "run_id": run_id,
                "failure_class": failure_class,
                "class_source": class_source,
                "trigger_outcome": trigger_outcome,
                "reason": clean_text(payload.get("error"), 300),
            }
        # No recognized stop evidence: never guess from free text.
        return {
            "trigger_kind": "unknown",
            "trigger_event_id": int(gave_up["id"]) if gave_up is not None else None,
            "run_id": run_id,
            "failure_class": None,
            "class_source": "unknown",
            "trigger_outcome": None,
            "reason": "",
        }

    def _attempt_counts(self, original_task_id: str, epoch: int) -> tuple[int, dict[str, int]]:
        rows = self.ledger.lineage(self.board, original_task_id, epoch)
        counts: dict[str, int] = {}
        total = 0
        for row in rows:
            if row["step_tag"] != "recovery":
                continue
            total += 1
            cls = row["error_class"] or "unknown"
            counts[cls] = counts.get(cls, 0) + 1
        return total, counts

    def _classification_decision(self, conn, task_id: str, epoch: int, info: dict) -> tuple[str, str]:
        failure_class = info.get("failure_class")
        if not failure_class:
            return "decision", "unknown-class"
        if failure_class not in self.policy.approved_classes:
            return "decision", "class-not-approved"
        previous = self.ledger.recoveries_for_original(self.board, task_id, epoch)
        if any(row["outcome"] in rec.FAILED_RECOVERY_OUTCOMES for row in previous):
            return "decision", "prior-recovery-failed"
        if any(row["outcome"] is None for row in previous):
            return "decision", "recovery-already-active"
        total, counts = self._attempt_counts(task_id, epoch)
        if counts.get(failure_class, 0) >= self.policy.attempts_per_class:
            return "decision", "class-budget-exhausted"
        if total >= self.policy.total_attempts:
            return "decision", "total-cap-exhausted"
        return "recovery", "eligible"

    # -- classification pass ------------------------------------------------------------------

    def _classify_candidates(self, conn, stats: dict) -> None:
        kb = wr._kanban()
        rows = conn.execute(
            "SELECT * FROM tasks WHERE status='blocked' AND block_kind IS NULL AND current_run_id IS NULL "
            "ORDER BY created_at, id"
        ).fetchall()
        for task in rows:
            task_id = task["id"]
            if task["created_by"] == rec.RECOVERY_MARKER:
                continue
            if str(task["idempotency_key"] or "").startswith(rec.RECOVERY_PREFIX):
                continue
            # A person's Stop (Neo: manual reclaim, then a reason-less block) is already a human
            # decision: never classify it, open a Recovery or replace its question.
            if wr.stopped_by_operator(conn, task_id):
                continue
            epoch = self._sync_epoch(conn, task_id)
            info = self._stop_evidence(conn, task_id)
            decision, why = self._classification_decision(conn, task_id, epoch, info)
            kind = "transient" if decision == "recovery" else "needs_input"
            reason = (f"Recovery classification: class={info.get('failure_class') or 'unknown'} "
                      f"source={info.get('class_source')} action={decision} ({why})")
            got = kb.block_task(conn, task_id, kind=kind, reason=reason)
            if not got:
                continue  # only the process that gets True continues
            stats["classified"] = stats.get("classified", 0) + 1
            latest = self._latest_event(conn, task_id, "blocked")
            if latest is None or not _payload(latest).get("classified_in_place"):
                LOGGER.warning("classified card %s has no classified_in_place event", task_id)
                continue
            block_event_id = int(latest["id"])
            self.ledger.record_classification(
                self.board, block_event_id, task_id, trigger_kind=info["trigger_kind"],
                trigger_event_id=info["trigger_event_id"], run_id=info["run_id"],
                failure_class=info["failure_class"], class_source=info["class_source"],
                decision=decision, now=self.now_fn(),
            )
            if decision == "recovery":
                self._ensure_recovery_card(conn, task_id, block_event_id, info, epoch, stats)

    # -- Recovery creation (lookup by block event id, archived included) ----------------------

    def _recovery_body(self, task, block_event_id: int, info: dict, epoch: int) -> str:
        turns = self.policy.goal_max_turns
        return "\n".join([
            f"Recovery for Board card {task['id']} on {self.board} (block event {block_event_id}).",
            f"Failure class: {info.get('failure_class') or 'unknown'} ({info.get('class_source') or 'unknown'}).",
            f"Trigger: {info.get('trigger_kind')} event {info.get('trigger_event_id')}, run {info.get('run_id')}, epoch {epoch}.",
            f"Allowed turns: {turns} (one probe, three attempts, one close, one spare).",
            "Each turn reserves at most one attempt with recovery_attempt(probe=..., intervention=...) and "
            "calls recovery_verify(passed=..., evidence=...) after the probe test.",
            "Call kanban_complete only when the probe test passes; the supervisor then unblocks the "
            f"original card {task['id']} once, if this block is still current.",
            "A failed, exhausted, unverified or archived Recovery becomes one Decision on the original card.",
            f"Original title: {clean_text(task['title'], 160)}",
        ])

    def _ensure_recovery_card(self, conn, original_id: str, block_event_id: int, info: dict,
                              epoch: int, stats: dict) -> str:
        task = self._task(conn, original_id)
        if task is None:
            raise RuntimeError(f"original card {original_id} vanished before Recovery creation")
        idem = f"{rec.RECOVERY_PREFIX}{self.board}:{original_id}:{block_event_id}"
        existing = conn.execute(
            "SELECT id, status FROM tasks WHERE idempotency_key=? ORDER BY created_at DESC LIMIT 1", (idem,)
        ).fetchone()
        created_now = False
        if existing is not None:
            recovery_task_id = existing["id"]
            stats["recovery_lookups"] = stats.get("recovery_lookups", 0) + 1
        else:
            kb = wr._kanban()
            title = clean_text(f"Recovery: {task['title']}", 200)
            fields: dict[str, Any] = {}
            for column in ("tenant", "model_override", "provider_override", "reasoning_effort",
                           "workspace_kind", "workspace_path", "branch_name", "project_id"):
                try:
                    value = task[column]
                except (IndexError, KeyError):
                    value = None
                if value not in (None, ""):
                    fields[column] = value
            if fields.get("project_id") and "workspace_kind" in fields:
                fields["project_source_task_id"] = original_id
            recovery_task_id = kb.create_task(
                conn, title=title, body=self._recovery_body(task, block_event_id, info, epoch),
                assignee=self.policy.worker, created_by=rec.RECOVERY_MARKER,
                creator_task_id=original_id, goal_mode=True,
                goal_max_turns=self.policy.goal_max_turns, idempotency_key=idem, **fields,
            )
            created_now = True
            stats["recoveries_created"] = stats.get("recoveries_created", 0) + 1
        # Ledger row (one per Board + block event id).
        previous_row = self.ledger.recovery_for_block(self.board, block_event_id)
        if previous_row is not None and previous_row["recovery_task_id"] != recovery_task_id:
            # Board wins: it holds the card for this block event.
            self.ledger.update_recovery(self.board, block_event_id, recovery_task_id=recovery_task_id)
        row = self.ledger.insert_recovery(
            self.board, block_event_id, recovery_task_id, original_id,
            original_run_id=info.get("run_id"), trigger_kind=info["trigger_kind"],
            trigger_event_id=info.get("trigger_event_id"), failure_class=info.get("failure_class"),
            class_source=info["class_source"], epoch=epoch, now=self.now_fn(),
        )
        if row["outcome"] == "missing":
            # The native card exists (archive included); the Board wins over a stale ledger row.
            self.ledger.update_recovery(self.board, block_event_id, outcome=None, outcome_reason=None,
                                        finished_at=None, unblocked=0)
        self._record_native_lineage(conn, original_id, epoch, info)
        original_payload = {
            "recovery_task_id": recovery_task_id, "block_event_id": block_event_id,
            "failure_class": info.get("failure_class"), "class_source": info["class_source"],
            "trigger_kind": info["trigger_kind"], "trigger_event_id": info.get("trigger_event_id"),
            "run_id": info.get("run_id"), "epoch": epoch,
        }
        self._append_event_once(conn, original_id, "recovery_created", original_payload,
                                run_id=info.get("run_id"))
        self._append_event_once(conn, recovery_task_id, "recovery_opened",
                                {**original_payload, "original_task_id": original_id})
        if created_now:
            LOGGER.info("recovery created %s for %s block %s", recovery_task_id, original_id, block_event_id)
        return recovery_task_id

    def _record_native_lineage(self, conn, original_id: str, epoch: int, info: dict) -> None:
        runs = conn.execute("SELECT * FROM task_runs WHERE task_id=? ORDER BY id", (original_id,)).fetchall()
        failed = [run for run in runs if run["outcome"] not in (None, "completed")]
        for index, run in enumerate(failed):
            if run["id"] == info.get("run_id"):
                failure_class = info.get("failure_class")
                class_source = info.get("class_source") or "unknown"
                outcome = run["outcome"] or "unknown"
            else:
                failure_class, class_source = self._class_for_failed_run(conn, original_id, run)
                outcome = run["outcome"] or "unknown"
            error_text = str(run["error"] or "")
            if outcome == "reclaimed" or error_text.startswith("manual_reclaim"):
                step_tag = "human"
            else:
                step_tag = "unassisted" if index == 0 else "native_retry"
            self.ledger.record_run_attempt(
                self.board, original_id, epoch, int(run["id"]), step_tag=step_tag,
                error_class=failure_class, class_source=class_source, outcome=outcome, now=self.now_fn(),
            )

    # -- Recovery stream cursor (classified transient events) ---------------------------------

    def _recovery_pass(self, conn, stats: dict) -> None:
        board = self.board
        cursor = self.ledger.cursor(board, "recovery")
        while True:
            event = conn.execute("SELECT * FROM task_events WHERE id>? ORDER BY id LIMIT 1",
                                 (cursor,)).fetchone()
            if event is None:
                break
            event_id = int(event["id"])
            advance = self._handle_recovery_event(conn, event, stats)
            if not advance:
                break
            self.ledger.save_cursor(board, "recovery", event_id, now=self.now_fn())
            cursor = event_id

    def _handle_recovery_event(self, conn, event, stats: dict) -> bool:
        payload = _payload(event)
        if event["kind"] != "blocked" or not payload.get("classified_in_place"):
            return True
        task = self._task(conn, event["task_id"])
        if task is None:
            return True
        if task["created_by"] == rec.RECOVERY_MARKER:
            return True
        if payload.get("kind") != "transient":
            # needs_input is the review consumer's; it must not be retried as a Recovery.
            return True
        block_event_id = int(event["id"])
        if not (task["status"] == "blocked" and task["block_kind"] == "transient"
                and task["current_run_id"] is None):
            return True
        latest = self._latest_event(conn, task["id"], "blocked")
        if latest is None or int(latest["id"]) != block_event_id:
            return True  # that block event is no longer current
        epoch = self._sync_epoch(conn, task["id"])
        info = self._stop_evidence(conn, task["id"])
        classification = self.ledger.classification(self.board, block_event_id)
        if classification is None:
            decision, why = self._classification_decision(conn, task["id"], epoch, info)
            classification = self.ledger.record_classification(
                self.board, block_event_id, task["id"], trigger_kind=info["trigger_kind"],
                trigger_event_id=info.get("trigger_event_id"), run_id=info.get("run_id"),
                failure_class=info.get("failure_class"), class_source=info["class_source"],
                decision=decision, now=self.now_fn(),
            )
        if classification.get("decision") == "recovery":
            # A replay after a crash: if the Recovery row already exists this block event is
            # resolved; never turn an active Recovery into a Decision.
            if self.ledger.recovery_for_block(self.board, block_event_id) is None:
                self._ensure_recovery_card(conn, task["id"], block_event_id, info, epoch, stats)
            return True
        if self.ledger.decision(self.board, task["id"], block_event_id) is None:
            self._ensure_decision_for_original(
                conn, event, task["id"], event_id=block_event_id, block_event_id=block_event_id,
                trigger_kind=classification.get("trigger_kind") or info["trigger_kind"],
                trigger_event_id=classification.get("trigger_event_id") or info.get("trigger_event_id"),
                failure_class=classification.get("failure_class") or info.get("failure_class"),
                class_source=classification.get("class_source") or info["class_source"],
                superseded=False, reason="classified transient without an eligible Recovery", stats=stats,
            )
        return True

    # -- terminal review consumer cursor ------------------------------------------------------

    def _review_pass(self, conn, stats: dict) -> None:
        board = self.board
        cursor = self.ledger.cursor(board, "review")
        while True:
            event = conn.execute("SELECT * FROM task_events WHERE id>? ORDER BY id LIMIT 1",
                                 (cursor,)).fetchone()
            if event is None:
                break
            event_id = int(event["id"])
            result = self._handle_review_event(conn, event, stats)
            if result == "wait":
                break
            # "advance" only after the durable result exists; exceptions leave the cursor here.
            self.ledger.save_cursor(board, "review", event_id, now=self.now_fn())
            cursor = event_id

    def _handle_review_event(self, conn, event, stats: dict) -> str:
        payload = _payload(event)
        task = self._task(conn, event["task_id"])
        if task is None:
            return "advance"
        recovery_row = self.ledger.recovery_for_task(self.board, task["id"])
        if recovery_row is not None:
            if recovery_row["outcome"] is not None:
                return "advance"
            if task["status"] in ("done", "blocked", "archived"):
                self._process_recovery_outcome(conn, recovery_row, task, event, stats)
            return "advance"
        if _is_recovery_marker(task):
            # A Recovery card whose ledger row is missing: wait for the Recovery stream to
            # repair it (or for the next supervisor tick); never advance past a missing result.
            if task["status"] in ("done", "blocked", "archived"):
                return "wait"
            return "advance"
        if event["kind"] == "gave_up":
            return self._handle_gave_up_review(conn, event, task, stats)
        if event["kind"] == "blocked" and payload.get("classified_in_place"):
            kind = payload.get("kind")
            if kind == "needs_input":
                if _is_decision_marker(task):
                    return "advance"
                return self._handle_classified_needs_input_review(conn, event, task, stats)
            if kind == "transient":
                if self.ledger.decision(self.board, task["id"], int(event["id"])) is not None:
                    return "advance"
                if task["status"] == "blocked" and task["block_kind"] == "transient":
                    if self.ledger.recovery_for_block(self.board, int(event["id"])) is None:
                        return "wait"  # creation result not durable yet
                return "advance"
        return "advance"

    def _handle_gave_up_review(self, conn, event, task, stats: dict) -> str:
        event_id = int(event["id"])
        if _is_decision_marker(task):
            return "advance"
        latest_gave_up = self._latest_event(conn, task["id"], "gave_up")
        if latest_gave_up is None or int(latest_gave_up["id"]) != event_id:
            return "advance"  # superseded by a newer stop event, handled later
        if task["status"] != "blocked" or task["current_run_id"] is not None:
            return "advance"  # work resumed after this stop
        resumed = self._events_since(conn, task["id"], event_id,
                                     ("unblocked", "claimed", "completed", "archived", "started"))
        if resumed:
            return "advance"
        latest_block = self._latest_event(conn, task["id"], "blocked")
        classification_event = None
        if latest_block is not None and int(latest_block["id"]) > event_id:
            block_payload = _payload(latest_block)
            if block_payload.get("classified_in_place"):
                classification_event = latest_block
        if classification_event is not None:
            payload = _payload(classification_event)
            kind = payload.get("kind")
            if kind == "needs_input":
                return self._handle_classified_needs_input_review(conn, classification_event, task, stats)
            if kind == "transient":
                block_id = int(classification_event["id"])
                if self.ledger.recovery_for_block(self.board, block_id) is not None:
                    return "advance"  # Recovery stream owns it
                if self.ledger.decision(self.board, task["id"], block_id) is not None:
                    return "advance"
                return "wait"  # classification durable, Recovery creation not yet
            return "advance"
        if task["block_kind"] is None:
            return "wait"  # not classified yet; the supervisor classifies before review next tick
        info = self._stop_evidence(conn, task["id"])
        if task["block_kind"] == "transient":
            existing = next(
                (row for row in self.ledger.recoveries_for_original(self.board, task["id"])
                 if row["trigger_event_id"] == event_id), None,
            )
            if existing is not None:
                return "advance"
        use_original = task["block_kind"] in ("needs_input", "capability") and not _is_recovery_marker(task)
        self._ensure_decision_for_original(
            conn, event, task["id"], event_id=event_id, block_event_id=None,
            trigger_kind="gave_up", trigger_event_id=event_id,
            failure_class=info.get("failure_class"), class_source=info["class_source"],
            superseded=not use_original, reason="typed gave_up", stats=stats,
            use_original=use_original,
        )
        return "advance"

    def _handle_classified_needs_input_review(self, conn, event, task, stats: dict) -> str:
        event_id = int(event["id"])
        if task["created_by"] == rec.RECOVERY_MARKER:
            return "advance"
        if task["status"] != "blocked" or task["block_kind"] != "needs_input" or task["current_run_id"] is not None:
            return "advance"
        latest = self._latest_event(conn, task["id"], "blocked")
        if latest is None or int(latest["id"]) != event_id:
            return "advance"
        if self.ledger.decision(self.board, task["id"], event_id) is not None:
            return "advance"
        classified = self.ledger.classification(self.board, event_id) or {}
        info = self._stop_evidence(conn, task["id"])
        self._ensure_decision_for_original(
            conn, event, task["id"], event_id=event_id, block_event_id=event_id,
            trigger_kind=classified.get("trigger_kind") or info["trigger_kind"],
            trigger_event_id=classified.get("trigger_event_id") or info.get("trigger_event_id"),
            failure_class=classified.get("failure_class") if "failure_class" in classified else info.get("failure_class"),
            class_source=classified.get("class_source") or info["class_source"],
            superseded=False, reason="classified needs_input", stats=stats,
        )
        return "advance"

    # -- Decisions ----------------------------------------------------------------------------

    def _decision_body(self, original, *, event_id: int, trigger_kind: str, trigger_event_id: int | None,
                       failure_class: str | None, class_source: str | None, reason: str) -> str:
        lines = [
            "A stopped Board card needs your decision.",
            f"Original card: {original['id']} on board {self.board}",
            f"Decision event: {event_id}; trigger: {trigger_kind} #{trigger_event_id}; "
            f"failure class: {failure_class or 'unknown'} ({class_source or 'unknown'})",
        ]
        if reason:
            lines.append(f"Reason: {clean_text(reason, 300)}")
        lines.append(
            f"The supervisor did not restart {original['id']}. Answer here, then unblock or close the "
            "original card as appropriate."
        )
        return "\n".join(lines)

    def _ensure_decision_for_original(self, conn, event_or_task, original_id: str, *, event_id: int,
                                      block_event_id: int | None, trigger_kind: str,
                                      trigger_event_id: int | None, failure_class: str | None,
                                      class_source: str | None, superseded: bool, reason: str,
                                      stats: dict, use_original: bool | None = None) -> dict:
        existing = self.ledger.decision(self.board, original_id, event_id)
        original = self._task(conn, original_id)
        if existing is not None:
            return existing
        if original is None:
            raise RuntimeError(f"card {original_id} vanished before its Decision was recorded")
        if use_original is None:
            use_original = (original["status"] == "blocked" and original["block_kind"] in ("needs_input", "capability")
                            and original["current_run_id"] is None and not _is_decision_marker(original)
                            and not _is_recovery_marker(original))
        kb = wr._kanban()
        if use_original:
            decision_task_id = original_id
            new_card = False
        else:
            idem = f"{rec.DECISION_PREFIX}{self.board}:{original_id}:{event_id}"
            existing_card = conn.execute(
                "SELECT id, status FROM tasks WHERE idempotency_key=? ORDER BY created_at DESC LIMIT 1", (idem,)
            ).fetchone()
            if existing_card is not None:
                decision_task_id = existing_card["id"]
                new_card = True
            else:
                title = clean_text(f"Decision needed: {original['title']}", 200)
                body = self._decision_body(original, event_id=event_id, trigger_kind=trigger_kind,
                                           trigger_event_id=trigger_event_id, failure_class=failure_class,
                                           class_source=class_source, reason=reason)
                decision_task_id = kb.create_task(
                    conn, title=title, body=body, assignee=None, created_by=rec.RECOVERY_MARKER,
                    creator_task_id=original_id, workspace_kind="scratch", idempotency_key=idem,
                )
                kb.block_task(conn, decision_task_id, kind="needs_input",
                              reason=clean_text(f"Decision for {original_id}: {reason or 'needs your input'}", 500))
                new_card = True
                stats["decisions"] = stats.get("decisions", 0) + 1
        row = self.ledger.insert_decision(
            self.board, original_id, event_id, block_event_id=block_event_id,
            trigger_kind=trigger_kind, trigger_event_id=trigger_event_id,
            failure_class=failure_class, class_source=class_source,
            decision_task_id=decision_task_id, new_card=new_card, superseded=superseded,
            now=self.now_fn(),
        )
        self._append_event_once(conn, original_id, "recovery_decision", {
            "decision_task_id": decision_task_id, "event_id": event_id,
            "block_event_id": block_event_id, "trigger_kind": trigger_kind,
            "trigger_event_id": trigger_event_id, "failure_class": failure_class,
            "class_source": class_source, "new_card": new_card, "kind": "needs_input",
        })
        if new_card:
            self._append_event_once(conn, decision_task_id, "decision_opened", {
                "original_task_id": original_id, "event_id": event_id,
                "block_event_id": block_event_id, "trigger_kind": trigger_kind,
                "trigger_event_id": trigger_event_id, "failure_class": failure_class,
                "class_source": class_source,
            })
        return row

    # -- Recovery outcomes --------------------------------------------------------------------

    def _process_recovery_outcome(self, conn, recovery_row: dict, task, event, stats: dict) -> None:
        block_event_id = int(recovery_row["block_event_id"])
        outcome = None
        reason = ""
        evidence = None
        completion_event_id = None
        if task["status"] == "done":
            completion = self._latest_event(conn, task["id"], "completed")
            completion_event_id = int(completion["id"]) if completion is not None else None
            latest_run = conn.execute("SELECT * FROM task_runs WHERE task_id=? ORDER BY id DESC LIMIT 1",
                                      (task["id"],)).fetchone()
            run_id = completion["run_id"] if completion is not None and completion["run_id"] is not None else (
                latest_run["id"] if latest_run is not None else None
            )
            evidence = self.ledger.passed_verification(self.board, task["id"], run_id)
            if evidence is None and completion_event_id is not None:
                payload = _payload(completion)
                completion_run = payload.get("run_id") if isinstance(payload, dict) else None
                if completion_run is not None:
                    evidence = self.ledger.passed_verification(self.board, task["id"], int(completion_run))
            if evidence:
                outcome = "success"
                reason = "probe test passed"
            else:
                outcome = "unverified"
                reason = "Recovery completed without a passing probe verification"
        elif task["status"] == "archived":
            outcome = "archived"
            reason = "Recovery card archived before success"
        elif task["status"] == "blocked":
            outcome = "failed"
            reason = "Recovery card stopped before success"
        else:
            return
        self.ledger.fail_reserved_attempts(self.board, task["id"],
                                           verification="unverified" if outcome == "unverified" else "failed",
                                           now=self.now_fn())
        if outcome == "success":
            self._handle_recovery_success(conn, recovery_row, task, completion_event_id, evidence,
                                          stats)
            return
        decision = self._ensure_decision_for_original(
            conn, task, recovery_row["original_task_id"], event_id=block_event_id,
            block_event_id=block_event_id, trigger_kind=recovery_row["trigger_kind"],
            trigger_event_id=recovery_row["trigger_event_id"],
            failure_class=recovery_row["failure_class"], class_source=recovery_row["class_source"],
            superseded=False, reason=reason, stats=stats,
        )
        self.ledger.finish_recovery(
            self.board, block_event_id, outcome, outcome_reason=reason,
            verification_evidence=evidence, completion_event_id=completion_event_id,
            decision_task_id=decision["decision_task_id"], unblocked=0, now=self.now_fn(),
        )

    def _handle_recovery_success(self, conn, recovery_row: dict, recovery_task, completion_event_id: int | None,
                                 evidence: str | None, stats: dict) -> None:
        board = self.board
        block_event_id = int(recovery_row["block_event_id"])
        original_id = recovery_row["original_task_id"]
        original = self._task(conn, original_id)
        kb = wr._kanban()
        unblocked = 0
        outcome_reason = "probe test passed"
        if original is not None:
            latest_block = self._latest_event(conn, original_id, "blocked")
            still_current = (
                original["status"] == "blocked" and original["current_run_id"] is None
                and original["block_kind"] == "transient"
                and latest_block is not None and int(latest_block["id"]) == block_event_id
            )
            intent = int(recovery_row.get("unblocked") or 0)
            if still_current and intent in (0, -1):
                if intent == 0:
                    # Intent marker lets a crash after the native unblock finish without a second one.
                    self.ledger.update_recovery(board, block_event_id, unblocked=-1)
                ok = kb.unblock_task(conn, original_id)
                if ok:
                    unblocked = 1
                    self._append_event_once(conn, original_id, "recovery_unblocked", {
                        "recovery_task_id": recovery_task["id"], "block_event_id": block_event_id,
                        "completion_event_id": completion_event_id, "failure_class": recovery_row["failure_class"],
                    })
                    self.ledger.update_recovery(board, block_event_id, unblocked=1)
                else:
                    self.ledger.update_recovery(board, block_event_id, unblocked=0)
            elif intent == -1 and not still_current:
                # We had announced the unblock just before a crash; the Board now shows it done
                # if an unblock event followed the block. Never unblock a second time.
                unblocked = 1
                self.ledger.update_recovery(board, block_event_id, unblocked=1)
                outcome_reason = "probe test passed; original unblocked once"
            else:
                # The block event is no longer current (or already unblocked by a person).
                unblocked = int(recovery_row.get("unblocked") or 0)
                if unblocked < 0:
                    unblocked = 0
                outcome_reason = "probe test passed; original block event no longer current, no unblock"
        else:
            outcome_reason = "probe test passed; original card missing"
        self.ledger.finish_recovery(
            board, block_event_id, "success", outcome_reason=outcome_reason,
            verification_evidence=evidence or "", completion_event_id=completion_event_id,
            unblocked=unblocked, now=self.now_fn(),
        )
        stats["recoveries_succeeded"] = stats.get("recoveries_succeeded", 0) + 1

    # -- Triage routing -----------------------------------------------------------------------

    def _default_decompose(self, board: str, task_id: str) -> dict:
        from hermes_cli import kanban_decompose as decomp
        from hermes_cli.kanban_db import scoped_current_board

        with scoped_current_board(board):
            outcome = decomp.decompose_task(task_id, author=rec.RECOVERY_MARKER, timeout=DEFAULT_TIMEOUT)
        return {
            "ok": bool(outcome.ok), "reason": getattr(outcome, "reason", "") or "",
            "fanout": bool(getattr(outcome, "fanout", False)),
            "child_ids": list(getattr(outcome, "child_ids", []) or []),
        }

    def _triage_pass(self, conn, stats: dict) -> None:
        if not self.policy.triage_enabled:
            return
        if not self.auto_decompose_gate():
            stats["triage_skipped"] = "native-auto-decompose-enabled"
            return
        rows = conn.execute("SELECT * FROM tasks WHERE status='triage' ORDER BY created_at, id").fetchall()
        for task in rows:
            task_id = task["id"]
            if task["created_by"] == rec.RECOVERY_MARKER:
                continue
            latest = self._latest_event(conn, task_id)
            if latest is None:
                continue
            event_id = int(latest["id"])
            if self.ledger.triage_seen(self.board, task_id, event_id) is not None:
                continue
            if latest["kind"] == "block_loop_detected":
                self.ledger.record_triage(self.board, task_id, event_id, "skipped_block_loop",
                                          "latest event is block_loop_detected", now=self.now_fn())
                stats["triage_skipped_block_loop"] = stats.get("triage_skipped_block_loop", 0) + 1
                continue
            result = self.decomposer(self.board, task_id) if self.decomposer else self._default_decompose(self.board, task_id)
            if isinstance(result, bool):
                result = {"ok": result, "reason": ""}
            ok = bool(result.get("ok")) if isinstance(result, dict) else bool(getattr(result, "ok", False))
            reason = result.get("reason", "") if isinstance(result, dict) else str(getattr(result, "reason", ""))
            outcome = "decomposed" if ok else "failed"
            self.ledger.record_triage(self.board, task_id, event_id, outcome, clean_text(reason, 200),
                                      now=self.now_fn())
            if ok:
                stats["triage_decomposed"] = stats.get("triage_decomposed", 0) + 1
            else:
                stats["triage_failed"] = stats.get("triage_failed", 0) + 1

    # -- tick ---------------------------------------------------------------------------------

    def reconcile(self, conn) -> dict:
        stats = {"cursors_reconciled": 0, "missing_recoveries": 0}
        max_event_id = self._max_event_id(conn)
        for stream in ("recovery", "review"):
            cursor = self.ledger.cursor(self.board, stream)
            if cursor > max_event_id:
                self.ledger.save_cursor(self.board, stream, max_event_id, now=self.now_fn())
                stats["cursors_reconciled"] += 1
        for card in self.ledger.cards(self.board):
            self._sync_epoch(conn, card["task_id"])
        for recovery_row in self.ledger.recoveries_for_board(self.board):
            if recovery_row["outcome"] is not None:
                continue
            task = self._task(conn, recovery_row["recovery_task_id"])
            if task is None:
                self.ledger.finish_recovery(
                    self.board, int(recovery_row["block_event_id"]), "missing",
                    outcome_reason="Recovery card absent from Board; Board wins", unblocked=0,
                    now=self.now_fn(),
                )
                stats["missing_recoveries"] += 1
        return stats

    def run_tick(self) -> dict:
        stats: dict[str, Any] = {
            "classified": 0, "recoveries_created": 0, "recoveries_succeeded": 0,
            "decisions": 0, "triage_decomposed": 0, "triage_failed": 0,
            "triage_skipped_block_loop": 0,
        }
        with wr.board_lock(self.board):
            conn = self._conn()
            try:
                stats.update(self.reconcile(conn))
                self._classify_candidates(conn, stats)
                self._recovery_pass(conn, stats)
                self._review_pass(conn, stats)
                self._triage_pass(conn, stats)
                self.ledger.mark_successful_run(self.now_fn())
                stats["last_successful_run"] = self.ledger.last_successful_run()
            finally:
                conn.close()
        return stats


# -- worker tool handlers ---------------------------------------------------------------------


class RefusedRecovery(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _worker_context(policy: rec.RecoveryPolicy, ledger: rec.RecoveryLedger,
                    env: Mapping[str, str] | None = None) -> tuple[Supervisor, str, int, str]:
    environ = os.environ if env is None else env
    board = str(environ.get("HERMES_KANBAN_BOARD") or policy.board).strip()
    if board not in policy.boards:
        raise RefusedRecovery("board_not_allowed", "this board is outside recovery.boards")
    task_id = str(environ.get("HERMES_KANBAN_TASK") or "").strip()
    run_raw = str(environ.get("HERMES_KANBAN_RUN_ID") or "").strip()
    db_raw = str(environ.get("HERMES_KANBAN_DB") or "").strip()
    if not task_id or not run_raw.isdigit():
        raise RefusedRecovery("not_recovery_worker", "missing worker task or run identity")
    if not db_raw:
        raise RefusedRecovery("not_recovery_worker", "missing board database identity")
    expected = wr._expected_board_path(board)
    if Path(db_raw).expanduser().resolve() != expected.resolve():
        raise RefusedRecovery("not_recovery_worker", "worker board database does not match this Board")
    supervisor = Supervisor(policy, ledger=ledger, board=board, board_db=expected)
    return supervisor, task_id, int(run_raw), board


def _worker_recovery_row(supervisor: Supervisor, task_id: str, run_id: int, board: str) -> tuple[dict, Any]:
    conn = supervisor._conn()
    try:
        task = supervisor._task(conn, task_id)
        if task is None:
            raise RefusedRecovery("not_recovery_worker", "card not found on this Board")
        if task["created_by"] != rec.RECOVERY_MARKER:
            raise RefusedRecovery("not_recovery_worker", "card was not created by recovery-supervisor")
        if task["status"] != "running" or task["current_run_id"] != run_id:
            raise RefusedRecovery("not_recovery_worker", "worker is not the current run of this card")
        row = supervisor.ledger.recovery_for_task(board, task_id)
        if row is None:
            raise RefusedRecovery("not_recovery_worker", "card is not a Recovery in the ledger")
        return row, task
    finally:
        conn.close()


def make_handlers(supervisor_factory: Callable[[Mapping[str, str]], tuple[Supervisor, str, int, str]],
                  env: Mapping[str, str] | None = None) -> dict[str, Callable[..., dict]]:
    """Tool handlers bound to one policy/ledger; env can be pinned by tests."""

    def attempt(probe: str = "", intervention: str = "", turn_id: str = "", operation_id: str = "",
                **_: Any) -> dict:
        try:
            supervisor, task_id, run_id, board = supervisor_factory(env)
            row, _task = _worker_recovery_row(supervisor, task_id, run_id, board)
            if row["outcome"] is not None:
                return {"ok": False, "code": "recovery_closed", "error": "this Recovery is already closed"}
            probe_text = clean_text(probe, 300)
            intervention_text = clean_text(intervention, 600)
            if not probe_text or not intervention_text:
                return {"ok": False, "code": "bad_parameters", "error": "probe and intervention are required"}
            turn_key = clean_text(turn_id, 80)
            if not turn_key or "/" in turn_key:
                return {"ok": False, "code": "bad_parameters", "error": "turn_id is required"}
            op = clean_text(operation_id, 160) or f"attempt:{board}:{task_id}:{run_id}:{turn_key}"
            result = supervisor.ledger.reserve_attempt(
                board, task_id, run_id, turn_key, operation_id=op, probe=probe_text,
                intervention=intervention_text, attempts_per_class=supervisor.policy.attempts_per_class,
                total_attempts=supervisor.policy.total_attempts, now=supervisor.now_fn(),
            )
            if result.get("ok"):
                attempt_row = result["attempt"]
                conn = supervisor._conn()
                try:
                    supervisor._append_event_once(conn, task_id, "recovery_attempt", {
                        "attempt_id": attempt_row["attempt_id"], "run_id": run_id,
                        "turn_key": turn_key, "probe": probe_text, "intervention": intervention_text,
                        "attempts_used": result.get("attempts_used"),
                        "attempts_left": result.get("attempts_left"),
                        "total_left": result.get("total_left"),
                    }, run_id=run_id)
                finally:
                    conn.close()
            return result
        except RefusedRecovery as exc:
            return {"ok": False, "code": exc.code, "error": exc.message}

    def verify(passed: Any = None, evidence: str = "", **_: Any) -> dict:
        try:
            supervisor, task_id, run_id, board = supervisor_factory(env)
            row, _task = _worker_recovery_row(supervisor, task_id, run_id, board)
            if row["outcome"] is not None:
                return {"ok": False, "code": "recovery_closed", "error": "this Recovery is already closed"}
            if not isinstance(passed, bool):
                return {"ok": False, "code": "bad_parameters", "error": "passed must be true or false"}
            evidence_text = clean_text(evidence, 500)
            if not evidence_text:
                return {"ok": False, "code": "bad_parameters", "error": "evidence is required"}
            result = supervisor.ledger.record_verification(
                board, task_id, run_id, passed=passed, evidence=evidence_text, now=supervisor.now_fn(),
            )
            if result.get("ok"):
                attempt_row = result["attempt"]
                conn = supervisor._conn()
                try:
                    supervisor._append_event_once(conn, task_id, "recovery_verification", {
                        "attempt_id": attempt_row["attempt_id"], "run_id": run_id,
                        "passed": passed, "evidence": evidence_text,
                    }, run_id=run_id)
                finally:
                    conn.close()
            return result
        except RefusedRecovery as exc:
            return {"ok": False, "code": exc.code, "error": exc.message}

    return {"recovery_attempt": attempt, "recovery_verify": verify}


def build_policy_handlers(policy: rec.RecoveryPolicy, ledger: rec.RecoveryLedger,
                          env: Mapping[str, str] | None = None) -> dict[str, Callable[..., dict]]:
    def factory(env_map: Mapping[str, str] | None = None) -> tuple[Supervisor, str, int, str]:
        return _worker_context(policy, ledger, env if env is not None else env_map)

    return make_handlers(factory, env)


def _profile_policy() -> rec.RecoveryPolicy | None:
    try:
        from hermes_cli.config import load_config_readonly

        config = load_config_readonly() or {}
        entry = ((config.get("plugins") or {}).get("entries") or {}).get("hermes-bot-harness") or {}
        settings = entry.get("settings") if isinstance(entry, dict) else None
        settings = settings if isinstance(settings, dict) else {}

        def get_config(key: str, default: Any = None) -> Any:
            if key in settings:
                return settings.get(key)
            legacy = entry.get("config") if isinstance(entry, dict) else None
            if isinstance(legacy, dict) and key in legacy:
                return legacy.get(key)
            return default

        return rec.policy_from_settings(get_config, "hermesbot")
    except Exception as exc:  # pragma: no cover - live cron guard
        LOGGER.error("recovery supervisor could not read profile config: %s", type(exc).__name__)
        return None


def cron_main() -> int:
    """Native cron entry: run one tick per configured Board, print one JSON line."""
    policy = _profile_policy()
    if policy is None:
        print(json.dumps({"ok": False, "reason": "config_unavailable"}))
        return 1
    if not policy.enabled:
        print(json.dumps({"ok": True, "enabled": False, "boards": []}))
        return 0
    ledger = rec.RecoveryLedger(ledger_path(policy.profile))
    results: dict[str, Any] = {}
    ok_all = True
    for board in policy.boards:
        try:
            results[board] = Supervisor(policy, ledger=ledger, board=board).run_tick()
        except Exception as exc:
            LOGGER.exception("recovery supervisor tick failed on %s", board)
            results[board] = {"ok": False, "error": type(exc).__name__}
            ok_all = False
    print(json.dumps({"ok": ok_all, "enabled": True, "boards": results,
                      "last_successful_run": ledger.last_successful_run()}, sort_keys=True))
    return 0 if ok_all else 1
