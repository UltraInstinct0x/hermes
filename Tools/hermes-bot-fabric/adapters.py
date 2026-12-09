"""Thin I/O adapters: the profile's state.db (read-only), the vault, mem0, the ledger, the spool and
the content-free decisions log. No decisions are made here; every failure is raised as an ordinary
exception for runtime.py to turn into a log line and a spool item.
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import sqlite3
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import core

LOGGER = logging.getLogger("hermes_bot_fabric")


def state_dir(home: Path) -> Path:
    return Path(home) / "fabric"


def _private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise OSError("refusing a symlinked state directory")
    return path


# ------------------------------------------------------------------------------- decisions log

FIELDS = frozenset({"session", "reason", "status", "step", "turns", "chars_in", "facts", "note_bytes", "task",
                    "model", "tokens", "attempts", "detail", "count", "source", "created", "merged", "calls_today", "infer",
                    "matched", "deduped"})
_MAX_STR = 80


def _scalar(value):
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return round(value, 3)
    return str(value).replace("\n", " ").replace("\r", " ")[:_MAX_STR]


class DecisionLog:
    """`<profile>/fabric/decisions.log`: one JSON object per line. Allow-listed scalar fields only,
    so a note, a fact or a provider error body cannot end up in it. Never raises."""

    MAX_BYTES = 256 * 1024
    KEEP = 3

    def __init__(self, directory: Path, *, clock=time.time):
        self.dir, self.clock = Path(directory), clock
        self.path = self.dir / "decisions.log"

    def write(self, kind: str, **fields) -> None:
        try:
            now = self.clock()
            record = {"ts": datetime.fromtimestamp(now, timezone.utc).astimezone().isoformat(timespec="seconds"),
                      "pid": os.getpid(), "kind": str(kind)[:_MAX_STR],
                      **{k: _scalar(v) for k, v in fields.items() if k in FIELDS}}
            LOGGER.info("fabric %s", " ".join(f"{k}={v}" for k, v in record.items()
                                              if k not in ("ts", "pid") and v not in (None, "")))
            _private_dir(self.dir)
            line = json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n"
            if self.path.exists() and self.path.stat().st_size + len(line) > self.MAX_BYTES:
                self._rotate()
            fd = os.open(self.path, os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW, 0o600)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
        except Exception:
            pass

    def _rotate(self) -> None:
        for index in range(self.KEEP, 0, -1):
            src = self.path if index == 1 else self.path.with_name(f"decisions.log.{index - 1}")
            if src.exists():
                os.replace(src, self.path.with_name(f"decisions.log.{index}"))


# --------------------------------------------------------------------------------- state.db

class StateDb:
    """Read-only view of the profile's sessions and messages."""

    def __init__(self, home: Path):
        self.path = Path(home) / "state.db"

    def _connect(self) -> sqlite3.Connection:
        if not self.path.is_file():
            raise FileNotFoundError("state.db")
        conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    def session(self, session_id: str) -> dict | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT id, source, message_count FROM sessions WHERE id = ?",
                               (session_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    # Rows the harness injects as USER turns that the person never typed, and rows it hides.
    _SYNTHETIC = (
        "[Cronjob%", "[Proactive check-in]%", "[IMPORTANT: The user has invoked%",
        "[IMPORTANT: Background process%", "[ASYNC DELEGATION%", "[Sesli g%")

    def messages(self, session_id: str, *, after_id: int, limit: int) -> list:
        """Newest `limit` user/assistant rows with id > after_id.

        Excluded: compression summaries, rows hidden with active = 0, rows stamped as check-ins or
        cron notices, and user rows the harness injected (cron output, check-ins, skill and
        background-task notices) which a session note must never present as the person's words.
        Older databases without the `active` / `display_kind` columns fall back to the plain query."""
        synthetic = " ".join("AND NOT (role = 'user' AND content LIKE ?)" for _ in self._SYNTHETIC)
        base = ("SELECT id, role, content FROM messages WHERE session_id = ? AND id > ? "
                "AND role IN ('user', 'assistant') AND COALESCE(_compressed_summary, 0) = 0 ")
        rich = (base + "AND COALESCE(active, 1) = 1 "
                "AND COALESCE(display_kind, '') NOT IN ('proactive_checkin', 'cron_notice') "
                + synthetic + " ORDER BY id DESC LIMIT ?")
        plain = (base + synthetic + " ORDER BY id DESC LIMIT ?")
        like = tuple(self._SYNTHETIC)
        conn = self._connect()
        try:
            try:
                rows = conn.execute(rich, (session_id, after_id, *like, limit)).fetchall()
            except sqlite3.OperationalError:
                rows = conn.execute(plain, (session_id, after_id, *like, limit)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def newest_active(self, *, within_seconds: float, now: float) -> list:
        """Session ids with a message in the last `within_seconds`, newest first."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT session_id, MAX(timestamp) AS t FROM messages WHERE timestamp >= ? "
                "GROUP BY session_id ORDER BY t DESC LIMIT 5", (now - within_seconds,)).fetchall()
            return [r["session_id"] for r in rows]
        finally:
            conn.close()


# ----------------------------------------------------------------------------------- the vault

class VaultUnreachable(OSError):
    pass


class Vault:
    """Writes `<root>/<agent>/<date>-<slug>.md` atomically. Never leaves the root."""

    def __init__(self, root: str):
        self.root = Path(root)

    def _target(self, relpath: str) -> Path:
        if not self.root.is_dir():
            raise VaultUnreachable("vault directory missing")
        target = (self.root / relpath)
        if self.root.resolve() not in target.resolve().parents:
            raise VaultUnreachable("path escapes the vault")
        return target

    def read(self, relpath: str) -> str | None:
        target = self._target(relpath)
        try:
            return target.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def names(self, agent: str) -> list:
        """File names of the notes in one agent folder ([] when the folder does not exist yet)."""
        folder = self._target(agent)
        try:
            return sorted(p.name for p in folder.iterdir() if p.is_file() and p.suffix == ".md")
        except FileNotFoundError:
            return []

    def write(self, relpath: str, text: str) -> None:
        target = self._target(relpath)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".fabric-", suffix=".tmp", dir=target.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.chmod(tmp, 0o664)
            os.replace(tmp, target)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


# ------------------------------------------------------------------------------------- mem0

def load_mem0_config(home: Path, environ=None) -> dict:
    """Same sources as the mem0 provider: MEM0_* environment, overridden by `<profile>/mem0.json`.
    The values are used in-process only; nothing here logs or returns them to a caller that prints."""
    environ = os.environ if environ is None else environ
    config = {"api_key": environ.get("MEM0_API_KEY", ""), "user_id": environ.get("MEM0_USER_ID", ""),
              "host": environ.get("MEM0_HOST", "")}
    path = Path(home) / "mem0.json"
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(stored, dict):
            if stored.get("base_url") and not stored.get("host"):
                stored["host"] = stored["base_url"]
            for key in config:
                if stored.get(key):
                    config[key] = stored[key]
    except (OSError, ValueError):
        pass
    return config


class Mem0Unavailable(RuntimeError):
    pass


class Mem0Client:
    """Add and search against the self-hosted mem0 REST API the profile already uses."""

    def __init__(self, config: dict, *, agent_id: str, opener=None, timeout: float = 20.0):
        self.config, self.agent_id, self.timeout = config, agent_id, timeout
        self._open = opener or urllib.request.urlopen

    @property
    def ready(self) -> bool:
        return bool(self.config.get("api_key") and self.config.get("host") and self.config.get("user_id"))

    def _call(self, method: str, path: str, payload: dict | None):
        if not self.ready:
            raise Mem0Unavailable("mem0 is not configured")
        request = urllib.request.Request(
            self.config["host"].rstrip("/") + path, method=method,
            data=None if payload is None else json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-API-Key": self.config["api_key"]})
        try:
            with self._open(request, timeout=self.timeout) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            raise Mem0Unavailable(f"http {exc.code}") from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise Mem0Unavailable(type(exc).__name__) from None
        try:
            return json.loads(body or b"null")
        except ValueError:
            return None

    def add(self, facts: list, *, metadata: dict, infer: bool = False) -> object:
        messages = [{"role": "user", "content": fact} for fact in facts]
        return self._call("POST", "/memories", {
            "messages": messages, "user_id": self.config["user_id"], "agent_id": self.agent_id,
            "infer": bool(infer), "metadata": metadata})

    def list_all(self) -> list:
        """Every memory of this user and agent (what `verify` filters by metadata)."""
        from urllib.parse import quote
        data = self._call("GET", f"/memories?user_id={quote(str(self.config['user_id']))}"
                                 f"&agent_id={quote(self.agent_id)}", None)
        results = data.get("results", []) if isinstance(data, dict) else data
        return results if isinstance(results, list) else []

    def update(self, memory_id: str, text: str) -> object:
        """Replace one memory's text in place (PUT /memories/<id>, checked on the self-hosted API)."""
        from urllib.parse import quote
        return self._call("PUT", f"/memories/{quote(str(memory_id), safe='')}", {"text": text})

    def search(self, query: str, top_k: int = 5) -> list:
        data = self._call("POST", "/search", {
            "query": query, "top_k": top_k,
            "filters": {"user_id": self.config["user_id"], "agent_id": self.agent_id}})
        results = data.get("results", []) if isinstance(data, dict) else data
        return results if isinstance(results, list) else []


# ----------------------------------------------------------------------------------- gbrain

class GbrainSearch:
    """`gbrain search <query>` (keyword search over the indexed vault) on the box. Returns stdout;
    a missing binary, a timeout or a non-zero exit raises, and the caller falls back to creating."""

    def __init__(self, binary: str = "gbrain", timeout: float = 20.0, runner=None):
        import subprocess
        self.binary, self.timeout = binary, timeout
        self._run = runner or subprocess.run

    def search(self, query: str, limit: int = 20) -> str:
        done = self._run([self.binary, "search", query, "--limit", str(limit)], capture_output=True, text=True,
                         timeout=self.timeout, check=False)
        if done.returncode != 0:
            raise RuntimeError(f"gbrain exit {done.returncode}")
        return done.stdout or ""


# ------------------------------------------------------------------------------------ ledger

class Ledger:
    """One JSON file under an flock. `update(fn)` loads, applies, saves atomically."""

    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.path = self.dir / "ledger.json"

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("v") == core.LEDGER_VERSION:
                return data
        except (OSError, ValueError):
            pass
        return core.new_ledger()

    def update(self, fn):
        _private_dir(self.dir)
        lock = os.open(self.dir / "ledger.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            ledger = self.load()
            result = fn(ledger)
            fd, tmp = tempfile.mkstemp(prefix=".ledger-", dir=self.dir)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(ledger, handle, sort_keys=True)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
            return result
        finally:
            os.close(lock)


# -------------------------------------------------------------------------------------- spool

class Spool:
    """Pending work as small private JSON files, bounded in count, attempts and age.

    kind "distill": a session to distil (LLM or state.db was unavailable, or the process may die
    before it runs). kind "deliver": a finished distillation whose vault note or mem0 write failed;
    it holds note content, so the directory is 0700 and files 0600. Contents never reach the log."""

    def __init__(self, directory: Path, *, clock=time.time):
        self.dir = Path(directory) / "spool"
        self.clock = clock

    def _paths(self) -> list:
        try:
            return sorted(p for p in self.dir.glob("*.json") if p.is_file() and not p.is_symlink())
        except OSError:
            return []

    def put(self, item: dict, *, keep: int) -> str:
        _private_dir(self.dir)
        name = f"{int(self.clock() * 1000):013d}-{uuid.uuid4().hex[:8]}.json"
        item = {**item, "created": item.get("created", self.clock())}
        self._write(self.dir / name, item)
        for old in self._paths()[:-keep] if keep > 0 else []:
            self.remove(old.name)
        return name

    def _write(self, path: Path, item: dict) -> None:
        fd, tmp = tempfile.mkstemp(prefix=".spool-", dir=self.dir)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(item, handle)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def items(self) -> list:
        out = []
        for path in self._paths():
            try:
                out.append((path.name, json.loads(path.read_text(encoding="utf-8"))))
            except (OSError, ValueError):
                self.remove(path.name)
        return out

    def update(self, name: str, item: dict) -> None:
        self._write(self.dir / name, item)

    def remove(self, name: str) -> None:
        try:
            (self.dir / name).unlink()
        except OSError:
            pass
