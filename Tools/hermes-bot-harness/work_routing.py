"""Work routing: turn persistent chat work into one Kanban card, duplicate-safe.

PR 2a (docs/neo-autonomy.md §3, §5). The tools in this module are the only path for promoting
persistent work from Bot Chat or a normal chat into a Board card. Every handler validates
authority and scope before any write, serializes creation under one harness lock per Board, and
keeps card identity on ``tasks.id`` inside that Board. Promotion lineage goes onto native task
events; no second store is created.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

LOGGER = logging.getLogger("hermes_bot_harness.work_routing")

BOARD_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
PROFILE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
TASK_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
TENANT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
SKILL_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")

PROMOTION_EVENT = "work_promoted"
CHILD_EVENT = "work_child_linked"
CONTINUE_EVENT = "work_continued"
OUTCOME_EVENT = "work_promotion_outcome"
SCHEMA_VERSION = 1

DEFAULT_GOAL_MAX_TURNS = 20
MAX_TITLE = 200
MAX_BODY = 16000
MAX_TRIGGER = 400
MAX_NOTE = 2000
MAX_PARENTS = 16

UNKNOWN = "unknown"

_FALLBACK_SECRETS = re.compile(
    r"(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"sk-[A-Za-z0-9_-]{16,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|"
    r"AIza[0-9A-Za-z_-]{30,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})"
)

GAP_COUNTS: dict[str, int] = {}
_GAP_LOCK = threading.Lock()
_BOARD_LOCKS: dict[str, threading.Lock] = {}
_BOARD_LOCKS_GUARD = threading.Lock()


class Refused(ValueError):
    """An out-of-scope or invalid call. Raised before any write."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def redact(value: Any) -> str:
    """Strip secret-looking text the same way the gateway does when it can."""
    text = str(value)
    try:
        from agent.redact import redact_sensitive_text

        text = redact_sensitive_text(text, force=True)
    except Exception:
        text = _FALLBACK_SECRETS.sub("[REDACTED]", text)
    return _FALLBACK_SECRETS.sub("[REDACTED]", text)


