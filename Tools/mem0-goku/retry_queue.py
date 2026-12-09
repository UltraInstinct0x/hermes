"""A small per-profile file queue for memory writes that failed for a reason worth retrying.

One JSON object per line, file mode 0600 in a 0700 folder under the Hermes root. Bounded by
count and age, and each entry gives up after ``max_attempts`` with exponential backoff. Every
mutation holds an exclusive ``flock``; draining also holds a second, non-blocking lock so only
one process drains a profile's queue at a time (a gateway and a CLI can share a profile).

The queue holds the write itself (it has to, to resend it), so the file is private and nothing
in it is ever logged: log lines carry counts and status codes only.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

logger = logging.getLogger(__name__)

OK, RETRY, DROP = "ok", "retry", "drop"
BACKOFF_BASE_SECS = 30
BACKOFF_MAX_SECS = 3600


class RetryQueue:
    def __init__(self, path: Path, *, max_entries: int = 200, max_age_secs: float = 7 * 86400,
                 max_attempts: int = 12, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.max_entries = max_entries
        self.max_age_secs = max_age_secs
        self.max_attempts = max_attempts
        self._clock = clock

    # -- file helpers ------------------------------------------------------------------------

    def _ensure_dir(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)

    @contextmanager
    def _locked(self, suffix: str = ".lock", blocking: bool = True) -> Iterator[bool]:
        self._ensure_dir()
        fd = os.open(str(self.path) + suffix, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
                return
            yield True
        finally:
            os.close(fd)

    def _load(self) -> list:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        entries = []
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and isinstance(entry.get("op"), dict):
                entries.append(entry)
        return entries

    def _save(self, entries: list) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            for entry in entries:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def _bounded(self, entries: list) -> list:
        now = self._clock()
        fresh = [e for e in entries if now - float(e.get("created", now)) <= self.max_age_secs]
        dropped = len(entries) - len(fresh)
        if len(fresh) > self.max_entries:
            dropped += len(fresh) - self.max_entries
            fresh = fresh[-self.max_entries:]
        if dropped:
            logger.warning("mem0-goku: dropped %d queued memory writes (too old or queue full)", dropped)
        return fresh

    # -- public ------------------------------------------------------------------------------

    def push(self, op: dict) -> None:
        """Queue one write for a later retry. Never raises."""
        try:
            with self._locked():
                entries = self._load()
                now = self._clock()
                entries.append({"id": uuid.uuid4().hex, "created": now, "attempts": 0,
                                "next_at": now + BACKOFF_BASE_SECS, "op": op})
                entries = self._bounded(entries)
                self._save(entries)
            logger.info("mem0-goku: queued a memory write for retry (%d waiting)", len(entries))
        except Exception as e:
            logger.warning("mem0-goku: could not queue a memory write: %s", type(e).__name__)

    def __len__(self) -> int:
        try:
            with self._locked():
                return len(self._load())
        except Exception:
            return 0

    def has_due(self) -> bool:
        try:
            if not self.path.exists() or self.path.stat().st_size == 0:
                return False
            with self._locked():
                now = self._clock()
                return any(float(e.get("next_at", 0)) <= now for e in self._load())
        except Exception:
            return False

    def drain(self, send: Callable[[dict], str], *, budget: int = 5) -> dict:
        """Resend up to ``budget`` due writes. ``send(op)`` returns OK, RETRY or DROP."""
        counts = {OK: 0, RETRY: 0, DROP: 0}
        try:
            with self._locked(".drain.lock", blocking=False) as got:
                if not got:
                    return counts
                for _ in range(budget):
                    with self._locked():
                        entries = self._bounded(self._load())
                        self._save(entries)
                        now = self._clock()
                        due = next((e for e in entries if float(e.get("next_at", 0)) <= now), None)
                    if due is None:
                        break
                    try:
                        outcome = send(due["op"])
                    except Exception:
                        outcome = RETRY
                    with self._locked():
                        entries = self._load()
                        for entry in entries:
                            if entry.get("id") != due["id"]:
                                continue
                            if outcome == RETRY:
                                entry["attempts"] = int(entry.get("attempts", 0)) + 1
                                delay = min(BACKOFF_BASE_SECS * (2 ** entry["attempts"]), BACKOFF_MAX_SECS)
                                entry["next_at"] = self._clock() + delay
                                if entry["attempts"] >= self.max_attempts:
                                    outcome = DROP
                            break
                        if outcome in (OK, DROP):
                            entries = [e for e in entries if e.get("id") != due["id"]]
                        self._save(entries)
                    counts[outcome] += 1
                    if outcome == RETRY:
                        break  # the server is still failing; try again later
        except Exception as e:
            logger.warning("mem0-goku: retry drain failed: %s", type(e).__name__)
        if counts[OK] or counts[DROP]:
            logger.info("mem0-goku: retried queued memory writes: %d sent, %d given up", counts[OK], counts[DROP])
        return counts
