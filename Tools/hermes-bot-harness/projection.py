"""Vault checklist projection of a Kanban Board (PR 5, docs/neo-autonomy.md §5).

Kanban is the only work record. The projection reads Board ``task_events`` through a cursor and
renders one marker-bounded checklist section of one Vault file: fixed order by task id, task id,
state and an evidence link carrying the task, run and event ids. Dry-run is the default and prints
a unified diff without writing anything. Writer mode sits behind a flag that is off; it re-reads and
hashes the section immediately before writing, aborts when the hash moved since the diff was built,
and splices only between the markers. Task state is never read back from the Vault: the Board
database is the only source of state and the Vault section is only compared, hashed and preserved.

The Vault API has no compare-and-swap and no lock shared with other writers (LiveSync, an editor,
another device). The remaining race window is documented in docs/neo-tasks.md §11.

The module is stdlib only, so its CLI runs without the Hermes runtime:

    python projection.py --db ~/.hermes/kanban.db --board default \\
        --vault-root ~/vault-write --file BOARD.md --section board
    python projection.py ... --writer        # only when explicitly enabled
"""
from __future__ import annotations

import argparse
import contextlib
import difflib
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

try:  # POSIX only; the Box and Mac are POSIX and the lock only serializes our own writers
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

BOARD_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
SECTION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
TASK_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
STATUS_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")

MARKER_TEMPLATE = '<!-- hermes-bot-harness:projection:{edge} section="{section}" -->'
STATE_VERSION = 1
DONE_STATES = frozenset({"done"})