def opaque(*parts: Any) -> str:
    """Same hash construction as receipts.opaque, kept local for standalone tests."""
    return hashlib.sha256(json.dumps([str(part) for part in parts], separators=(",", ":")).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Policy:
    enabled: bool = False
    profile: str = "hermesbot"
    boards: tuple[str, ...] = ("default",)
    profiles: tuple[str, ...] = ("hermesbot",)
    workers: tuple[str, ...] = ("hermesbot",)
    tenants: tuple[str, ...] = ()
    workspace_roots: tuple[Path, ...] = ()
    goal_max_turns: int = DEFAULT_GOAL_MAX_TURNS

    @property
    def board(self) -> str:
        return self.boards[0]


def policy_from_settings(get_config: Callable[[str, Any], Any], profile: str) -> Policy:
    raw = get_config("work_routing", {})
    if not isinstance(raw, dict):
        raw = {}
    board = raw.get("board") or get_config("kanban_board", "default") or "default"
    boards = raw.get("boards")
    if not isinstance(boards, list) or not boards:
        boards = [board]
    boards = tuple(str(b) for b in boards if isinstance(b, str) and BOARD_RE.fullmatch(b))
    if not boards:
        boards = ("default",)
    profiles = raw.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        profiles = [profile]
    profiles = tuple(p for p in profiles if isinstance(p, str) and PROFILE_RE.fullmatch(p))
    workers = raw.get("workers")
    if not isinstance(workers, list) or not workers:
        workers = list(profiles)
    workers = tuple(p for p in workers if isinstance(p, str) and PROFILE_RE.fullmatch(p))
    tenants = raw.get("tenants")
    if not isinstance(tenants, list) or not tenants:
        tenants = [raw.get("tenant")] if raw.get("tenant") else []
    tenants = tuple(t for t in tenants if isinstance(t, str) and TENANT_RE.fullmatch(t))
    roots: list[Path] = []
    raw_roots = raw.get("workspace_roots")
    if isinstance(raw_roots, list):
        for item in raw_roots:
            if isinstance(item, str) and item.strip():
                path = Path(item.strip()).expanduser()
                if path.is_absolute():
                    roots.append(path.resolve(strict=False))
    max_turns = raw.get("goal_max_turns", DEFAULT_GOAL_MAX_TURNS)
    if not isinstance(max_turns, int) or isinstance(max_turns, bool) or max_turns < 1:
        max_turns = DEFAULT_GOAL_MAX_TURNS
    max_turns = min(max_turns, DEFAULT_GOAL_MAX_TURNS)
    enabled = raw.get("enabled") is True
    return Policy(enabled=enabled, profile=profile, boards=boards, profiles=profiles, workers=workers,
                  tenants=tenants, workspace_roots=tuple(roots), goal_max_turns=max_turns)


@dataclass(frozen=True)
class Caller:
    profile: str
    session_id: str = ""
    env: Mapping[str, str] = field(default_factory=dict)
    worker_task: str = ""
    worker_run: str = ""
    tenant: str = ""

    def __post_init__(self):
        # A Caller built straight from a worker's environment keeps the same scope as
        # caller_from_context: explicit fields win, env fills the rest.
        for attr, key in (("session_id", "HERMES_SESSION_ID"), ("worker_task", "HERMES_KANBAN_TASK"),
                          ("worker_run", "HERMES_KANBAN_RUN_ID"), ("tenant", "HERMES_TENANT")):
            if not getattr(self, attr):
                value = str(self.env.get(key) or "").strip()
                if value:
                    object.__setattr__(self, attr, value)


def caller_from_context(profile: str, session_id: str = "", env: Mapping[str, str] | None = None) -> Caller:
    environ = os.environ if env is None else env
    return Caller(profile=profile, session_id=str(session_id or "").strip(), env=dict(environ))


def _expected_board_path(board: str) -> Path:
    from hermes_cli.kanban_db import kanban_home

    root = Path(kanban_home())
    return root / "kanban.db" if board == "default" else root / "kanban" / "boards" / board / "kanban.db"


def _kanban():
    from hermes_cli import kanban_db as kb

    return kb


def _txn():
    from hermes_cli.kanban_db_connect import connect, write_txn

    return connect, write_txn


def _connect(board: str):
    connect, _ = _txn()
    conn = connect(board=board)
    conn.row_factory = sqlite3.Row
    return conn


@contextlib.contextmanager
def board_lock(board: str):
    """One harness lock per Board: serializes lookup-then-create across threads and processes."""
    from hermes_cli.kanban_db import kanban_home

    directory = Path(kanban_home()) / "plugin-data" / "hermes-bot-harness" / "work-routing" / "locks"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / f"board-{board}.lock"
    with _BOARD_LOCKS_GUARD:
        local = _BOARD_LOCKS.setdefault(str(path), threading.Lock())
    with local:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _count_gap(field: str) -> None:
    with _GAP_LOCK:
        GAP_COUNTS[field] = GAP_COUNTS.get(field, 0) + 1


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _normalise_key(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    key = value.strip()
    if not key or len(key) > 200 or not re.fullmatch(r"[A-Za-z0-9_.:\-]+", key):
        return ""
    return key


def _derive_operation_key(board: str, session_id: str, trigger: str) -> str:
    material = "\0".join(("work-routing", board, session_id or "", trigger or ""))
    return "auto:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


def _clean_text(value: Any, limit: int) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return text[:limit]


def _criteria_items(value: Any) -> list[str]:
    if isinstance(value, str):
        raw = [line.strip() for line in value.splitlines() if line.strip()]
    elif isinstance(value, (list, tuple)):
        raw = [str(item).strip() for item in value if str(item).strip()]
    else:
        raw = []
    items: list[str] = []
    for line in raw:
        line = line.lstrip("-*• ").strip()
        if line:
            items.append(redact(line))
    return items


def compose_body(body: Any, criteria: Any) -> str:
    text = _clean_text(redact(body or ""), MAX_BODY)
    items = _criteria_items(criteria)
    if not text:
        raise Refused("body", "body is required")
    if not items:
        raise Refused("acceptance_criteria", "acceptance_criteria is required: the card body states its acceptance criteria")
    final = text + "\n\n## Acceptance criteria\n" + "\n".join("- " + item for item in items)
    if len(final) > MAX_BODY:
        raise Refused("body", f"composed body exceeds {MAX_BODY} characters")
    return final


def _check_scope(caller: Caller, policy: Policy, board: str) -> None:
    if not policy.enabled:
        raise Refused("disabled", "work routing is disabled (work_routing.enabled is not true)")
    if not BOARD_RE.fullmatch(board) or board not in policy.boards:
        raise Refused("board", f"board {board!r} is not in this caller's permission scope")
    if not PROFILE_RE.fullmatch(caller.profile or "") or caller.profile not in policy.profiles:
        raise Refused("profile", f"profile {caller.profile!r} may not promote or continue work")
    env = caller.env
    pinned_board = str(env.get("HERMES_KANBAN_BOARD") or "").strip()
    if pinned_board and pinned_board != board:
        raise Refused("board", f"this process is pinned to board {pinned_board!r}, not {board!r}")
    pinned_db = str(env.get("HERMES_KANBAN_DB") or "").strip()
    if pinned_db and Path(pinned_db).expanduser().resolve() != _expected_board_path(board).resolve():
        raise Refused("board", "this process is pinned to a different Kanban DB than the requested board")


def _check_worker_run(caller: Caller, conn: sqlite3.Connection) -> None:
    """A worker process may only act through its own claimed card and current run."""
    if not caller.worker_task:
        return
    if not TASK_ID_RE.fullmatch(caller.worker_task):
        raise Refused("run", "worker card id is not valid")
    if not caller.worker_run.isdecimal():
        raise Refused("run", "worker process has no pinned run id")
    row = conn.execute("SELECT id, current_run_id FROM tasks WHERE id = ?", (caller.worker_task,)).fetchone()
    if row is None:
        raise Refused("card", "worker card does not exist on this board")
    if row["current_run_id"] != int(caller.worker_run):
        raise Refused("run", "worker run is stale: the card is owned by another run")
    run = conn.execute("SELECT id FROM task_runs WHERE id = ? AND task_id = ?",
                       (int(caller.worker_run), caller.worker_task)).fetchone()
    if run is None:
        raise Refused("run", "worker run row does not belong to this card")


def _check_tenant(policy: Policy, caller: Caller, requested: Any, card_tenant: str | None = None,
                  parent_tenants: list[str | None] | None = None) -> str | None:
    effective = requested.strip() if isinstance(requested, str) and requested.strip() else caller.tenant or None
    if effective is not None:
        if not TENANT_RE.fullmatch(effective):
            raise Refused("tenant", "tenant is not valid")
        if policy.tenants and effective not in policy.tenants:
            raise Refused("tenant", f"tenant {effective!r} is not in this caller's permission scope")
    elif policy.tenants:
        raise Refused("tenant", "tenant is required in this caller's permission scope")
    if caller.worker_task and caller.tenant and effective and caller.tenant != effective:
        raise Refused("tenant", "a worker may not act for another tenant")
    if card_tenant is not None:
        if policy.tenants and card_tenant not in policy.tenants:
            raise Refused("tenant", "card belongs to a tenant outside this caller's scope")
        if effective is None:
            raise Refused("tenant", "tenant scope is required to act on this card")
        if card_tenant != effective:
            raise Refused("tenant", "card belongs to another tenant")
    for pt in parent_tenants or []:
        if pt and effective and pt != effective:
            raise Refused("tenant", "parent card belongs to another tenant")
        if pt and not effective:
            raise Refused("tenant", "tenant scope is required to link to this parent card")
    return effective


def _check_workspace(policy: Policy, kind: Any, path: Any) -> tuple[str | None, str | None]:
    if kind in (None, ""):
        kind = None
    if kind is not None and kind not in ("scratch", "dir", "worktree"):
        raise Refused("workspace", "workspace_kind must be scratch, dir or worktree")
    if path in (None, ""):
        if kind == "dir":
            raise Refused("workspace", "workspace_kind dir requires workspace_path")
        return kind, None
    if kind is None:
        raise Refused("workspace", "workspace_path requires workspace_kind dir or worktree")
    if kind == "scratch":
        raise Refused("workspace", "workspace_kind scratch takes no workspace_path")
    raw = str(path).strip()
    candidate = Path(raw)
    if not candidate.is_absolute():
        raise Refused("workspace", "workspace_path must be absolute")
    if ".." in candidate.parts:
        raise Refused("workspace", "workspace_path must not contain parent traversal")
    resolved = candidate.expanduser().resolve(strict=False)
    if not policy.workspace_roots:
        raise Refused("workspace", "workspace_path is refused: work_routing.workspace_roots is not configured")
    if not any(_is_within(resolved, root) for root in policy.workspace_roots):
        raise Refused("workspace", "workspace_path is outside the allowed workspace roots")
    return kind, str(resolved)


def _check_parents_shape(parents: Any) -> list[str]:
    if parents is None:
        return []
    if not isinstance(parents, (list, tuple)) or len(parents) > MAX_PARENTS:
        raise Refused("parents", f"parents must be a list of at most {MAX_PARENTS} card ids")
    out: list[str] = []
    for item in parents:
        if not isinstance(item, str) or not TASK_ID_RE.fullmatch(item.strip()):
            raise Refused("parents", "parent card id is not valid")
        pid = item.strip()
        if pid in out:
            raise Refused("parents", "parent card id is repeated")
        out.append(pid)
    return out


def _check_parents_conn(conn: sqlite3.Connection, parents: list[str]) -> list[str | None]:
    if not parents:
        return []
    rows = {r["id"]: r for r in conn.execute(
        "SELECT id, status, tenant FROM tasks WHERE id IN (" + ",".join("?" * len(parents)) + ")", parents)}
    missing = [pid for pid in parents if pid not in rows]
    if missing:
        raise Refused("parents", "unknown parent card(s): " + ", ".join(missing))
    archived = [pid for pid in parents if rows[pid]["status"] == "archived"]
    if archived:
        raise Refused("parents", "archived card(s) cannot be a prerequisite: " + ", ".join(archived))
    return [rows[pid]["tenant"] for pid in parents]


def _check_goal(policy: Policy, goal_mode: Any, goal_max_turns: Any) -> tuple[bool, int | None]:
    if not isinstance(goal_mode, bool):
        raise Refused("goal_mode", "goal_mode must be true or false")
    if goal_max_turns is None:
        if not goal_mode:
            return False, None
        return True, policy.goal_max_turns
    if isinstance(goal_max_turns, bool) or not isinstance(goal_max_turns, int):
        raise Refused("goal_max_turns", "goal_max_turns must be an integer")
    if not goal_mode:
        raise Refused("goal_max_turns", "goal_max_turns is only valid when goal_mode is true")
    if goal_max_turns < 1 or goal_max_turns > policy.goal_max_turns:
        raise Refused("goal_max_turns", f"goal_max_turns must be between 1 and {policy.goal_max_turns}")
    return True, goal_max_turns


def _manifest_ref(profile: str, session_id: str) -> str:
    """PR 1 capability manifest ref for this exact session, or unknown. Never guesses by time."""
    if not session_id:
        return UNKNOWN
    from hermes_cli.kanban_db import kanban_home

    path = Path(kanban_home()) / "plugin-data" / "hermes-bot-harness" / profile / "receipts.sqlite3"
    if not path.is_file():
        return UNKNOWN
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.5)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT cursor FROM receipts WHERE source = ? AND account = ? ORDER BY id DESC LIMIT 1",
                ("autonomy-manifest", opaque(session_id)),
            ).fetchone()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("work-routing could not read capability manifest ref: %s", type(exc).__name__)
        return UNKNOWN
    return str(row["cursor"]) if row and row["cursor"] else UNKNOWN


