"""Durable policy + ledger: one private JSON file, read-modify-write under an flock.

`companion/proactivity/companion.json` holds {"policy": {...}, "state": {...}}. It is separate
from the old plugin's proactivity.sqlite3 / ledger.json, so both can sit side by side during the
cutover. Every mutation goes through `update()`, which re-reads under the lock so the gateway's
observer and the operator CLI never overwrite each other.
"""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .core import Policy, State, policy_from_dict

SCHEMA = 1
FILE_NAME = "companion.json"
_MAX_BYTES = 1 << 20


class Store:
    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.path = self.dir / FILE_NAME
        self.lock_path = self.dir / "companion.lock"

    def _ensure_dir(self) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.dir.is_symlink() or self.path.is_symlink() or self.lock_path.is_symlink():
            raise ValueError("companion state must not be symlinked")

    @contextmanager
    def _locked(self):
        self._ensure_dir()
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # closing releases the lock

    def _read(self) -> tuple[Policy, bool, State]:
        try:
            if self.path.is_symlink() or self.path.stat().st_size > _MAX_BYTES:
                raise ValueError("unusable state file")
            doc = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                raise ValueError("state file is not an object")
        except FileNotFoundError:
            return Policy(), True, State()
        except (OSError, ValueError):
            policy, _ = policy_from_dict(None)
            return policy, False, State()
        policy, valid = policy_from_dict(doc.get("policy", {}))
        return policy, valid, State.from_dict(doc.get("state"))

    def _write(self, policy: Policy, state: State) -> None:
        fd, tmp = tempfile.mkstemp(prefix=".companion-", dir=self.dir)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"schema": SCHEMA, "policy": policy.to_dict(), "state": state.to_dict()},
                          handle, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def load(self) -> tuple[Policy, bool, State]:
        """(policy, policy_valid, state). Unlocked snapshot for reads and status."""
        return self._read()

    def update(self, fn, *, require_valid=False):
        """fn(policy, state) -> (policy, result). `state` is mutated in place; the returned
        policy and the state are written atomically under the lock."""
        with self._locked():
            policy, valid, state = self._read()
            if require_valid and not valid:
                raise ValueError("invalid Companion policy")
            new_policy, result = fn(policy, state)
            self._write(new_policy, state)
            return result
