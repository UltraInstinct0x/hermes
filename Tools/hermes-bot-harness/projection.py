"""Vault checklist projection of a Kanban Board (PR 5, docs/neo-autonomy.md §5).

Kanban is the only work record. The projection reads Board ``task_events`` through a cursor and
renders one marker-bounded checklist section. The target is resolved per Board, read-only, from
Hermes's projects store (``projects.board_slug`` and ``project_folders``): the Board's project
folder under the Vault root when it has one, else ``(600) Work/Projects/<project slug>/BOARD.md``,
else ``(600) Work/Projects/_boards/<board slug>.md`` for a Board with no project. The Vault root
``BOARD.md`` is never written. A missing note is created with the Vault frontmatter and a one-line
header linking the Board; the projection still owns only the marker-bounded section.

Dry-run is the default and prints the resolved path and why (linked folder / project slug / no
project) above a unified diff without writing anything. Writer mode sits behind a flag that is off;
it re-reads and hashes the section immediately before writing, aborts when the hash moved since the
diff was built (or a missing note appeared), and splices only between the markers. Task state is
never read back from the Vault: the Board database is the only source of state and the Vault
section is only compared, hashed and preserved.

The Vault API has no compare-and-swap and no lock shared with other writers (LiveSync, an editor,
another device). The remaining race window is documented in docs/neo-tasks.md §11.

The module is stdlib only, so its CLI runs without the Hermes runtime:

    python projection.py --db ~/.hermes/kanban.db --board default \\
        --vault-root ~/vault-write --projects-db ~/.hermes/profiles/hermesbot/projects.db \\
        --section board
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
from datetime import date
from pathlib import Path
from typing import Any, Callable

try:  # POSIX only; the Box and Mac are POSIX and the lock only serializes our own writers
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

BOARD_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
PROJECT_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
SECTION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
TASK_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
STATUS_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")

MARKER_TEMPLATE = '<!-- hermes-bot-harness:projection:{edge} section="{section}" -->'
STATE_VERSION = 1
DONE_STATES = frozenset({"done"})

PROJECT_ROOT = "(600) Work/Projects"
BOARD_NOTE = "BOARD.md"
NO_PROJECT_DIR = "_boards"

REASON_LINKED_FOLDER = "linked_folder"
REASON_PROJECT_SLUG = "project_slug"
REASON_NO_PROJECT = "no_project"
REASON_LABELS = {
    REASON_LINKED_FOLDER: "linked folder",
    REASON_PROJECT_SLUG: "project slug",
    REASON_NO_PROJECT: "no project",
}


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
    section: str = "board"
    writer: bool = False
    state_dir: Path | None = None
    projects_db: Path | None = None


@dataclass(frozen=True)
class ResolvedTarget:
    target: Path
    root: Path
    reason: str
    project_id: str | None = None
    project_slug: str | None = None
    project_name: str | None = None
    linked_folder: str | None = None

    @property
    def label(self) -> str:
        try:
            return self.target.relative_to(self.root).as_posix()
        except ValueError:
            return str(self.target)

    @property
    def why(self) -> str:
        label = REASON_LABELS.get(self.reason, self.reason)
        if self.project_slug:
            label += f"; project {self.project_slug}"
        return label


@dataclass(frozen=True)
class _ProjectFolder:
    path: str


@dataclass(frozen=True)
class _ProjectRecord:
    id: str
    slug: str
    name: str
    folders: tuple[_ProjectFolder, ...]


@dataclass(frozen=True)
class _VaultFolder:
    raw: str
    resolved: Path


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
    resolution: ResolvedTarget
    new_note: bool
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
    try:
        mode = stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        mode = 0o644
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


def default_projects_db() -> Path:
    """Hermes projects store for the active profile (``$HERMES_HOME/projects.db``)."""
    home = os.environ.get("HERMES_HOME", "").strip()
    base = Path(home).expanduser() if home else Path.home() / ".hermes"
    return base / "projects.db"


def settings_from_config(get_config: Callable[[str, Any], Any], *, hermes_root: Path,
                         hermes_home: Path | None = None) -> ProjectionSettings:
    """Read the ``projection`` block. ``writer`` is on only when the config value is literally true.

    The target is resolved from the Board's project, so ``projection.file`` is refused. The
    projects store is ``<hermes home>/projects.db`` (the profile's own store).
    """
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
    if raw.get("file") is not None:
        raise ProjectionRefused(
            "config_invalid",
            "projection.file is no longer used; each Board projects into its project's Vault folder")
    section = raw.get("section", "board")
    if not isinstance(section, str) or SECTION_RE.fullmatch(section) is None:
        raise ProjectionRefused("config_invalid", "projection.section is invalid")
    db_path = hermes_root / "kanban.db" if board == "default" else \
        hermes_root / "kanban" / "boards" / board / "kanban.db"
    if hermes_home is not None:
        home = Path(hermes_home)
    else:
        env_home = os.environ.get("HERMES_HOME", "").strip()
        home = Path(env_home).expanduser() if env_home else Path(hermes_root)
    return ProjectionSettings(board=board, db_path=db_path, vault_root=root_path,
                              section=section, writer=raw.get("writer") is True,
                              state_dir=hermes_root / "plugin-data" / "hermes-bot-harness" / "projection",
                              projects_db=home / "projects.db")


def _projects_uri(resolved: Path) -> str:
    """Read-only URI for the projects store.

    With no WAL or rollback journal beside the database, ``immutable=1`` keeps SQLite from
    creating ``-shm``/``-wal`` sidecars in the Hermes profile; a live WAL is read through
    ``mode=ro`` so its committed rows are visible. Neither writes the database.
    """
    sidecars = (Path(str(resolved) + "-wal"), Path(str(resolved) + "-journal"))
    if any(path.exists() for path in sidecars):
        return resolved.as_uri() + "?mode=ro"
    return resolved.as_uri() + "?mode=ro&immutable=1"


def _checked_project_slug(slug: str) -> str:
    if PROJECT_SLUG_RE.fullmatch(slug):
        return slug
    if ".." in slug or "/" in slug or "\\" in slug:
        raise ProjectionRefused("path_outside_root",
                                f"project slug {slug!r} is not a safe path segment")
    raise ProjectionRefused("project_invalid", "project slug is missing or invalid")


def _claims_vault(path: Path, roots: tuple[Path, ...]) -> bool:
    """True when a project folder spells a location inside the Vault root.

    Both the literal vault root and its resolved path count, so a symlinked Vault still matches.
    A path that climbs out with ``..`` is still caught by its literal prefix.
    """
    lexical = Path(os.path.normpath(str(path)))
    text = str(path)
    for root in roots:
        if lexical != root and root in lexical.parents:
            return True
        if text.startswith(str(root) + os.sep):
            return True
    return False


class ProjectionService:
    """Plan (dry-run) and apply (writer) one Board's checklist into its project's Vault note."""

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

    def _board_project(self) -> _ProjectRecord | None:
        """The unarchived project whose ``board_slug`` is this Board, read-only; None when absent."""
        path = self.settings.projects_db
        if path is None:
            return None
        try:
            resolved = Path(path).resolve(strict=True)
        except FileNotFoundError:
            return None
        except OSError:
            raise ProjectionRefused("projects_unavailable", "projects store cannot be resolved") from None
        if not resolved.is_file():
            raise ProjectionRefused("projects_unavailable", "projects store is not a file")
        try:
            conn = sqlite3.connect(_projects_uri(resolved), uri=True, timeout=1.0)
        except sqlite3.Error:
            raise ProjectionRefused("projects_unavailable", "projects store cannot be opened") from None
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA query_only = ON")
            tables = {str(row[0]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
            if "projects" not in tables:
                return None
            columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(projects)")}
            if "board_slug" not in columns:
                return None
            where = "board_slug = ?"
            if "archived" in columns:
                where += " AND archived = 0"
            order = " ORDER BY created_at ASC, id ASC" if "created_at" in columns else ""
            rows = conn.execute(f"SELECT id, slug, name FROM projects WHERE {where}{order}",
                                (self.settings.board,)).fetchall()
            if not rows:
                return None
            if len(rows) > 1:
                names = ", ".join(sorted(str(row["slug"]) for row in rows))
                raise ProjectionRefused(
                    "project_ambiguous",
                    f"several projects point at board {self.settings.board!r}: {names}")
            row = rows[0]
            folders: list[_ProjectFolder] = []
            if "project_folders" in tables:
                folder_columns = {str(item[1]) for item in conn.execute(
                    "PRAGMA table_info(project_folders)")}
                if {"project_id", "path"} <= folder_columns:
                    folders = [_ProjectFolder(path=str(item["path"])) for item in conn.execute(
                        "SELECT path FROM project_folders WHERE project_id = ? ORDER BY path ASC",
                        (row["id"],))]
            return _ProjectRecord(id=str(row["id"]), slug=str(row["slug"] or ""),
                                  name=str(row["name"] or ""), folders=tuple(folders))
        except sqlite3.Error:
            raise ProjectionRefused("projects_unavailable",
                                    "projects store could not be read") from None
        finally:
            conn.close()

    def _vault_folders(self, project: _ProjectRecord, resolved_root: Path) -> list[_VaultFolder]:
        """Folders of ``project`` that live inside the Vault root; escapes are refused."""
        raw_root = Path(os.path.abspath(os.path.expanduser(str(self.settings.vault_root))))
        roots = (raw_root, resolved_root)
        found: list[_VaultFolder] = []
        for folder in project.folders:
            text = folder.path.strip()
            if not text:
                continue
            candidate = Path(os.path.expanduser(text))
            if not candidate.is_absolute():
                continue
            if not _claims_vault(candidate, roots):
                continue  # a normal code folder outside the Vault; the project-slug fallback applies
            if ".." in candidate.parts:
                raise ProjectionRefused(
                    "path_outside_root",
                    f"project folder {text!r} uses '..'; refusing to leave the vault root")
            try:
                resolved = candidate.resolve(strict=False)
            except OSError:
                raise ProjectionRefused("vault_unavailable",
                                        "project folder cannot be resolved") from None
            if resolved == resolved_root:
                raise ProjectionRefused(
                    "root_board_forbidden",
                    f"project folder {text!r} resolves to the Vault root; the root BOARD.md is never written")
            if resolved_root not in resolved.parents:
                raise ProjectionRefused(
                    "path_outside_root",
                    f"project folder {text!r} resolves outside the vault root")
            found.append(_VaultFolder(raw=text, resolved=resolved))
        return found

    def _validated_target(self, candidate: Path, resolved_root: Path, reason: str, *,
                          project: _ProjectRecord | None = None,
                          linked_folder: str | None = None) -> ResolvedTarget:
        root_board = resolved_root / BOARD_NOTE
        if candidate == root_board:
            raise ProjectionRefused("root_board_forbidden",
                                    "the projection never writes the Vault root BOARD.md")
        try:
            resolved = candidate.resolve(strict=False)
        except OSError:
            raise ProjectionRefused("vault_unavailable", "projection target cannot be resolved") from None
        if resolved == root_board:
            raise ProjectionRefused("root_board_forbidden",
                                    "the projection never writes the Vault root BOARD.md")
        if resolved == resolved_root or resolved_root not in resolved.parents:
            raise ProjectionRefused("path_outside_root",
                                    "projection target resolves outside the vault root")
        return ResolvedTarget(target=resolved, root=resolved_root, reason=reason,
                              project_id=project.id if project else None,
                              project_slug=project.slug if project else None,
                              project_name=project.name if project else None,
                              linked_folder=linked_folder)

    def resolve(self) -> ResolvedTarget:
        """Where this Board's note lives, following the Vault folder convention, and why."""
        self._check_open()
        root = Path(self.settings.vault_root)
        if not root.is_dir():
            raise ProjectionRefused("vault_unavailable", "vault root is missing or not a directory")
        try:
            resolved_root = root.resolve(strict=True)
        except OSError:
            raise ProjectionRefused("vault_unavailable", "vault root cannot be resolved") from None
        project = self._board_project()
        if project is None:
            candidate = resolved_root / PROJECT_ROOT / NO_PROJECT_DIR / f"{self.settings.board}.md"
            return self._validated_target(candidate, resolved_root, REASON_NO_PROJECT)
        vault_folders = self._vault_folders(project, resolved_root)
        if len(vault_folders) > 1:
            names = ", ".join(folder.raw for folder in vault_folders)
            raise ProjectionRefused(
                "multiple_vault_folders",
                f"project {project.slug!r} has several Vault folders: {names}")
        if len(vault_folders) == 1:
            candidate = vault_folders[0].resolved / BOARD_NOTE
            return self._validated_target(candidate, resolved_root, REASON_LINKED_FOLDER,
                                          project=project, linked_folder=vault_folders[0].raw)
        slug = _checked_project_slug(project.slug)
        candidate = resolved_root / PROJECT_ROOT / slug / BOARD_NOTE
        return self._validated_target(candidate, resolved_root, REASON_PROJECT_SLUG, project=project)

    def _new_note_frame(self, resolution: ResolvedTarget) -> tuple[str, str]:
        """Frontmatter and the one-line header linking the Board, then the two marker lines."""
        today = date.today().isoformat()
        name = re.sub(r"\s+", " ", resolution.project_name or "").strip()
        name = re.sub(r"[\[\]\x00-\x1f]", "", name)[:80].strip()
        title = f"{name} Board" if name else f"Board: {self.settings.board}"
        prefix = ("---\n"
                  f"tags: [board, {self.settings.board}]\n"
                  f"created: {today}\n"
                  f"updated: {today}\n"
                  "---\n\n"
                  f"# [{title}](board://{self.settings.board})\n\n"
                  + start_marker(self.settings.section) + "\n")
        return prefix, end_marker(self.settings.section) + "\n"

    def _read_target(self, target: Path) -> str | None:
        try:
            data = target.read_bytes()
        except FileNotFoundError:
            return None
        except IsADirectoryError:
            raise ProjectionRefused("vault_unavailable", "projection target is a directory") from None
        except OSError:
            raise ProjectionRefused("vault_unavailable", "projection target file cannot be read") from None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            raise ProjectionRefused("file_unreadable", "projection target file is not UTF-8 text") from None

    def _ensure_parent(self, target: Path) -> None:
        try:
            resolved_root = Path(self.settings.vault_root).resolve(strict=True)
        except OSError:
            raise ProjectionRefused("vault_unavailable", "vault root cannot be resolved") from None
        parent = target.parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise ProjectionRefused("vault_unavailable", "projection folder could not be created") from None
        try:
            resolved_parent = parent.resolve(strict=True)
        except OSError:
            raise ProjectionRefused("vault_unavailable", "projection folder cannot be resolved") from None
        if not resolved_parent.is_dir():
            raise ProjectionRefused("vault_unavailable", "projection folder is not a directory")
        if resolved_parent == resolved_root or resolved_root not in resolved_parent.parents:
            raise ProjectionRefused("path_outside_root",
                                    "projection folder resolves outside the vault root")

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

    def _save_cursor(self, cursor: int, target: Path, reason: str) -> None:
        path = self._state_path()
        if path is None:
            return
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if (isinstance(existing, dict) and existing.get("cursor") == cursor
                    and existing.get("target") == str(target)):
                return
        except (OSError, ValueError):
            pass
        payload = {"version": STATE_VERSION, "board": self.settings.board,
                   "target": str(target), "reason": reason, "section": self.settings.section,
                   "cursor": int(cursor)}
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
        resolution = self.resolve()
        target = resolution.target
        text = self._read_target(target)
        new_note = text is None
        if new_note:
            text = ""
            body = ""
            prefix, suffix = self._new_note_frame(resolution)
            base_hash = section_hash("")
        else:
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
        diff = "" if projected == text else _unified_diff(text, projected, resolution.label)
        return ProjectionPlan(board=self.settings.board, target=target, section=self.settings.section,
                              resolution=resolution, new_note=new_note,
                              base_hash=base_hash, current_body=body, desired_body=desired_body,
                              diff=diff, cursor_before=cursor, cursor_after=cursor_after,
                              new_event_ids=tuple(event.id for event in new_events),
                              rows=tuple(rows), would_write=projected != text)

    def apply(self, plan: ProjectionPlan) -> ProjectionResult:
        self._check_open()
        if self.settings.writer is not True:
            raise ProjectionRefused("writer_disabled", "writer mode is off; the projection only dry-runs")
        resolution = self.resolve()
        if plan.target != resolution.target or plan.section != self.settings.section:
            raise ProjectionRefused("stale_plan", "plan does not belong to this target and section")
        with self._apply_lock():
            # Re-resolve and re-read immediately before writing: this is the only protection the
            # Vault offers, because it has no compare-and-swap.
            fresh = self.resolve()
            if fresh.target != plan.target:
                raise ProjectionRefused("stale_plan",
                                        "the resolved projection target changed since the diff was built")
            target = fresh.target
            text = self._read_target(target)
            if text is None:
                if not plan.new_note:
                    raise ProjectionRefused("stale_revision",
                                            "target file disappeared since the diff was built; write aborted")
                self._ensure_parent(target)
                if target.exists() or target.is_symlink():
                    raise ProjectionRefused("stale_revision",
                                            "target file appeared since the diff was built; write aborted")
                prefix, suffix = self._new_note_frame(fresh)
                projected = prefix + plan.desired_body + suffix
                try:
                    _atomic_replace(target, projected)
                except OSError:
                    raise ProjectionRefused("vault_unavailable",
                                            "projection target could not be written") from None
                self._save_cursor(plan.cursor_after, target, plan.resolution.reason)
                return ProjectionResult(status="written", plan=plan, wrote=True, diff=plan.diff,
                                        cursor_after=plan.cursor_after)
            if plan.new_note:
                raise ProjectionRefused("stale_revision",
                                        "target file appeared since the diff was built; write aborted")
            prefix, body, suffix = split_section(text, self.settings.section)
            if section_hash(body) != plan.base_hash:
                if body == plan.desired_body:
                    self._save_cursor(plan.cursor_after, target, plan.resolution.reason)
                    return ProjectionResult(status="unchanged", plan=plan, wrote=False,
                                            diff="", cursor_after=plan.cursor_after)
                raise ProjectionRefused("stale_revision",
                                        "section changed since the diff was built; write aborted")
            projected = prefix + plan.desired_body + suffix
            if projected == text:
                self._save_cursor(plan.cursor_after, target, plan.resolution.reason)
                return ProjectionResult(status="unchanged", plan=plan, wrote=False,
                                        diff="", cursor_after=plan.cursor_after)
            try:
                _atomic_replace(target, projected)
            except OSError:
                raise ProjectionRefused("vault_unavailable",
                                        "projection target could not be written") from None
            self._save_cursor(plan.cursor_after, target, plan.resolution.reason)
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
        "reason": plan.resolution.reason, "project": plan.resolution.project_slug,
        "new_note": plan.new_note,
        "base_hash": plan.base_hash, "desired_hash": section_hash(plan.desired_body),
        "events": list(plan.new_event_ids),
        "rows": [{"task_id": row.task_id, "state": row.state, "run_id": row.run_id,
                  "event_id": row.event_id} for row in plan.rows],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Project a Kanban Board into the Vault note of "
                                                 "its project, one marker-bounded checklist section "
                                                 "(dry-run by default).")
    parser.add_argument("--db", required=True, type=Path, help="Board kanban.db path")
    parser.add_argument("--board", required=True, help="Board slug")
    parser.add_argument("--vault-root", required=True, type=Path, help="Vault root directory")
    parser.add_argument("--projects-db", type=Path, default=None,
                        help="Hermes projects store (default: $HERMES_HOME/projects.db)")
    parser.add_argument("--section", default="board", help="marker section name")
    parser.add_argument("--state-dir", type=Path, default=None, help="harness-local cursor directory")
    parser.add_argument("--writer", action="store_true", help="enable writer mode (off by default)")
    parser.add_argument("--dry-run", action="store_true", help="force dry-run even with --writer")
    parser.add_argument("--json", action="store_true", help="print the structured result")
    args = parser.parse_args(argv)
    try:
        projects_db = args.projects_db if args.projects_db is not None else default_projects_db()
        settings = ProjectionSettings(board=args.board, db_path=args.db, vault_root=args.vault_root,
                                      section=args.section, writer=bool(args.writer),
                                      state_dir=args.state_dir, projects_db=projects_db)
        with ProjectionService(settings) as service:
            result = service.run(dry_run=True if args.dry_run else None)
    except ProjectionRefused as exc:
        print(f"refused: {exc.code}: {exc.message}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result_dict(result), indent=2, sort_keys=True))
    elif result.status == "dry_run":
        plan = result.plan
        print(f"target: {plan.target} ({plan.resolution.why})")
        if result.diff:
            sys.stdout.write(result.diff)
        else:
            print("no changes")
    else:
        plan = result.plan
        print(f"{result.status}: {plan.target} ({plan.resolution.why}) cursor={result.cursor_after}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