def _persisted_session(profile: str, session_id: str) -> str | None:
    """Return session_id only when it exists in the profile's own session store (provenance)."""
    if not session_id:
        return None
    try:
        from hermes_constants import get_default_hermes_root

        root = get_default_hermes_root()
        home = root / "profiles" / profile if profile != "default" else root
        path = Path(home) / "state.db"
        if not path.is_file():
            return None
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.5)
        try:
            row = conn.execute("SELECT 1 FROM sessions WHERE id = ? LIMIT 1", (session_id,)).fetchone()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return None
    return session_id if row else None


def _json_payload(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            value = json.loads(raw)
        except Exception:  # noqa: BLE001
            return {}
        return value if isinstance(value, dict) else {}
    return {}


def promoted_event(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = ? ORDER BY id ASC LIMIT 1",
        (task_id, PROMOTION_EVENT),
    ).fetchone()
    return _json_payload(row["payload"]) if row else None


def linked_children(conn: sqlite3.Connection, task_id: str) -> list[str]:
    """Children linked to this card through native prerequisite edges."""
    try:
        return [str(child) for child in _kanban().child_ids(conn, task_id)]
    except Exception:  # noqa: BLE001
        return []


def linked_children_events(conn: sqlite3.Connection, parent_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = ? ORDER BY id ASC",
        (parent_id, CHILD_EVENT),
    ).fetchall()
    return [_json_payload(row["payload"]) for row in rows]


def stopped_by_operator(conn: sqlite3.Connection, task_id: str) -> bool:
    """True when the card's latest run ended in an operator Stop.

    A run's ``reclaimed`` outcome is not enough: the dispatcher also reclaims an expired claim,
    an archive mid-run and an ancestor reopened, and ``reassign`` reclaims before handing the card
    on. Stop is the manual reclaim (``reclaim_task``: the ``reclaimed`` event's ``manual`` flag)
    of the latest run that no later assignment superseded.
    """
    run = conn.execute(
        "SELECT id, outcome FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 1", (task_id,)
    ).fetchone()
    if run is None or run["outcome"] != "reclaimed":
        return False
    event = conn.execute(
        "SELECT id, payload FROM task_events WHERE task_id = ? AND kind = 'reclaimed' AND run_id = ? "
        "ORDER BY id DESC LIMIT 1", (task_id, run["id"]),
    ).fetchone()
    if event is None:
        return False
    payload = _json_payload(event["payload"])
    if payload.get("manual") is not True or payload.get("reason") == "reassign":
        return False
    reassigned = conn.execute(
        "SELECT 1 FROM task_events WHERE task_id = ? AND kind = 'assigned' AND id > ? LIMIT 1",
        (task_id, event["id"]),
    ).fetchone()
    return reassigned is None


class WorkRouter:
    def __init__(self, policy: Policy, *, gap_sink: Callable[[str, str, str], None] | None = None,
                 clock: Callable[[], float] = time.time):
        self.policy = policy
        self.gap_sink = gap_sink
        self.clock = clock

    # -- internal helpers ---------------------------------------------------------------------
    def _gap(self, field: str, task_id: str, operation_key: str) -> None:
        _count_gap(field)
        LOGGER.warning("work-routing promotion gap: %s (card %s)", field, task_id)
        if self.gap_sink is not None:
            try:
                self.gap_sink(field, task_id, operation_key)
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("work-routing gap sink failed: %s", type(exc).__name__)

    def _board_arg(self, board: Any) -> str:
        if board in (None, ""):
            return self.policy.board
        if not isinstance(board, str) or not BOARD_RE.fullmatch(board):
            raise Refused("board", "board is not a valid board slug")
        return board

    def _check_decision(self, conn: sqlite3.Connection, task_id: str) -> None:
        if stopped_by_operator(conn, task_id):
            raise Refused("stopped", "the card was stopped; there is no automatic continuation after Stop")

    # -- promotion ----------------------------------------------------------------------------
    def promote(self, caller: Caller, *, title: Any, body: Any, acceptance_criteria: Any, assignee: Any,
                trigger: Any = None, operation_key: Any = None, board: Any = None, parents: Any = None,
                goal_mode: Any = False, goal_max_turns: Any = None, tenant: Any = None,
                workspace_kind: Any = None, workspace_path: Any = None, branch_name: Any = None,
                project: Any = None, priority: Any = None, skills: Any = None, model: Any = None,
                provider: Any = None, completion_contract: Any = None) -> dict:
        """Create one card for the operation key, or return the existing card untouched."""
        policy = self.policy
        board_slug = self._board_arg(board)
        _check_scope(caller, policy, board_slug)

        title_clean = _clean_text(redact(title or ""), MAX_TITLE).replace("\n", " ").strip()
        if not title_clean:
            raise Refused("title", "title is required")
        body_final = compose_body(body, acceptance_criteria)
        trigger_clean = _clean_text(redact(trigger or ""), MAX_TRIGGER)
        trigger_clean = " ".join(trigger_clean.split())
        # Re-clean after collapse so the limit still holds.
        trigger_clean = trigger_clean[:MAX_TRIGGER]

        assignee_clean = str(assignee).strip() if isinstance(assignee, str) else ""
        if not PROFILE_RE.fullmatch(assignee_clean) or assignee_clean not in policy.workers:
            raise Refused("assignee", f"worker profile {assignee_clean!r} is not in this caller's permission scope")

        kind_clean, path_clean = _check_workspace(policy, workspace_kind, workspace_path)
        effective_tenant = _check_tenant(policy, caller, tenant)
        parent_ids = _check_parents_shape(parents)
        goal_mode_clean, turns_clean = _check_goal(policy, goal_mode, goal_max_turns)

        model_clean = str(model).strip() if isinstance(model, str) and model.strip() else None
        provider_clean = str(provider).strip() if isinstance(provider, str) and provider.strip() else None
        if provider_clean and not model_clean:
            raise Refused("provider", "provider requires a model")
        branch_clean = str(branch_name).strip() if isinstance(branch_name, str) and branch_name.strip() else None
        project_clean = str(project).strip() if isinstance(project, str) and project.strip() else None
        contract_clean = (str(completion_contract).strip()
                          if isinstance(completion_contract, str) and completion_contract.strip() else None)
        priority_clean: int | None = None
        if priority is not None:
            if isinstance(priority, bool) or not isinstance(priority, int):
                raise Refused("priority", "priority must be an integer")
            priority_clean = priority
        skills_clean: tuple[str, ...] = ()
        if skills is not None:
            if not isinstance(skills, (list, tuple)) or not all(isinstance(s, str) and SKILL_NAME_RE.fullmatch(s) for s in skills):
                raise Refused("skills", "skills must be a list of skill names")
            skills_clean = tuple(skills)

        key = _normalise_key(operation_key)
        if operation_key not in (None, "") and not key:
            raise Refused("operation_key", "operation_key contains invalid characters")
        if not key:
            if not (caller.session_id and trigger_clean):
                raise Refused("operation_key", "operation_key is required when the session or trigger is missing")
            key = _derive_operation_key(board_slug, caller.session_id, trigger_clean)

        path = _expected_board_path(board_slug)
        if not path.is_file():
            raise Refused("board", f"board {board_slug!r} is not initialised")

        connect, write_txn = _txn()
        kb = _kanban()

        with board_lock(board_slug):
            conn = _connect(board_slug)
            try:
                _check_worker_run(caller, conn)
                existing = self._lookup_operation(conn, key)
                if existing is not None:
                    return self._duplicate_result(conn, existing, key, board_slug)

                parent_tenants = _check_parents_conn(conn, parent_ids)
                _check_tenant(policy, caller, tenant, parent_tenants=parent_tenants)

                try:
                    task_id = kb.create_task(
                        conn,
                        title=title_clean,
                        body=body_final,
                        assignee=assignee_clean,
                        created_by=caller.profile,
                        parents=tuple(parent_ids),
                        tenant=effective_tenant,
                        priority=priority_clean,
                        workspace_kind=kind_clean,
                        workspace_path=path_clean,
                        branch_name=branch_clean,
                        project_id=project_clean,
                        idempotency_key=key,
                        skills=skills_clean,
                        model_override=model_clean,
                        provider_override=provider_clean,
                        goal_mode=goal_mode_clean,
                        goal_max_turns=turns_clean,
                        session_id=_persisted_session(caller.profile, caller.session_id),
                        creator_task_id=caller.worker_task or None,
                        completion_contract=contract_clean,
                        board=board_slug,
                    )
                except ValueError as exc:
                    raise Refused("invalid", str(exc)) from exc

                task = kb.get_task(conn, task_id)
                stored_body = (task.body or "") if task is not None else body_final
                body_sha = hashlib.sha256(stored_body.encode("utf-8")).hexdigest()

                record = {
                    "schema_version": SCHEMA_VERSION,
                    "operation_key": key,
                    "board": board_slug,
                    "source_session_ref": opaque(caller.session_id) if caller.session_id else UNKNOWN,
                    "promotion_trigger": trigger_clean or UNKNOWN,
                    "body_sha256": body_sha,
                    "parent_ids": list(parent_ids),
                    "child_ids": [],
                    "worker_profile": assignee_clean,
                    "model_override": model_clean,
                    "provider_override": provider_clean,
                    "goal_mode": goal_mode_clean,
                    "goal_max_turns": turns_clean,
                    "capability_manifest_ref": _manifest_ref(caller.profile, caller.session_id),
                    "retry_outcome": UNKNOWN,
                    "completion_outcome": UNKNOWN,
                    "outcome_ref": f"native:board/{board_slug}/tasks/{task_id}/runs",
                    "promoted_at": int(self.clock()),
                }
                gaps = [field for field in ("source_session_ref", "promotion_trigger", "capability_manifest_ref")
                        if record[field] == UNKNOWN]
                record["unknown_refs"] = gaps
                try:
                    with write_txn(conn):
                        kb._append_event(conn, task_id, PROMOTION_EVENT, record)
                        # The prerequisite card's side of every edge is recorded on that card as
                        # a native event when the dependent card is promoted; nothing is inferred.
                        for parent_id in parent_ids:
                            kb._append_event(conn, parent_id, CHILD_EVENT, {
                                "schema_version": SCHEMA_VERSION,
                                "board": board_slug,
                                "operation_key": key,
                                "child_task_id": task_id,
                                "promoted_from_session": record["source_session_ref"],
                                "recorded_at": int(self.clock()),
                            })
                except Exception as exc:  # noqa: BLE001
                    LOGGER.warning("work-routing could not append promotion record for %s: %s", task_id, type(exc).__name__)
                    self._gap("promotion_record", task_id, key)
                    gaps = gaps + ["promotion_record"]

                for field in gaps:
                    if field != "promotion_record":
                        self._gap(field, task_id, key)

                fresh = kb.get_task(conn, task_id)
                return {
                    "ok": True,
                    "task_id": task_id,
                    "board": board_slug,
                    "status": fresh.status if fresh is not None else None,
                    "created": True,
                    "duplicate": False,
                    "parents": list(parent_ids),
                    "body_sha256": body_sha,
                    "promotion_record": record,
                    "gaps": gaps,
                }
            finally:
                conn.close()

    def _lookup_operation(self, conn: sqlite3.Connection, key: str):
        return conn.execute(
            "SELECT id, status, title FROM tasks WHERE idempotency_key = ? "
            "ORDER BY (status = 'archived') ASC, created_at DESC, id DESC LIMIT 1",
            (key,),
        ).fetchone()

    def _duplicate_result(self, conn: sqlite3.Connection, row, key: str, board: str) -> dict:
        task_id = row["id"]
        task = self._safe_task(conn, task_id)
        record = promoted_event(conn, task_id) or {}
        if record:
            record["child_ids"] = linked_children(conn, task_id)
        stopped = False
        try:
            stopped = stopped_by_operator(conn, task_id)
        except sqlite3.Error:
            pass
        return {
            "ok": True,
            "task_id": task_id,
            "board": board,
            "status": (task.status if task is not None else row["status"]),
            "created": False,
            "duplicate": True,
            "stopped": stopped,
            "operation_key": key,
            "promotion_record": record or None,
            "gaps": [],
        }

    @staticmethod
    def _safe_task(conn: sqlite3.Connection, task_id: str):
        try:
            return _kanban().get_task(conn, task_id)
        except Exception:  # noqa: BLE001
            return None

    # -- continuation -------------------------------------------------------------------------
    def continue_card(self, caller: Caller, *, task_id: Any, note: Any = None, trigger: Any = None,
                      operation_key: Any = None, board: Any = None) -> dict:
        """Record an explicit continuation of an existing card from any authorised chat."""
        policy = self.policy
        board_slug = self._board_arg(board)
        _check_scope(caller, policy, board_slug)

        if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id.strip()):
            raise Refused("card", "task_id must be an existing card id (tasks.id) on the board")
        task_clean = task_id.strip()
        if caller.worker_task and caller.worker_task != task_clean:
            raise Refused("card", "a worker may only continue its own card")
        note_clean = _clean_text(redact(note or ""), MAX_NOTE) if note not in (None, "") else ""
        trigger_clean = " ".join(_clean_text(redact(trigger or ""), MAX_TRIGGER).split())[:MAX_TRIGGER]
        key = _normalise_key(operation_key)
        if operation_key not in (None, "") and not key:
            raise Refused("operation_key", "operation_key contains invalid characters")

        path = _expected_board_path(board_slug)
        if not path.is_file():
            raise Refused("board", f"board {board_slug!r} is not initialised")

        connect, write_txn = _txn()
        kb = _kanban()
        with board_lock(board_slug):
            conn = _connect(board_slug)
            try:
                _check_worker_run(caller, conn)
                # Card identity is looked up only by tasks.id inside this board, never by title.
                row = conn.execute("SELECT id, status, tenant FROM tasks WHERE id = ?", (task_clean,)).fetchone()
                if row is None:
                    raise Refused("card", f"card {task_clean!r} does not exist on board {board_slug!r}")
                effective_tenant = _check_tenant(policy, caller, None, card_tenant=row["tenant"])
                if row["status"] == "archived":
                    raise Refused("card", "an archived card cannot be continued")
                self._check_decision(conn, task_clean)

                if key:
                    prior = conn.execute(
                        "SELECT id FROM task_events WHERE task_id = ? AND kind = ? "
                        "AND json_extract(payload, '$.operation_key') = ? LIMIT 1",
                        (task_clean, CONTINUE_EVENT, key),
                    ).fetchone()
                    if prior is not None:
                        task = kb.get_task(conn, task_clean)
                        return {"ok": True, "task_id": task_clean, "board": board_slug,
                                "status": task.status if task is not None else row["status"],
                                "continued": False, "duplicate": True, "operation_key": key}

                payload = {
                    "schema_version": SCHEMA_VERSION,
                    "operation_key": key or None,
                    "board": board_slug,
                    "source_session_ref": opaque(caller.session_id) if caller.session_id else UNKNOWN,
                    "promotion_trigger": trigger_clean or UNKNOWN,
                    "worker_profile": caller.profile,
                    "tenant": effective_tenant,
                    "recorded_at": int(self.clock()),
                }
                gaps = [f for f in ("source_session_ref", "promotion_trigger") if payload[f] == UNKNOWN]
                with write_txn(conn):
                    kb._append_event(conn, task_clean, CONTINUE_EVENT, payload)
                    if note_clean:
                        kb._insert_comment(conn, task_clean, caller.profile, note_clean, int(self.clock()))
                for field in gaps:
                    self._gap(field, task_clean, key or "continue")
                task = kb.get_task(conn, task_clean)
                return {
                    "ok": True,
                    "task_id": task_clean,
                    "board": board_slug,
                    "status": task.status if task is not None else row["status"],
                    "continued": True,
                    "duplicate": False,
                    "operation_key": key or None,
                    "source_session_ref": payload["source_session_ref"],
                    "gaps": gaps,
                }
            finally:
                conn.close()


