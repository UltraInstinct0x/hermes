from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

TTL = 7 * 86400
MAX_ROWS = 10000


def opaque(*parts: str) -> str:
    encoded = json.dumps(parts, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class Receipt:
    source: str
    account: str
    cursor: str
    dedupe_key: str
    provenance: str
    importance: int
    created_at: float
    expires_at: float


class Receipts:
    def __init__(self, path: Path):
        self.path = path

    def open(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=0.1)
        try:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS receipts (
                    id INTEGER PRIMARY KEY,
                    source TEXT NOT NULL,
                    account TEXT NOT NULL,
                    cursor TEXT NOT NULL,
                    dedupe_key TEXT NOT NULL UNIQUE,
                    provenance TEXT NOT NULL,
                    importance INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS receipt_expiry ON receipts(expires_at);
            """)
        except Exception:
            db.close()
            raise
        return db

    def add(self, receipt: Receipt) -> bool:
        with closing(self.open()) as db, db:
            db.execute("DELETE FROM receipts WHERE expires_at <= ?", (receipt.created_at,))
            result = db.execute(
                """INSERT INTO receipts
                    (source,account,cursor,dedupe_key,provenance,importance,created_at,expires_at)
                    VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(dedupe_key) DO NOTHING""",
                (receipt.source, receipt.account, receipt.cursor, receipt.dedupe_key,
                 receipt.provenance, receipt.importance, receipt.created_at, receipt.expires_at),
            )
            db.execute("DELETE FROM receipts WHERE id IN "
                       "(SELECT id FROM receipts ORDER BY id DESC LIMIT -1 OFFSET ?)", (MAX_ROWS,))
            return result.rowcount == 1
