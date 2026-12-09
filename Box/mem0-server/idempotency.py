"""Idempotent ``POST /memories``: an ``Idempotency-Key`` claimed in Postgres before the add runs.

The failure this prevents: the client's request timed out while the server was still finishing
the add, so the client retries and the fact is stored twice. Keys live in the app database (not
in process memory), because a restart is exactly when clients retry.

- First request with a key: the key is claimed (``pending``), the add runs, and the claim becomes
  ``done`` holding the result's ids and events. No memory text is stored.
- Same key again after it is done: the stored result is replayed; nothing is added.
- Same key while the first is still running: 409 ``idempotency_in_progress``, so the client
  retries later. A claim untouched for ``LEASE`` (a crashed worker) can be taken over.
- The add fails: the claim is released, so the retry runs the add again.
- Same key, different body: 422 ``idempotency_key_reused``.
- Keys expire after ``TTL`` (24 hours) and are pruned as new ones arrive.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError

from models import IdempotencyKey

logger = logging.getLogger(__name__)

TTL = timedelta(hours=24)
LEASE = timedelta(minutes=5)
PRUNE_EVERY_SECS = 600
KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,200}$")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    # SQLite (tests) hands back naive datetimes; Postgres returns aware ones.
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def request_hash(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def stored_result(result: Any) -> dict:
    """What a replay returns: ids, events and links. Never the memory text."""
    rows = result.get("results") if isinstance(result, dict) else None
    keep = ("id", "event", "linked_memory_ids", "supersedes", "carried")
    return {"results": [{k: r[k] for k in keep if k in r} for r in rows or [] if isinstance(r, dict)]}


@dataclass
class Claim:
    kind: str  # "new" | "replay" | "in_progress" | "mismatch"
    result: Optional[dict] = None


class IdempotencyStore:
    def __init__(self, session_factory: Callable, *, clock: Callable[[], datetime] = _utcnow):
        self._session_factory = session_factory
        self._clock = clock
        self._last_prune = 0.0

    def _prune(self, session, now: datetime) -> None:
        if time.monotonic() - self._last_prune < PRUNE_EVERY_SECS:
            return
        self._last_prune = time.monotonic()
        session.execute(delete(IdempotencyKey).where(IdempotencyKey.created_at < now - TTL))
        session.commit()

    def claim(self, key: str, body_hash: str) -> Claim:
        now = self._clock()
        with self._session_factory() as session:
            self._prune(session, now)
            row = session.get(IdempotencyKey, key)
            if row is not None and _aware(row.created_at) < now - TTL:
                session.delete(row)
                session.commit()
                row = None
            if row is None:
                session.add(IdempotencyKey(key=key, request_hash=body_hash, status="pending", created_at=now, updated_at=now))
                try:
                    session.commit()
                    return Claim("new")
                except IntegrityError:
                    session.rollback()
                    row = session.get(IdempotencyKey, key)
                    if row is None:
                        return Claim("in_progress")
            if row.request_hash != body_hash:
                return Claim("mismatch")
            if row.status == "done":
                return Claim("replay", json.loads(row.result or "{}"))
            if _aware(row.updated_at) < now - LEASE:
                taken = session.execute(
                    update(IdempotencyKey)
                    .where(IdempotencyKey.key == key, IdempotencyKey.status == "pending",
                           IdempotencyKey.updated_at == row.updated_at)
                    .values(updated_at=now)
                )
                session.commit()
                if taken.rowcount == 1:
                    return Claim("new")
            return Claim("in_progress")

    def complete(self, key: str, result: dict) -> None:
        with self._session_factory() as session:
            session.execute(
                update(IdempotencyKey).where(IdempotencyKey.key == key)
                .values(status="done", result=json.dumps(result), updated_at=self._clock())
            )
            session.commit()

    def release(self, key: str) -> None:
        with self._session_factory() as session:
            session.execute(delete(IdempotencyKey).where(IdempotencyKey.key == key, IdempotencyKey.status == "pending"))
            session.commit()