def record_completion(*, board: Any = None, task_id: Any = None, run_id: Any = None,
                      summary: Any = None) -> bool:
    """Append the native retry and completion outcome to a promoted card's record (best effort).

    Called from the ``kanban_task_completed`` hook after the completion committed. Each card keeps
    one outcome event; duplicate calls (hook replay) are ignored. Never raises and never blocks a
    completion.
    """
    try:
        if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id):
            return False
        board_slug = board if isinstance(board, str) and BOARD_RE.fullmatch(board) else "default"
        path = _expected_board_path(board_slug)
        if not path.is_file():
            return False
        connect, write_txn = _txn()
        kb = _kanban()
        conn = _connect(board_slug)
        try:
            if promoted_event(conn, task_id) is None:
                return False
            prior = conn.execute(
                "SELECT id FROM task_events WHERE task_id = ? AND kind = ? LIMIT 1", (task_id, OUTCOME_EVENT)
            ).fetchone()
            if prior is not None:
                return False
            runs = kb.list_runs(conn, task_id)
            outcomes = [{"run_id": r.id, "status": r.status, "outcome": r.outcome} for r in runs]
            payload = {
                "schema_version": SCHEMA_VERSION,
                "board": board_slug,
                "task_id": task_id,
                "run_id": run_id,
                "completion_outcome": "completed",
                "retry_outcome": {
                    "attempts": len(runs),
                    "failed_attempts": sum(1 for r in runs if r.outcome not in (None, "completed")),
                    "runs": outcomes,
                },
                "summary": _clean_text(redact(summary or ""), 400) or None,
                "recorded_at": int(time.time()),
            }
            with write_txn(conn):
                kb._append_event(conn, task_id, OUTCOME_EVENT, payload)
            return True
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        _count_gap("outcome_record")
        LOGGER.warning("work-routing outcome record failed for %s: %s", task_id, type(exc).__name__)
        return False


