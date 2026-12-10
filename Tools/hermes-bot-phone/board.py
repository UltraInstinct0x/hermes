"""Tells the chat that raised a Board card when the person answers it in Needs You (decision (a) for cards).

Neo answers a card that waits on the person with a comment (``POST /tasks/{id}/comments``, author ``dashboard``)
and then moves it to Ready (``PATCH {status: "ready"}`` → ``kanban_db.unblock_task``). The dispatcher then starts a
worker; core's own notifier never wakes the origin chat for ``unblocked`` (Hermes Agent ``eb729a56``,
``gateway/kanban_watchers_notifier.py:47-50``). This module finds those answers and hands ``tell.py`` a note for the
chat that raised the card, which ``tell.py`` starts as a turn there exactly as it does for a phone outcome.

What counts as an answer: an ``unblocked`` event whose cycle (from the latest move into Blocked before it) was a
block waiting on a person (``needs_input``, ``capability``, or untyped, as Neo's Needs You counts them,
``BoardCardAttention.needsYou``) and holds a comment from a person (``dashboard``: Neo and the web Board;
``desktop``: the desktop app). A Bot's comments carry its profile name (``tools/kanban_tools.py``
``_persisted_identity``), so they never count. Each answer is keyed on its ``unblocked``
event, so it is told once however many comments it has, and a card that blocks and is answered again is a new
answer.

The chat that raised the card: as for a phone change, the gateway route key bound for the turn that called
``kanban_create`` (``gateway.session_context.bound_session_key()``), recorded by this plugin's ``post_tool_call``
hook with the card's id and the profile. Core emits that hook from the agent's tool executor on the turn's own
thread (``agent/tool_executor.py`` ``emit_post``) and runs the callback in a copy of that context, through the
plugin manager of the turn's profile, so it sees the turn's key; a dispatcher worker (``HERMES_KANBAN_TASK``)
records nothing. A card a worker made under the chat's card is traced back through its ``created`` event's
``creator_task_id`` while the session stays the same, as Neo finds a card's chat (``BoardCardChatOwner``). The key is
never rebuilt from the card's ``session_id``: that is the chat's id at the time (it changes at compaction), and the
key's namespace depends on how the gateway serves profiles. Each profile's copy of the plugin tells only its own
chats, as core lets a plugin start turns only in its own profile. A card made from the CLI, the dashboard, cron or
before this plugin recorded its origin is not told (core's notifier still reports its completion).

Every board's ``kanban.db`` is opened read-only. What was told lives in this plugin's own file
(``<root>/hermes-bot-phone/board.sqlite3``), never in the board. It keeps no answer text: the note is read from the
card when it is told.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from .store import DIR_NAME, TELL_RETRY_S, hermes_root

logger = logging.getLogger("hermes.plugins.hermes_bot_phone")

FILE_NAME = "board.sqlite3"
SCHEMA_VERSION = 1
# Comment authors that are the person: the dashboard route's default (Neo, the web Board) and the desktop app. A
# Bot's comment carries its profile name, a dispatcher worker's "worker"; the CLI's "user" fallback can be a script.
PERSON_AUTHORS = frozenset({"dashboard", "desktop"})
# A block waits on the person for these kinds; None is an untyped block (moved to Blocked on the Board, or parked
# for a human), which Neo's Needs You lists too. ``transient`` and the rest are stopped, not waiting on anyone.
WAITING_KINDS = frozenset({"needs_input", "capability", None})
FINISHED = frozenset({"done", "archived"})
MAX_ANSWER_CHARS = 200
SCAN_LIMIT = 500
KEEP_S = 30 * 86400

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS cursors (profile TEXT NOT NULL, board TEXT NOT NULL, last_event INTEGER NOT NULL, "
    "PRIMARY KEY (profile, board))",
    # One row per answer: the board file and its ``unblocked`` event. state: due → told | skipped | gave_up.
    "CREATE TABLE IF NOT EXISTS answers (board TEXT NOT NULL, event_id INTEGER NOT NULL, task_id TEXT NOT NULL, "
    "profile TEXT NOT NULL, session_key TEXT NOT NULL, comment_id INTEGER NOT NULL, state TEXT NOT NULL, "
    "tries INTEGER NOT NULL DEFAULT 0, after REAL NOT NULL, found_at REAL NOT NULL, PRIMARY KEY (board, event_id))",
    "CREATE INDEX IF NOT EXISTS answers_due ON answers (state, profile, after)",
    # The chat each card came from: the route key bound for the kanban_create call that made it.
    "CREATE TABLE IF NOT EXISTS origins (task_id TEXT PRIMARY KEY, session_key TEXT NOT NULL, session_id TEXT, "
    "profile TEXT NOT NULL, made_at REAL NOT NULL)",
)
MAX_HOPS = 6


@dataclass(frozen=True)
class Answer:
    task_id: str
    comment_id: int
    session_key: str


def note(task_id: str, answer: str, assignee: str | None) -> str:
    """The turn's text: the card, the first 200 characters of the answer, and that a worker is on it."""
    text = " ".join(str(answer or "").split())
    if len(text) > MAX_ANSWER_CHARS:
        text = text[:MAX_ANSWER_CHARS - 1].rstrip() + "…"
    worker = f"{assignee}'s worker" if assignee else "its worker"
    return (f'[Board card {task_id} answered: "{text}"] The person answered this card in Needs You; this note is '
            f"automatic, not from them. The card is back on the Board and {worker} carries on with the answer, so "
            f"don't redo that work and don't comment on, unblock or complete the card for it. kanban_show {task_id} "
            f"has the card. Tell them only what's new for them, or reply with exactly [SILENT] if nothing needs "
            f"saying.")