class ProjectionRefused(RuntimeError):
    """A refused projection step. Raised before any Vault write."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ProjectionSettings:
    board: str
    db_path: Path
    vault_root: Path
    file: str
    section: str = "board"
    writer: bool = False
    state_dir: Path | None = None


@dataclass(frozen=True)
class BoardEvent:
    id: int
    task_id: str
    run_id: int | None
    kind: str
    created_at: int


@dataclass(frozen=True)
class ChecklistRow:
    task_id: str
    state: str
    run_id: int | None
    event_id: int | None
    line: str


@dataclass(frozen=True)
class ProjectionPlan:
    board: str
    target: Path
    section: str
    base_hash: str
    current_body: str
    desired_body: str
    diff: str
    cursor_before: int
    cursor_after: int
    new_event_ids: tuple[int, ...]
    rows: tuple[ChecklistRow, ...]
    would_write: bool


@dataclass(frozen=True)
class ProjectionResult:
    status: str  # "dry_run" | "written" | "unchanged"
    plan: ProjectionPlan
    wrote: bool
    diff: str
    cursor_after: int


def start_marker(section: str) -> str:
    return MARKER_TEMPLATE.format(edge="start", section=section)


def end_marker(section: str) -> str:
    return MARKER_TEMPLATE.format(edge="end", section=section)


def section_hash(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _marker_text(line: str) -> str:
    return line.rstrip("\r\n").removeprefix("\ufeff")


def split_section(text: str, section: str) -> tuple[str, str, str]:
    """Split ``text`` into (prefix through the start marker, section body, suffix from the end marker).

    Both markers must exist as their own lines, exactly once and in order. Anything else refuses:
    the projection never guesses where a deleted or duplicated section should go.
    """
    start, end = start_marker(section), end_marker(section)
    lines = text.splitlines(keepends=True)
    starts = [index for index, line in enumerate(lines) if _marker_text(line) == start]
    ends = [index for index, line in enumerate(lines) if _marker_text(line) == end]
    if len(starts) != 1 or len(ends) != 1:
        raise ProjectionRefused("marker_invalid",
                                "target file must contain exactly one start and one end marker line")
    if starts[0] >= ends[0]:
        raise ProjectionRefused("marker_invalid", "start marker must come before the end marker")
    first, last = starts[0], ends[0]
    return "".join(lines[:first + 1]), "".join(lines[first + 1:last]), "".join(lines[last:])


def render_line(board: str, task_id: str, state: str, run_id: int | None, event_id: int | None) -> str:
    state_word = state if STATUS_RE.fullmatch(state or "") else "unknown"
    box = "x" if state_word in DONE_STATES else " "
    params = []
    if run_id is not None:
        params.append(f"run={run_id}")
    if event_id is not None:
        params.append(f"event={event_id}")
    query = "?" + "&".join(params) if params else ""
    link = f"board://{board}/task/{task_id}{query}"
    return f"- [{box}] {task_id} · {state_word} · [evidence]({link})"


def _open_board(db_path: Path) -> sqlite3.Connection:
    try:
        resolved = db_path.resolve(strict=True)
    except OSError:
        raise ProjectionRefused("board_unavailable", "Board database is missing") from None
    if not resolved.is_file():
        raise ProjectionRefused("board_unavailable", "Board database is not a file")
    try:
        conn = sqlite3.connect(resolved.as_uri() + "?mode=ro", uri=True, timeout=1.0)
    except sqlite3.Error:
        raise ProjectionRefused("board_unavailable", "Board database cannot be opened") from None
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("SELECT id, task_id FROM task_events LIMIT 1")
        conn.execute("SELECT id, status FROM tasks LIMIT 1")
    except sqlite3.Error:
        conn.close()
        raise ProjectionRefused("board_unavailable",
                                "Board database is unreadable or not a Kanban Board") from None
    return conn


def read_events(conn: sqlite3.Connection, cursor: int) -> list[BoardEvent]:
    rows = conn.execute(
        "SELECT id, task_id, run_id, kind, created_at FROM task_events "
        "WHERE id > ? ORDER BY id ASC", (cursor,)).fetchall()
    return [BoardEvent(id=int(row["id"]), task_id=str(row["task_id"]),
                       run_id=None if row["run_id"] is None else int(row["run_id"]),
                       kind=str(row["kind"]), created_at=int(row["created_at"])) for row in rows]


def _latest_run_id(conn: sqlite3.Connection, task_id: str, cursor: int) -> int | None:
    row = conn.execute(
        "SELECT run_id FROM task_events WHERE task_id = ? AND id <= ? AND run_id IS NOT NULL "
        "ORDER BY id DESC LIMIT 1", (task_id, cursor)).fetchone()
    if row is not None:
        return int(row["run_id"])
    try:
        row = conn.execute("SELECT id FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 1",
                           (task_id,)).fetchone()
    except sqlite3.Error:
        return None
    return None if row is None else int(row["id"])


def checklist_rows(conn: sqlite3.Connection, board: str, cursor: int) -> list[ChecklistRow]:
    """Current Board state for every non-archived card whose first event is at or before ``cursor``."""
    rows = conn.execute(
        "SELECT id, status FROM tasks WHERE status != 'archived' "
        "AND EXISTS (SELECT 1 FROM task_events e WHERE e.task_id = tasks.id AND e.id <= ?) "
        "ORDER BY id ASC", (cursor,)).fetchall()
    out: list[ChecklistRow] = []
    for row in rows:
        task_id = str(row["id"])
        if TASK_ID_RE.fullmatch(task_id) is None:
            continue
        state = str(row["status"] or "unknown")
        event = conn.execute(
            "SELECT id FROM task_events WHERE task_id = ? AND id <= ? ORDER BY id DESC LIMIT 1",
            (task_id, cursor)).fetchone()
        event_id = None if event is None else int(event["id"])
        run_id = _latest_run_id(conn, task_id, cursor)
        out.append(ChecklistRow(task_id=task_id, state=state, run_id=run_id, event_id=event_id,
                                line=render_line(board, task_id, state, run_id, event_id)))
    return out


def _unified_diff(current: str, projected: str, label: str) -> str:
    lines = difflib.unified_diff(current.splitlines(keepends=True), projected.splitlines(keepends=True),
                                 fromfile=f"{label} (current)", tofile=f"{label} (projected)")
    return "".join(lines)


def _atomic_replace(target: Path, text: str) -> None:
    data = text.encode("utf-8")
    mode = stat.S_IMODE(target.stat().st_mode)
    fd, tmp = tempfile.mkstemp(prefix=".hermes-projection-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def settings_from_config(get_config: Callable[[str, Any], Any], *, hermes_root: Path) -> ProjectionSettings:
    """Read the ``projection`` block. ``writer`` is on only when the config value is literally true."""
    raw = get_config("projection", {})
    if not isinstance(raw, dict):
        raw = {}
    board = raw.get("board") or get_config("kanban_board", "default") or "default"
    if not isinstance(board, str) or BOARD_RE.fullmatch(board) is None:
        raise ProjectionRefused("config_invalid", "projection.board must be a Board slug")
    vault_root = raw.get("vault_root")
    if not isinstance(vault_root, str) or not vault_root.strip():
        raise ProjectionRefused("config_invalid", "projection.vault_root is required")
    root_path = Path(vault_root.strip()).expanduser()
    if not root_path.is_absolute():
        raise ProjectionRefused("config_invalid", "projection.vault_root must be an absolute path")
    file = raw.get("file")
    if not isinstance(file, str) or not file.strip():
        raise ProjectionRefused("config_invalid", "projection.file is required")
    section = raw.get("section", "board")
    if not isinstance(section, str) or SECTION_RE.fullmatch(section) is None:
        raise ProjectionRefused("config_invalid", "projection.section is invalid")
    db_path = hermes_root / "kanban.db" if board == "default" else \
        hermes_root / "kanban" / "boards" / board / "kanban.db"
    return ProjectionSettings(board=board, db_path=db_path, vault_root=root_path,
                              file=file.strip(), section=section,
                              writer=raw.get("writer") is True,
                              state_dir=hermes_root / "plugin-data" / "hermes-bot-harness" / "projection")


class ProjectionService:
    """Plan (dry-run) and apply (writer) one Board's checklist into one Vault section."""

    def __init__(self, settings: ProjectionSettings):
        if BOARD_RE.fullmatch(settings.board) is None:
            raise ProjectionRefused("config_invalid", "board must be a Board slug")
        if SECTION_RE.fullmatch(settings.section) is None:
            raise ProjectionRefused("config_invalid", "section must match the marker name rule")
        self.settings = settings
        self._closed = False

    def close(self) -> None:
        self._closed = True

    def __enter__(self) -> "ProjectionService":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def _check_open(self) -> None:
        if self._closed:
            raise ProjectionRefused("service_closed", "projection service is closed")

    def _target(self) -> Path:
        root = self.settings.vault_root
        if not root.is_dir():
            raise ProjectionRefused("vault_unavailable", "vault root is missing or not a directory")
        rel = self.settings.file
        parts = Path(rel).parts if isinstance(rel, str) else ()
        if not rel or not parts or Path(rel).is_absolute() or any(part == ".." for part in parts):
            raise ProjectionRefused("path_outside_root", "target file must be a relative path inside the vault root")
        candidate = root / rel
        try:
            resolved_root = root.resolve(strict=True)
            resolved_target = candidate.resolve(strict=False)
        except OSError:
            raise ProjectionRefused("vault_unavailable", "vault root cannot be resolved") from None
        if resolved_target == resolved_root or resolved_root not in resolved_target.parents:
            raise ProjectionRefused("path_outside_root", "target file resolves outside the vault root")
        return resolved_target

    def _read_target(self, target: Path) -> str:
        try:
            data = target.read_bytes()
        except FileNotFoundError:
            raise ProjectionRefused("file_missing", "projection target file does not exist") from None
        except OSError:
            raise ProjectionRefused("vault_unavailable", "projection target file cannot be read") from None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            raise ProjectionRefused("file_unreadable", "projection target file is not UTF-8 text") from None

    def _state_path(self) -> Path | None:
        if self.settings.state_dir is None:
            return None
        return Path(self.settings.state_dir) / f"{self.settings.board}.{self.settings.section}.json"

    def _load_cursor(self) -> int:
        path = self._state_path()
        if path is None:
            return 0
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0
        if not isinstance(data, dict):
            return 0
        cursor = data.get("cursor")
        if isinstance(cursor, bool) or not isinstance(cursor, int) or cursor < 0:
            return 0
        return cursor

    def _save_cursor(self, cursor: int) -> None:
        path = self._state_path()
        if path is None:
            return
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and existing.get("cursor") == cursor:
                return
        except (OSError, ValueError):
            pass
        payload = {"version": STATE_VERSION, "board": self.settings.board,
                   "file": self.settings.file, "section": self.settings.section, "cursor": int(cursor)}
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
            tmp.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            # Cursor bookkeeping is an optimisation: losing it only re-renders the same bytes.
            pass

    @contextlib.contextmanager
    def _apply_lock(self):
        if fcntl is None or self.settings.state_dir is None:
            yield
            return
        lock_dir = Path(self.settings.state_dir) / "locks"
        lock_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = lock_dir / f"{self.settings.board}.{self.settings.section}.lock"
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def plan(self) -> ProjectionPlan:
        self._check_open()
        target = self._target()
        text = self._read_target(target)
        prefix, body, suffix = split_section(text, self.settings.section)
        base_hash = section_hash(body)
        cursor = self._load_cursor()
        conn = _open_board(Path(self.settings.db_path))
        try:
            try:
                new_events = read_events(conn, cursor)
                max_row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM task_events").fetchone()
                max_id = int(max_row[0] or 0)
                if new_events:
                    cursor_after = new_events[-1].id
                elif max_id < cursor:
                    cursor_after = max_id
                else:
                    cursor_after = cursor
                rows = checklist_rows(conn, self.settings.board, cursor_after)
            except sqlite3.Error:
                raise ProjectionRefused("board_unavailable", "Board database could not be read") from None
        finally:
            conn.close()
        desired_body = "".join(row.line + "\n" for row in rows)
        projected = prefix + desired_body + suffix
        diff = "" if projected == text else _unified_diff(text, projected, self.settings.file)
        return ProjectionPlan(board=self.settings.board, target=target, section=self.settings.section,
                              base_hash=base_hash, current_body=body, desired_body=desired_body,
                              diff=diff, cursor_before=cursor, cursor_after=cursor_after,
                              new_event_ids=tuple(event.id for event in new_events),
                              rows=tuple(rows), would_write=projected != text)

    def apply(self, plan: ProjectionPlan) -> ProjectionResult:
        self._check_open()
        if self.settings.writer is not True:
            raise ProjectionRefused("writer_disabled", "writer mode is off; the projection only dry-runs")
        target = self._target()
        if plan.target != target or plan.section != self.settings.section:
            raise ProjectionRefused("stale_plan", "plan does not belong to this target and section")
        with self._apply_lock():
            # Re-read and hash the section immediately before writing: this is the only protection
            # the Vault offers, because it has no compare-and-swap.
            text = self._read_target(target)
            prefix, body, suffix = split_section(text, self.settings.section)
            if section_hash(body) != plan.base_hash:
                if body == plan.desired_body:
                    self._save_cursor(plan.cursor_after)
                    return ProjectionResult(status="unchanged", plan=plan, wrote=False,
                                            diff="", cursor_after=plan.cursor_after)
                raise ProjectionRefused("stale_revision",
                                        "section changed since the diff was built; write aborted")
            projected = prefix + plan.desired_body + suffix
            if projected == text:
                self._save_cursor(plan.cursor_after)
                return ProjectionResult(status="unchanged", plan=plan, wrote=False,
                                        diff="", cursor_after=plan.cursor_after)
            _atomic_replace(target, projected)
            self._save_cursor(plan.cursor_after)
            return ProjectionResult(status="written", plan=plan, wrote=True, diff=plan.diff,
                                    cursor_after=plan.cursor_after)

    def run(self, *, dry_run: bool | None = None) -> ProjectionResult:
        """Plan, then apply only when the writer flag is on and dry-run was not forced."""
        self._check_open()
        plan = self.plan()
        if dry_run is True or (dry_run is None and self.settings.writer is not True):
            return ProjectionResult(status="dry_run", plan=plan, wrote=False, diff=plan.diff,
                                    cursor_after=plan.cursor_after)
        return self.apply(plan)