# -- tool schemas and handlers -----------------------------------------------------------------

_PROMOTE_SCHEMA = {
    "name": "work_promote",
    "description": (
        "Promote persistent work from this chat into one Kanban card on the pilot Board. Call this when "
        "the person asks for work that must survive the conversation or run beyond one turn. The card is "
        "created once per operation_key: repeating or reconnecting returns the same tasks.id. Pass the "
        "request that asked for the card as trigger, state the acceptance criteria, and set goal_mode "
        "true with goal_max_turns for work that needs several turns. Use parents only for real "
        "prerequisite cards (Goal -> Subgoal -> Todo), never to group siblings."
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "required": ["title", "body", "acceptance_criteria", "assignee", "trigger"],
        "properties": {
            "operation_key": {"type": "string", "description": "Stable key for this request (same key = same card)."},
            "title": {"type": "string"},
            "body": {"type": "string", "description": "Only what the person asked to become the task."},
            "acceptance_criteria": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            "assignee": {"type": "string", "description": "Worker profile that runs the card."},
            "trigger": {"type": "string", "description": "Short quote of the request that asked for the card."},
            "parents": {"type": "array", "items": {"type": "string"}, "description": "Real prerequisite card ids."},
            "goal_mode": {"type": "boolean", "description": "Run a native multi-turn goal loop."},
            "goal_max_turns": {"type": "integer", "minimum": 1},
            "tenant": {"type": "string"},
            "workspace_kind": {"type": "string", "enum": ["scratch", "dir", "worktree"]},
            "workspace_path": {"type": "string"},
            "branch_name": {"type": "string"},
            "project": {"type": "string"},
            "priority": {"type": "integer"},
            "skills": {"type": "array", "items": {"type": "string"}},
            "model": {"type": "string"},
            "provider": {"type": "string"},
            "completion_contract": {"type": "string"},
            "board": {"type": "string"},
        },
    },
}

