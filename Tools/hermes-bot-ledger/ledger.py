import json
import math
import os
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path


KINDS = {"approval", "clarify"}
METADATA_BYTES = 8000
MAX_ID = 128
MAX_SESSION_ID = 256
SCHEMA = """
CREATE TABLE IF NOT EXISTS prompts (
    ledger_id TEXT PRIMARY KEY NOT NULL,
    epoch TEXT NOT NULL,
    session_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    request_id TEXT NOT NULL,
    generation INTEGER NOT NULL,
    created_at REAL NOT NULL,
    settled_at REAL,
    reason TEXT,
    metadata TEXT NOT NULL,
    UNIQUE (epoch, session_id, kind, request_id, generation)
);
CREATE INDEX IF NOT EXISTS prompts_history ON prompts(created_at DESC, request_id DESC);
CREATE INDEX IF NOT EXISTS prompts_open ON prompts(epoch, settled_at);
"""


def _text(value, limit):
    return value[:limit] if isinstance(value, str) else None


def _choices(value):
    if not isinstance(value, (list, tuple)):
        return None
    return [_text(choice, 160) for choice in value[:8] if isinstance(choice, str)]


def _metadata(kind, params):
    prompt = params.get("command") if kind == "approval" else params.get("question")
    if not isinstance(prompt, str):
        prompt = params.get("prompt")
    choices = _choices(params.get("choices"))
    questions = params.get("questions")
    truncated = False
    if kind == "clarify" and isinstance(questions, (list, tuple)):
        choices = [
            {"qid": _text(item.get("qid"), MAX_ID), "question": _text(item.get("question"), 320),
             "choices": _choices(item.get("choices")), "multi_select": item.get("multi_select") is True}
            for item in questions[:8] if isinstance(item, dict)
        ]
        truncated = len(questions) > 8
    data = {"prompt": _text(prompt, 500), "choices": choices, "details_omitted": truncated}
    encoded = json.dumps(data, separators=(",", ":"))
    if len(encoded) > METADATA_BYTES:
        data.update(choices=None, details_omitted=True)
        encoded = json.dumps(data, separators=(",", ":"))
    return encoded


def _key(session_id, kind, prompt_id, generation):
    if (kind not in KINDS or not isinstance(prompt_id, str) or not 0 < len(prompt_id) <= MAX_ID
            or not prompt_id.isascii() or not prompt_id.isprintable()
            or not isinstance(session_id, str) or not 0 < len(session_id) <= MAX_SESSION_ID):
        return None
    if generation is not None and (type(generation) is not int or not 0 <= generation < 2**63):
        return None
    return (session_id, kind, prompt_id, -1 if generation is None else generation)


class Ledger:
    def __init__(self, home):
        self.path = Path(home) / "approvals-ledger.sqlite3"
        self.incarnation = uuid.uuid4().hex

    @property
    def epoch(self):
        return f"{os.getpid()}:{self.incarnation}"

    @contextmanager
    def _db(self):
        os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.executescript(SCHEMA)
            yield conn

    def opened(self, *, session_id, kind, prompt_id, execution_generation, params, **_):
        key = _key(session_id, kind, prompt_id, execution_generation)
        if key is not None:
            with self._db() as conn:
                conn.execute(
                    "INSERT INTO prompts (ledger_id, epoch, session_id, kind, request_id, generation, created_at, metadata)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(epoch, session_id, kind, request_id, generation)"
                    " DO NOTHING",
                    (uuid.uuid4().hex, self.epoch, *key, time.time(), _metadata(kind, params)),
                )

    def settled(self, *, session_id, kind, prompt_id, execution_generation, reason, **_):
        key = _key(session_id, kind, prompt_id, execution_generation)
        if key is not None:
            with self._db() as conn:
                conn.execute(
                    "UPDATE prompts SET settled_at = ?, reason = ? WHERE epoch = ? AND session_id = ?"
                    " AND kind = ? AND request_id = ? AND generation = ? AND settled_at IS NULL",
                    (time.time(), _text(reason, 64), self.epoch, *key),
                )

    def _wire(self, row):
        state = "settled" if row["settled_at"] is not None else "open" if row["epoch"] == self.epoch else "unverified"
        public = {key: row[key] for key in ("ledger_id", "session_id", "kind", "request_id", "created_at", "settled_at")}
        return {**public, **json.loads(row["metadata"]), "state": state, "settlement_reason": row["reason"]}

    def snapshot(self, params, *, session_id):
        if session_id is not None or params.keys() - {"profile"}:
            raise ValueError("list accepts only a gateway-routed profile")
        with self._db() as conn:
            conn.execute("BEGIN")
            open_rows = conn.execute(
                "SELECT * FROM prompts WHERE epoch = ? AND settled_at IS NULL"
                " ORDER BY created_at DESC, request_id DESC", (self.epoch,),
            ).fetchall()
            recent = conn.execute(
                "SELECT * FROM prompts WHERE settled_at IS NOT NULL OR epoch != ?"
                " ORDER BY COALESCE(settled_at, created_at) DESC, request_id DESC LIMIT 20", (self.epoch,),
            ).fetchall()
        return {"open": [self._wire(row) for row in open_rows], "recent": [self._wire(row) for row in recent],
                "open_count": len(open_rows)}

    def history(self, params, *, session_id):
        limit = params.get("limit", 50)
        before = params.get("before")
        before_id = params.get("before_id")
        if (session_id is not None or params.keys() - {"profile", "limit", "before", "before_id"}
                or type(limit) is not int or not 1 <= limit <= 200
                or (before is not None and (type(before) not in (float, int) or not 0 <= before <= 1e20
                                            or not math.isfinite(before)))
                or (before_id is not None and (before is None or not isinstance(before_id, str)
                                               or not 0 < len(before_id) <= MAX_ID))):
            raise ValueError("invalid ledger history parameters")
        where = ""
        args = []
        if before is not None:
            if before_id is None:
                where, args = "WHERE created_at < ?", [before]
            else:
                where = "WHERE created_at < ? OR (created_at = ? AND request_id < ?)"
                args = [before, before, before_id]
        with self._db() as conn:
            rows = conn.execute(
                f"SELECT * FROM prompts {where} ORDER BY created_at DESC, request_id DESC LIMIT ?",
                (*args, limit + 1),
            ).fetchall()
        return {"requests": [self._wire(row) for row in rows[:limit]],
                "next_before": rows[limit - 1]["created_at"] if len(rows) > limit else None}