def board_paths(root: Path) -> list[Path]:
    """Every board's ``kanban.db`` that exists, as core resolves them for its own machine flows (the notifier)."""
    paths: list[Path] = []
    try:
        from hermes_cli import kanban_db

        with kanban_db.pin_first_board_resolution():
            paths = [Path(kanban_db.kanban_db_path(board=meta["slug"])) for meta in kanban_db.list_boards()
                     if isinstance(meta, dict) and meta.get("slug")]
    except Exception:  # noqa: BLE001 — outside Hermes: the default layout
        boards = root / "kanban" / "boards"
        paths = [root / "kanban.db", *sorted(boards.glob("*/kanban.db"))] if boards.is_dir() else [root / "kanban.db"]
    seen: dict[str, Path] = {}
    for path in paths:
        if path.is_file():
            seen.setdefault(str(path.resolve()), path.resolve())
    return list(seen.values())


@contextmanager
def _board(path: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2.0)) as db:
        db.row_factory = sqlite3.Row
        yield db


def _payload(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _person(author: Any) -> bool:
    return isinstance(author, str) and author.strip().lower() in PERSON_AUTHORS


def find_answer(kb: sqlite3.Connection, event: sqlite3.Row, profile: str,
                origins: Callable[[str], dict[str, Any] | None]) -> Answer | None:
    """The answer an ``unblocked`` event closes, if it was the person's answer to a block waiting on them in a
    card this profile's chat raised."""
    task_id, event_id = event["task_id"], event["id"]
    start = None
    for row in kb.execute("SELECT id, kind, payload, created_at FROM task_events WHERE task_id = ? AND id < ? AND "
                          "kind IN ('blocked', 'status', 'unblocked') ORDER BY id DESC LIMIT 50", (task_id, event_id)):
        if row["kind"] == "unblocked":
            return None  # no block in this cycle
        payload = _payload(row["payload"])
        if row["kind"] == "blocked" or payload.get("status") == "blocked":
            start = (row, payload.get("kind") if row["kind"] == "blocked" else None)
            break
    if start is None or start[1] not in WAITING_KINDS:
        return None
    block = start[0]
    said = [row for row in kb.execute("SELECT payload FROM task_events WHERE task_id = ? AND id > ? AND id < ? AND "
                                      "kind = 'commented'", (task_id, block["id"], event_id))
            if _person(_payload(row["payload"]).get("author"))]
    if not said:
        return None
    marks = ",".join("?" * len(PERSON_AUTHORS))
    comment = kb.execute(f"SELECT id FROM task_comments WHERE task_id = ? AND lower(author) IN ({marks}) AND "
                         f"created_at >= ? AND created_at <= ? ORDER BY id DESC LIMIT 1",
                         (task_id, *sorted(PERSON_AUTHORS), block["created_at"], event["created_at"])).fetchone()
    if comment is None:
        return None
    origin = chat_of(kb, task_id, origins)
    if origin is None or origin["profile"] != profile:
        return None
    return Answer(task_id, int(comment["id"]), origin["session_key"])


def chat_of(kb: sqlite3.Connection, task_id: str, origins: Callable[[str], dict[str, Any] | None]
            ) -> dict[str, Any] | None:
    """The recorded chat of a card, or of the card whose worker made it while the session stays the same."""
    current, seen = task_id, set()
    card = kb.execute("SELECT session_id FROM tasks WHERE id = ?", (task_id,)).fetchone()
    session = card["session_id"] if card else None
    for _ in range(MAX_HOPS):
        origin = origins(current)
        if origin is not None:
            return origin
        seen.add(current)
        created = kb.execute("SELECT payload FROM task_events WHERE task_id = ? AND kind = 'created' ORDER BY id "
                             "LIMIT 1", (current,)).fetchone()
        parent = _payload(created["payload"] if created else None).get("creator_task_id")
        if not isinstance(parent, str) or not parent or parent in seen or not session:
            return None
        above = kb.execute("SELECT session_id FROM tasks WHERE id = ?", (parent,)).fetchone()
        if above is None or above["session_id"] != session:
            return None
        current = parent
    return None


class BoardAnswers:
    """The answers found on every board and where telling each stands, for ``tell.Teller``."""

    def __init__(self, root: Path | None = None, clock: Callable[[], float] = time.time,
                 boards: Callable[[Path], list[Path]] = board_paths) -> None:
        self.root = root or hermes_root()
        self.path = self.root / DIR_NAME / FILE_NAME
        self.clock = clock
        self.boards = boards

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        db = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout = 5000")
            db.execute("PRAGMA journal_mode = WAL")
            if db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
                for statement in _SCHEMA:
                    db.execute(statement)
                db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        finally:
            db.close()
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def record_origin(self, task_id: str, session_key: str, session_id: str | None, profile: str) -> None:
        """The chat a card was made in (``kanban_create``'s ``post_tool_call``)."""
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO origins (task_id, session_key, session_id, profile, made_at) "
                       "VALUES (?, ?, ?, ?, ?)", (task_id, session_key, session_id or None, profile, self.clock()))

    @staticmethod
    def _origin(db: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
        row = db.execute("SELECT session_key, profile FROM origins WHERE task_id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    def scan(self, profile: str) -> int:
        """Reads each board's events since this profile last looked and records the answers for its chats. A
        board seen for the first time is only marked: answers given before the plugin looked are never told."""
        found = 0
        for path in self.boards(self.root):
            board = str(path)
            try:
                with _board(path) as kb:
                    top = int(kb.execute("SELECT COALESCE(MAX(id), 0) FROM task_events").fetchone()[0])
                    with self._db() as db:
                        row = db.execute("SELECT last_event FROM cursors WHERE profile = ? AND board = ?",
                                         (profile, board)).fetchone()
                        if row is None or top < row["last_event"]:  # first look, or the board was recreated
                            db.execute("INSERT OR REPLACE INTO cursors (profile, board, last_event) VALUES (?, ?, ?)",
                                       (profile, board, top))
                            continue
                        last = int(row["last_event"])
                        if top == last:
                            continue
                        top = min(top, last + SCAN_LIMIT)
                        now = self.clock()
                        for event in kb.execute("SELECT id, task_id, created_at FROM task_events WHERE kind = "
                                                "'unblocked' AND id > ? AND id <= ? ORDER BY id", (last, top)).fetchall():
                            answer = find_answer(kb, event, profile, lambda tid: self._origin(db, tid))
                            if answer is None:
                                continue
                            found += db.execute(
                                "INSERT OR IGNORE INTO answers (board, event_id, task_id, profile, session_key, "
                                "comment_id, state, after, found_at) VALUES (?, ?, ?, ?, ?, ?, 'due', ?, ?)",
                                (board, int(event["id"]), answer.task_id, profile, answer.session_key,
                                 answer.comment_id, now, now)).rowcount
                        db.execute("UPDATE cursors SET last_event = ? WHERE profile = ? AND board = ?",
                                   (top, profile, board))
                        db.execute("DELETE FROM answers WHERE state != 'due' AND found_at < ?", (now - KEEP_S,))
            except sqlite3.Error as error:
                logger.debug("hermes-bot-phone: reading a board failed (%s)", type(error).__name__)
        return found

    def tells_due(self, profile: str) -> bool:
        self.scan(profile)
        with self._db() as db:
            return db.execute("SELECT 1 FROM answers WHERE state = 'due' AND profile = ? AND after <= ? LIMIT 1",
                              (profile, self.clock())).fetchone() is not None

    def claim_tells(self, profile: str, limit: int = 5) -> list[dict[str, Any]]:
        """Marks due answers told before anyone tells them, so two processes or a crash never tell one twice. A
        card that is done or archived by now, or gone, is skipped: its worker already finished, and core's
        notifier tells the chat that."""
        claimed: list[dict[str, Any]] = []
        with self._db() as db:
            rows = db.execute("SELECT * FROM answers WHERE state = 'due' AND profile = ? AND after <= ? "
                              "ORDER BY found_at, event_id LIMIT ?", (profile, self.clock(), limit)).fetchall()
            for row in rows:
                where = (row["board"], row["event_id"])
                if not Path(row["board"]).is_file():  # the board was deleted
                    db.execute("UPDATE answers SET state = 'skipped' WHERE board = ? AND event_id = ?", where)
                    continue
                try:
                    with _board(Path(row["board"])) as kb:
                        card = kb.execute("SELECT status, assignee FROM tasks WHERE id = ?",
                                          (row["task_id"],)).fetchone()
                        comment = kb.execute("SELECT body FROM task_comments WHERE id = ? AND task_id = ?",
                                             (row["comment_id"], row["task_id"])).fetchone()
                except sqlite3.Error:
                    continue  # the board is busy for now: try on the next pass
                if card is None or comment is None or card["status"] in FINISHED:
                    db.execute("UPDATE answers SET state = 'skipped' WHERE board = ? AND event_id = ?", where)
                    continue
                if db.execute("UPDATE answers SET state = 'told' WHERE board = ? AND event_id = ? AND state = 'due'",
                              where).rowcount:
                    claimed.append({"ref": where, "task_id": row["task_id"], "session_key": row["session_key"],
                                    "note": note(row["task_id"], comment["body"], card["assignee"])})
        return claimed

    def release_tell(self, ref: tuple[str, int]) -> str:
        """No host took it: try again after the same waits as a phone outcome, then give up quietly."""
        now = self.clock()
        with self._db() as db:
            row = db.execute("SELECT state, tries FROM answers WHERE board = ? AND event_id = ?", ref).fetchone()
            if row is None or row["state"] != "told":
                return row["state"] if row else "gone"
            tries = row["tries"] + 1
            if tries > len(TELL_RETRY_S):
                db.execute("UPDATE answers SET state = 'gave_up', tries = ? WHERE board = ? AND event_id = ?",
                           (tries, *ref))
                return "gave_up"
            db.execute("UPDATE answers SET state = 'due', tries = ?, after = ? WHERE board = ? AND event_id = ?",
                       (tries, now + TELL_RETRY_S[tries - 1], *ref))
            return "due"

    def answers(self) -> list[dict[str, Any]]:
        """Every recorded answer (tests and support)."""
        with self._db() as db:
            return [dict(row) for row in db.execute("SELECT * FROM answers ORDER BY found_at, event_id")]