_CONTINUE_SCHEMA = {
    "name": "work_continue",
    "description": (
        "Continue an existing Kanban card from this chat by its tasks.id. Use when a card was promoted "
        "from another chat (Bot Chat or normal chat) and the person continues that work here. Returns the "
        "same tasks.id; never creates a card or a new run. No automatic continuation after Stop."
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "required": ["task_id"],
        "properties": {
            "task_id": {"type": "string", "description": "Card tasks.id on the pilot Board."},
            "note": {"type": "string", "description": "What the person asked to continue or change."},
            "trigger": {"type": "string"},
            "operation_key": {"type": "string", "description": "Optional key making this continuation idempotent."},
            "board": {"type": "string"},
        },
    },
}

_PROMOTE_KEYS = frozenset(_PROMOTE_SCHEMA["parameters"]["properties"])
_CONTINUE_KEYS = frozenset(_CONTINUE_SCHEMA["parameters"]["properties"])


def _error(code: str, message: str) -> str:
    return json.dumps({"ok": False, "code": code, "error": message}, ensure_ascii=False)


def make_handlers(router: WorkRouter):
    """Build the two tool handlers bound to one router (profile + policy snapshot)."""

    def work_promote(args: dict, **kwargs: Any) -> str:
        if not isinstance(args, dict):
            return _error("invalid", "args must be an object")
        unknown = sorted(set(args) - _PROMOTE_KEYS)
        if unknown:
            return _error("invalid", "unknown argument(s): " + ", ".join(unknown))
        caller = caller_from_context(router.policy.profile, str(kwargs.get("session_id") or ""))
        try:
            result = router.promote(
                caller,
                operation_key=args.get("operation_key"),
                title=args.get("title"),
                body=args.get("body"),
                acceptance_criteria=args.get("acceptance_criteria"),
                assignee=args.get("assignee"),
                trigger=args.get("trigger"),
                parents=args.get("parents"),
                goal_mode=args.get("goal_mode", False),
                goal_max_turns=args.get("goal_max_turns"),
                tenant=args.get("tenant"),
                workspace_kind=args.get("workspace_kind"),
                workspace_path=args.get("workspace_path"),
                branch_name=args.get("branch_name"),
                project=args.get("project"),
                priority=args.get("priority"),
                skills=args.get("skills"),
                model=args.get("model"),
                provider=args.get("provider"),
                completion_contract=args.get("completion_contract"),
                board=args.get("board"),
            )
        except Refused as exc:
            return _error(exc.code, exc.message)
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("work_promote failed: %s", type(exc).__name__)
            return _error("error", "promotion failed: " + type(exc).__name__)
        return json.dumps(result, ensure_ascii=False)

    def work_continue(args: dict, **kwargs: Any) -> str:
        if not isinstance(args, dict):
            return _error("invalid", "args must be an object")
        unknown = sorted(set(args) - _CONTINUE_KEYS)
        if unknown:
            return _error("invalid", "unknown argument(s): " + ", ".join(unknown))
        caller = caller_from_context(router.policy.profile, str(kwargs.get("session_id") or ""))
        try:
            result = router.continue_card(
                caller,
                task_id=args.get("task_id"),
                note=args.get("note"),
                trigger=args.get("trigger"),
                operation_key=args.get("operation_key"),
                board=args.get("board"),
            )
        except Refused as exc:
            return _error(exc.code, exc.message)
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("work_continue failed: %s", type(exc).__name__)
            return _error("error", "continuation failed: " + type(exc).__name__)
        return json.dumps(result, ensure_ascii=False)

    return work_promote, work_continue