def result_dict(result: ProjectionResult) -> dict:
    plan = result.plan
    return {
        "status": result.status, "wrote": result.wrote, "diff": result.diff,
        "cursor_after": result.cursor_after, "target": str(plan.target), "section": plan.section,
        "base_hash": plan.base_hash, "desired_hash": section_hash(plan.desired_body),
        "events": list(plan.new_event_ids),
        "rows": [{"task_id": row.task_id, "state": row.state, "run_id": row.run_id,
                  "event_id": row.event_id} for row in plan.rows],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Project a Kanban Board into one marker-bounded "
                                                 "Vault checklist section (dry-run by default).")
    parser.add_argument("--db", required=True, type=Path, help="Board kanban.db path")
    parser.add_argument("--board", required=True, help="Board slug")
    parser.add_argument("--vault-root", required=True, type=Path, help="Vault root directory")
    parser.add_argument("--file", required=True, help="target file, relative to the vault root")
    parser.add_argument("--section", default="board", help="marker section name")
    parser.add_argument("--state-dir", type=Path, default=None, help="harness-local cursor directory")
    parser.add_argument("--writer", action="store_true", help="enable writer mode (off by default)")
    parser.add_argument("--dry-run", action="store_true", help="force dry-run even with --writer")
    parser.add_argument("--json", action="store_true", help="print the structured result")
    args = parser.parse_args(argv)
    try:
        settings = ProjectionSettings(board=args.board, db_path=args.db, vault_root=args.vault_root,
                                      file=args.file, section=args.section, writer=bool(args.writer),
                                      state_dir=args.state_dir)
        with ProjectionService(settings) as service:
            result = service.run(dry_run=True if args.dry_run else None)
    except ProjectionRefused as exc:
        print(f"refused: {exc.code}: {exc.message}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result_dict(result), indent=2, sort_keys=True))
    elif result.status == "dry_run":
        if result.diff:
            sys.stdout.write(result.diff)
        else:
            print("no changes")
    else:
        print(f"{result.status}: {result.plan.target} cursor={result.cursor_after}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
