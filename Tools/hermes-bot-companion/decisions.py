"""Append-only decisions log: what the companion decided and why, without any message content.

`<profile>/companion/proactivity/decisions.log`, one JSON object per line, newest last:

  {"ts": "2026-10-10T04:15:30+03:00", "t": 1791594930.1, "pid": 123, "kind": "wake_claimed", ...}

Only allow-listed field names are written and every value is a short scalar (strings are
clipped, nothing nested), so a prompt, a reply or a provider error cannot end up here by
accident. Lanes already return short, safe `detail` strings; replies are logged by length only.
Size-capped rotation: decisions.log -> .1 -> .2 -> .3 (oldest dropped), about 1 MiB in total.
Logging never raises: a full disk must not stop a check-in or break the CLI. Each line is also
sent to the `hermes_bot_companion` logger at INFO (so it reaches agent.log), as `key=value`.

Read it with:  tail -n 50 <profile>/companion/proactivity/decisions.log | jq -c .
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

FILE_NAME = "decisions.log"
MAX_BYTES = 256 * 1024
KEEP = 3
_MAX_STR = 80
LOGGER = logging.getLogger("hermes_bot_companion")

FIELDS = frozenset({
    "action", "reason", "retry_at", "nudges", "elapsed_s", "lane", "status", "wake_id",
    "delivery_id", "detail", "reply_len", "silent", "useful", "verdict_action", "trigger",
    "events", "count", "wakes_today", "changed", "armed", "profile", "task", "model", "tokens",
    "stamped", "hidden_rows", "issues", "issue_id", "outcome",
})


def _scalar(value):
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return round(value, 3)
    if isinstance(value, (list, tuple)):  # e.g. changed setting names
        return ",".join(str(v)[:24] for v in list(value)[:12])
    return str(value).replace("\n", " ").replace("\r", " ")[:_MAX_STR]


def clean(fields: dict) -> dict:
    """Allow-listed keys only, scalar values only."""
    return {k: _scalar(v) for k, v in fields.items() if k in FIELDS}


def summarize(records: list[dict]) -> dict:
    """The funnel the owner measured by hand on 2026-10-13, from the log alone:
    how many wakes came due, what stopped each one, and what reached the chat."""
    def count(kind, **match):
        return sum(1 for r in records if r.get("kind") == kind and all(r.get(k) == v for k, v in match.items()))

    waits: dict[str, int] = {}
    for r in records:
        if r.get("kind") == "decision" and r.get("action") == "wait":
            waits[str(r.get("reason"))] = waits.get(str(r.get("reason")), 0) + 1
    deliveries: dict[str, int] = {}
    for r in records:
        if r.get("kind") == "delivery":
            deliveries[str(r.get("status"))] = deliveries.get(str(r.get("status")), 0) + 1
    return {
        "lines": len(records),
        "due": count("decision", action="wake", reason="due"),
        "issue_changed": count("decision", action="wake", reason="issue_changed"),
        "skipped_not_worth_waking": count("wake_skipped", reason="not_worth_waking"),
        "skipped_appraisal_error": count("wake_skipped", reason="appraisal_error"),
        "appraisal_malformed": count("appraisal", reason="malformed"),
        "appraisal_fail_open": count("appraisal_fail_open"),
        "lane_blocked": count("lane_blocked"),
        "claimed": count("wake_claimed"),
        "deliveries": deliveries,
        "lost": count("wake_lost"),
        "released": count("wake_released"),
        "dropped": count("wake_dropped"),
        "issues_told": count("issues_told"),
        "quiet_explained": count("quiet_explained"),
        "explain_pending": count("explain_pending"),
        "waits_entered": waits,
    }


class DecisionLog:
    def __init__(self, directory: Path, *, clock=time.time, max_bytes: int = MAX_BYTES, keep: int = KEEP):
        self.dir, self.clock, self.max_bytes, self.keep = Path(directory), clock, max_bytes, keep
        self.path = self.dir / FILE_NAME

    def write(self, kind: str, **fields) -> None:
        try:
            now = self.clock()
            stamp = datetime.fromtimestamp(now, timezone.utc).astimezone().isoformat(timespec="seconds")
            record = {"ts": stamp, "t": round(now, 1), "pid": os.getpid(),
                      "kind": str(kind)[:_MAX_STR], **clean(fields)}
            line = json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n"
            shown = " ".join(f"{k}={v}" for k, v in record.items()
                             if k not in ("ts", "t", "pid") and v not in (None, ""))
            LOGGER.info("companion %s", shown)
            self._append(line)
        except Exception:
            pass

    def _append(self, line: str) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.dir.is_symlink() or self.path.is_symlink():
            return
        lock = os.open(self.dir / "decisions.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                if self.path.stat().st_size + len(line) > self.max_bytes:
                    self._rotate()
            except FileNotFoundError:
                pass
            fd = os.open(self.path, os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW, 0o600)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
        finally:
            os.close(lock)

    def read(self, since: float = 0.0) -> list[dict]:
        """Every readable line at or after `since` (epoch seconds), oldest first, across rotations."""
        records = []
        for index in range(self.keep, -1, -1):
            path = self.path if index == 0 else self.path.with_name(f"{FILE_NAME}.{index}")
            try:
                if path.is_symlink():
                    continue
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            for line in text.splitlines():
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict) and float(record.get("t", 0) or 0) >= since:
                    records.append(record)
        return records

    def _rotate(self) -> None:
        for index in range(self.keep, 0, -1):
            src = self.path if index == 1 else self.path.with_name(f"{FILE_NAME}.{index - 1}")
            if src.exists():
                os.replace(src, self.path.with_name(f"{FILE_NAME}.{index}"))
