"""Pure parts of hermes-bot-push: event building, ledger reading, outcome words, the loopback post.

Nothing here imports Hermes. Both the current approvals ledger and the legacy state database are read-only.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import urllib.request
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Optional

# The BFF listens on 8791. The process that runs the turn (`hermes serve`) does NOT load the profile .env, so this default is
# what it really uses: with the old 8790 every running summary and request event was silently dropped.
DEFAULT_URL = "http://127.0.0.1:8791/bff/internal/push-event"
SECRET_HEADER = "x-hermes-push-secret"
# Prompts already delivered inside that very chat: do not push for them (same set as human-input-notify).
MESSAGING = {"telegram", "discord", "photon", "slack", "whatsapp", "signal", "matrix", "sms", "email", "imessage"}
HIDDEN_KINDS = {"sudo", "secret", "other"}
KNOWN_KINDS = {"approval", "clarify", "sudo", "secret"}
MAX_CHOICES = 6


def hermes_root(home: Path) -> Path:
    """The shared Hermes root: a profile home is `<root>/profiles/<name>`, the default home is the root."""
    home = Path(home)
    return home.parent.parent if home.parent.name == "profiles" else home


def secret_file(home: Path, env: Optional[dict] = None) -> Path:
    env = os.environ if env is None else env
    explicit = (env.get("HERMES_BOT_PUSH_SECRET_FILE") or "").strip()
    if explicit:
        return Path(explicit)
    # The BFF writes the secret under the profile it serves; a process that never loaded that profile's .env looks in
    # the profile home first and then in the shared root, so it finds the same file either way.
    root = hermes_root(home)
    candidates = [Path(home) / "runtime" / "bff" / "push-intake-secret", root / "runtime" / "bff" / "push-intake-secret"]
    # `hermes serve` runs the turns under the launch profile (the shared root), while the BFF serves ONE bot profile and
    # keeps the secret there: take the profile that has it.
    candidates += sorted((root / "profiles").glob("*/runtime/bff/push-intake-secret"))
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return root / "runtime" / "bff" / "push-intake-secret"


def bot_profile(home: Path, env: Optional[dict] = None) -> str:
    """The bot profile an event is about. A profile home names itself; the launch profile (the shared root) runs turns for
    the bot whose profile keeps the BFF secret, and `.hermes` would be a meaningless bot name in the bubble."""
    home = Path(home)
    if home.parent.name == "profiles":
        return home.name
    owner = secret_file(home, env).parent.parent.parent
    return owner.name if owner.parent.name == "profiles" else home.name


def intake_url(env: Optional[dict] = None) -> str:
    env = os.environ if env is None else env
    return (env.get("HERMES_BOT_PUSH_URL") or "").strip() or DEFAULT_URL


def read_secret(path: Path) -> str:
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return value if len(value) >= 32 else ""


def is_loopback_url(url: str) -> bool:
    return bool(re.match(r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)", url))


# --------------------------------------------------------------------------- the ledger (read only)

def open_ledger(home: Path) -> sqlite3.Connection:
    """`state.db` read-only. A missing file raises sqlite3.OperationalError (the caller treats it as 'no ledger')."""
    path = Path(home) / "state.db"
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1.0)
    conn.row_factory = sqlite3.Row
    return conn


def session_prompt_row(home: Path, payload: dict, received_at: float) -> Optional[sqlite3.Row]:
    path = (home / "approvals-ledger.sqlite3").absolute()
    generation = payload.get("execution_generation")
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1.0)) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute(
                "SELECT created_at, metadata FROM prompts"
                " WHERE request_id = ? AND session_id = ? AND kind = ? AND generation = ?"
                " AND epoch LIKE ? AND created_at >= ?"
                " ORDER BY created_at DESC LIMIT 1",
                (payload["prompt_id"], payload["session_id"], payload["kind"],
                 -1 if generation is None else generation, f"{os.getpid()}:%", received_at - 5),
            ).fetchone()
    except sqlite3.Error:
        return None


def build_session_opened(payload: dict, row: Optional[sqlite3.Row], profile: str, received_at: float) -> dict:
    kind = payload["kind"]
    params = payload["params"]
    metadata = {}
    if row is not None:
        try:
            decoded = json.loads(row["metadata"])
            if isinstance(decoded, dict):
                metadata = decoded
        except ValueError:
            pass
    prompt = params.get("command" if kind == "approval" else "question") or metadata.get("prompt")
    created_at = float(row["created_at"]) if row is not None else received_at
    event = {
        "type": "request.opened", "requestId": payload["prompt_id"], "kind": kind,
        "profile": profile, "createdAt": created_at,
    }
    if kind in {"approval", "clarify"}:
        session_id, generation = payload.get("session_id"), payload.get("execution_generation")
        if isinstance(session_id, str) and 0 < len(session_id) <= 256:
            event["sessionId"] = session_id
        if type(generation) is int and 0 <= generation < 2**53:
            event["executionGeneration"] = generation
    if kind == "approval":
        # Official main's redacted projection has no authoritative command kind or completeness marker.
        event["approvalKind"] = "restricted"
        command = params.get("command")
        if isinstance(command, str) and command.strip() and len(json.dumps(command)) <= 4096:
            event["command"] = command
    timeout = params.get("timeout_s")
    if type(timeout) in (float, int) and 0 < timeout <= 86400:
        event["expiresAt"] = created_at + timeout
    if kind == "clarify":
        questions = params.get("questions") or metadata.get("choices")
        event.update(choices=[], questionId=None, needsApp=True)
        if isinstance(questions, list) and len(questions) == 1 and isinstance(questions[0], dict):
            question = questions[0]
            prompt = question.get("question") or prompt
            qid, choices = question.get("qid"), question.get("choices")
            if (isinstance(qid, str) and qid and not question.get("multi_select")
                    and isinstance(choices, list) and choices and all(isinstance(c, str) and c for c in choices)):
                event.update(choices=choices[:MAX_CHOICES], questionId=qid, needsApp=len(choices) > MAX_CHOICES)
        elif isinstance(questions, list) and len(questions) > 1 and all(isinstance(q, dict) for q in questions):
            prompt = prompt or str(questions[0].get("question") or "")
        elif not params.get("multi_select"):
            choices = params.get("choices") or metadata.get("choices")
            if isinstance(choices, list) and all(isinstance(c, str) and c for c in choices):
                event["choices"] = choices[:MAX_CHOICES]
    event["prompt"] = str(prompt or "")[:2000]
    return event


def build_session_resolved(payload: dict) -> dict:
    reason = payload.get("reason")
    outcome = {"timeout": "expired", "resolved": "answered"}.get(reason, "noLongerWaiting")
    return {"type": "request.resolved", "requestId": payload["prompt_id"], "outcome": outcome}


def find_open_row(conn: sqlite3.Connection, kind: str, session_id: str, since: float) -> Optional[sqlite3.Row]:
    """The newest open ledger row of this kind (and session when known) created at or after `since`."""
    sql = "SELECT * FROM human_requests WHERE state = 'open' AND kind = ? AND created_at >= ?"
    args: list[Any] = [kind, since]
    if session_id:
        sql += " AND session_id = ?"
        args.append(session_id)
    sql += " ORDER BY created_at DESC LIMIT 1"
    return conn.execute(sql, args).fetchone()


def get_row(conn: sqlite3.Connection, request_id: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM human_requests WHERE request_id = ?", (request_id,)).fetchone()


def parse_question(choices_json: Optional[str]) -> dict:
    """`{choices, questionId, needsApp}` from a clarify row's `choices_json` (a list of questions).

    Exactly one single-select question with string options becomes buttons; anything else (several
    questions, multi-select, free text) is `needsApp`: the phone opens the app to answer.
    """
    try:
        questions = json.loads(choices_json) if choices_json else []
    except (TypeError, ValueError):
        return {"choices": [], "questionId": None, "needsApp": True}
    if not isinstance(questions, list) or len(questions) != 1 or not isinstance(questions[0], dict):
        return {"choices": [], "questionId": None, "needsApp": bool(questions)}
    q = questions[0]
    raw = q.get("choices") if isinstance(q.get("choices"), list) else q.get("options")
    options = []
    for item in raw if isinstance(raw, list) else []:
        label = item if isinstance(item, str) else (item.get("label") or item.get("value")) if isinstance(item, dict) else None
        if isinstance(label, str) and label.strip():
            options.append(label.strip())
    multi = bool(q.get("multi") or q.get("multiple") or q.get("multi_select"))
    qid = q.get("id")
    return {
        "choices": options[:MAX_CHOICES] if not multi else [],
        "questionId": str(qid) if qid not in (None, "") and not multi else None,
        "needsApp": multi or len(options) > MAX_CHOICES or (not options),
    }


# --------------------------------------------------------------------------- events

def build_opened(payload: dict, row: Optional[sqlite3.Row], profile: str) -> Optional[dict]:
    """The `request.opened` event, or None when this prompt must not be pushed."""
    if str(payload.get("platform") or "").lower() in MESSAGING:
        return None
    kind = str(payload.get("kind") or "")
    kind = kind if kind in KNOWN_KINDS else "other"
    event: dict[str, Any] = {
        "type": "request.opened",
        "requestId": (row["request_id"] if row is not None else str(payload.get("request_id") or "")),
        "kind": kind,
        "profile": profile,
    }
    if row is not None and row["bot_key"] and "::" in str(row["bot_key"]):
        event["botKey"] = str(row["bot_key"])
    if row is not None and row["created_at"]:
        event["createdAt"] = float(row["created_at"])
    if row is not None and row["expires_at"]:
        event["expiresAt"] = float(row["expires_at"])
    if kind not in HIDDEN_KINDS:
        prompt = (row["prompt"] if row is not None and row["prompt"] else payload.get("prompt")) or ""
        event["prompt"] = str(prompt)[:2000]
        if kind == "clarify":
            event.update(parse_question(row["choices_json"] if row is not None else None))
    return event


# Hook words that say the wait ended without a person answering (`_hook_choice` gives "cancelled", a failed
# transport gives "transport_<why>", an escaped exception gives "error").
_WITHDRAWN_WORDS = ("fail", "error", "withdraw", "cancel", "transport", "interrupt")

_OUTCOME_ORDER = (
    ("always", "allowedAlways"),
    ("permanent", "allowedAlways"),
    ("session", "allowedForSession"),
    ("once", "allowedOnce"),
    ("deny", "denied"),
    ("denied", "denied"),
    ("reject", "denied"),
)


def map_outcome(kind: str, hook_outcome: str, row: Optional[sqlite3.Row]) -> tuple[str, Optional[str]]:
    """`(outcome, answeredBy)` in the BFF's vocabulary, from the ledger row when it has settled, else the hook word."""
    state = (row["state"] if row is not None else "") or ""
    word = ((row["outcome"] if row is not None else "") or hook_outcome or "").lower()
    label = None
    if row is not None and row["answered_by_label"] and (row["answered_by_kind"] or "") != "ios":
        label = str(row["answered_by_label"])
    if state in ("expired",) or "time" in word:
        return "expired", None
    if state in ("withdrawn", "cancelled", "lost_on_restart") or any(n in word for n in _WITHDRAWN_WORDS):
        return "noLongerWaiting", None
    if label:
        return "answeredElsewhere", label
    if kind == "approval":
        for needle, outcome in _OUTCOME_ORDER:
            if needle in word:
                return outcome, None
        return "answered", None
    return "answered", None


def build_resolved(request_id: str, kind: str, hook_outcome: str, row: Optional[sqlite3.Row]) -> dict:
    outcome, by = map_outcome(kind, hook_outcome, row)
    event: dict[str, Any] = {"type": "request.resolved", "requestId": request_id, "outcome": outcome}
    if by:
        event["answeredBy"] = by
    return event


# --------------------------------------------------------------------------- what runs right now (S25)

TOOL_NAME = re.compile(r"^[A-Za-z0-9_.:-]{1,60}$")
RUNNING_MAX_AGE_S = 8 * 3600  # a row whose end was never seen is dropped after this (the Live Activity limit)
# A turn whose end was never seen (the session closed or the run failed before `on_session_end`) must not sit on the Live
# Activity for hours: a turn that reports nothing for this long is gone. A running tool gets longer, a command can take minutes.
TURN_IDLE_S = 10 * 60
TOOL_IDLE_S = 30 * 60
# Speaking = assistant text deltas arriving. A stream that goes this long without one reads as thinking, so a lost
# on_stream_end can never pin a bot on speaking.
SPEAK_STALE_S = 5.0
# While the model stream is OPEN, a silence means the model is still generating (a slow model, a long sentence): the
# phase must hold, so only this cap applies. A stream that never closes still cannot hold speaking forever.
SPEAK_STALL_S = 60.0  # a paragraph pause up to 4 s must not drop speaking (owner acceptance); a stalled stream still steps down
GOAL_LIMIT = 300


class RunningBoard:
    """What the agents of THIS process are doing right now, from the observer hooks only.

    - a bot's own turn: `pre_llm_call` starts it, `pre_tool_call` / `post_tool_call` name the current tool,
      `on_session_end` ends it (the fork fires it at the end of every turn, `agent/turn_finalizer.py`);
    - delegated children: `subagent_start` / `subagent_stop`, grouped per delegating turn
      (`parent_session_id` + `parent_turn_id`: the hooks carry no `delegation_id`). A child's own turn and tools are
      never a row of their own: the children are known from `subagent_start` before they run.

    Not thread safe by itself; the plugin holds one lock around every call. Times are epoch seconds.
    """

    def __init__(self) -> None:
        self.turns: dict[str, dict] = {}  # session_id -> {"started_at", "tool", "seen_at"}
        self.groups: dict[str, dict] = {}  # group key -> {"started_at", "children": {child_id: state}, "goal"}
        self.child_group: dict[str, str] = {}  # child session id -> group key

    def _silent_for(self, turn: dict, now: float) -> bool:
        return now - turn["seen_at"] > (TOOL_IDLE_S if turn["tool"] else TURN_IDLE_S)

    def turn_started(self, session_id: str, at: float, home: str = "") -> None:
        if not session_id or session_id in self.child_group:
            return  # a child
        turn = self.turns.get(session_id)
        if turn is not None and not self._silent_for(turn, at):
            turn["seen_at"] = at  # the same turn seen again (the hook may fire per model call): the start does not move
            return
        # a new turn; a previous one that went silent without an end is replaced, not inherited (its clock would show hours)
        self.turns[session_id] = {"started_at": at, "tool": None, "seen_at": at, "home": home,
                                  "speaking_since": None, "last_delta": None, "phase_since": at,
                                  "stream_open": False}

    def text_delta(self, session_id: str, at: float) -> bool:
        """An assistant text delta of this turn. True when the phase changed (thinking -> speaking): the caller
        wakes the sender only then, never per token."""
        turn = self.turns.get(session_id) or self._only_turn(at)
        if turn is None:
            return False
        turn["seen_at"] = at
        stale = turn.get("last_delta") is None or self._gap_closes_speech(turn, at)
        turn["last_delta"] = at
        if turn.get("speaking_since") is None or stale:
            turn["speaking_since"] = at
            turn["phase_since"] = at
            return True
        return False

    def stream_started(self, session_id: str, at: float) -> bool:
        """The model stream opened (a new model call, or the reply after a tool): from here a silence is generation,
        not an end, so the stale window must not drop speaking."""
        turn = self.turns.get(session_id) or self._only_turn(at)
        if turn is None:
            return False
        turn["stream_open"] = True
        turn["seen_at"] = at
        return False

    def _gap_closes_speech(self, turn: dict, at: float) -> bool:
        """True when the silence since the last text delta is long enough to end speaking: a wide cap while the
        stream is still open (the model is writing), the short window once it closed."""
        last = turn.get("last_delta")
        if last is None:
            return True
        return at - last > (SPEAK_STALL_S if turn.get("stream_open") else SPEAK_STALE_S)

    def _only_turn(self, at: float) -> Optional[dict]:
        """The one live turn, when a stream hook names a session the start hook never named (serve can run the model
        call under a different id). With two turns live, guessing would be worse than staying silent."""
        live = [t for t in self.turns.values() if not self._silent_for(t, at)]
        return live[0] if len(live) == 1 else None

    def stream_ended(self, session_id: str, at: float) -> bool:
        """The model stream closed: back to thinking (tools or the next call) until the turn ends."""
        turn = self.turns.get(session_id)
        if turn is None or turn.get("speaking_since") is None:
            return False
        turn["stream_open"] = False
        turn["speaking_since"] = None
        turn["last_delta"] = None
        turn["phase_since"] = at
        return True

    def tool_started(self, session_id: str, tool: str, at: Optional[float] = None) -> None:
        turn = self.turns.get(session_id)
        if turn is not None:
            if turn.get("speaking_since") is not None:
                turn["phase_since"] = time.time() if at is None else at
            turn["speaking_since"] = None
            turn["last_delta"] = None
            turn["stream_open"] = False
            turn["tool"] = tool if isinstance(tool, str) and TOOL_NAME.match(tool) else None
            turn["seen_at"] = time.time() if at is None else at

    def tool_finished(self, session_id: str, at: Optional[float] = None) -> None:
        turn = self.turns.get(session_id)
        if turn is not None:
            turn["tool"] = None
            turn["seen_at"] = time.time() if at is None else at

    def turn_ended(self, session_id: str) -> None:
        self.turns.pop(session_id, None)

    def child_started(self, parent_session_id: str, parent_turn_id: str, child_session_id: str, goal: str, at: float,
                      home: str = "") -> None:
        if not child_session_id:
            return
        key = f"{parent_session_id}|{parent_turn_id}"
        group = self.groups.setdefault(key, {"started_at": at, "children": {}, "goal": "", "home": home})
        group["children"][child_session_id] = "working"
        if len(group["children"]) == 1:
            group["goal"] = " ".join(str(goal or "").split())[:GOAL_LIMIT]
        self.child_group[child_session_id] = key
        self.turns.pop(child_session_id, None)

    def child_stopped(self, child_session_id: str, status: str) -> None:
        key = self.child_group.get(child_session_id or "")
        group = self.groups.get(key or "")
        if group is None:
            return
        group["children"][child_session_id] = "done" if str(status or "") == "completed" else "failed"
        if all(state != "working" for state in group["children"].values()):
            for child in group["children"]:
                self.child_group.pop(child, None)
            self.groups.pop(key, None)

    def homes(self) -> set[str]:
        """The profile homes with something on the board. One process (a multi-profile gateway) runs several bots."""
        return {t.get("home", "") for t in self.turns.values()} | {g.get("home", "") for g in self.groups.values()}

    def rows(self, now: float, home: Optional[str] = None) -> list[dict]:
        """The `running.state` rows, oldest first; only `home`'s when given. Rows older than RUNNING_MAX_AGE_S are
        forgotten here."""
        for session_id in [s for s, t in self.turns.items() if now - t["started_at"] > RUNNING_MAX_AGE_S or self._silent_for(t, now)]:
            self.turns.pop(session_id)
        for key in [k for k, g in self.groups.items() if now - g["started_at"] > RUNNING_MAX_AGE_S]:
            for child in self.groups.pop(key)["children"]:
                self.child_group.pop(child, None)
        out: list[dict] = []
        for turn in self.turns.values():
            if home is not None and turn.get("home", "") != home:
                continue
            row: dict[str, Any] = {"kind": "turn", "startedAt": int(turn["started_at"])}
            if turn["tool"]:
                row["tool"] = turn["tool"]
            last = turn.get("last_delta")
            speaking = (turn.get("speaking_since") is not None and last is not None
                        and not self._gap_closes_speech(turn, now))
            # THE phase every client draws: speaking while assistant text streams, else thinking. `since` is when
            # this phase began (epoch seconds), so every surface agrees on the same edge.
            row["phase"] = "speaking" if speaking else "thinking"
            row["since"] = int(turn.get("speaking_since") if speaking else (turn.get("phase_since") or turn["started_at"]))
            out.append(row)
        for group in self.groups.values():
            if home is not None and group.get("home", "") != home:
                continue
            states = list(group["children"].values())
            row = {
                "kind": "tasks",
                "startedAt": int(group["started_at"]),
                "working": states.count("working"),
                "done": states.count("done"),
                "failed": states.count("failed"),
            }
            if len(states) == 1 and group["goal"]:
                row["goal"] = group["goal"]
            out.append(row)
        return sorted(out, key=lambda r: r["startedAt"])


def build_running(rows: list[dict], profile: str, source: str) -> dict:
    """The `running.state` event: this process's full snapshot (an empty `rows` clears it on the BFF)."""
    return {"type": "running.state", "source": source, "profile": profile, "rows": rows}


# --------------------------------------------------------------------------- the post

REPLY_TEXT_MAX = 600
REPLY_SKIP_PLATFORMS = MESSAGING | {"cron"}


def build_reply(payload: dict, profile: str) -> Optional[dict]:
    """A finished chat turn as `message.proactive`, so a phone nobody looks at gets the answer as an alert.

    None for messaging platforms (that chat already notifies), cron (its own delivery lane), an empty answer
    or a turn without an id. The BFF decides whether to alert (notifications on, no surface in front)."""
    if str(payload.get("platform") or "").lower() in REPLY_SKIP_PLATFORMS:
        return None
    text = " ".join(str(payload.get("assistant_response") or "").split())[:REPLY_TEXT_MAX]
    raw_id = str(payload.get("turn_id") or "")
    message_id = re.sub(r"[^A-Za-z0-9_.:-]", "", f"turn-{raw_id}")[:80] if raw_id else ""
    if not text or not message_id:
        return None
    return {"type": "message.proactive", "profile": profile, "messageId": message_id, "text": text}


def post_event(event: dict, *, url: str, secret: str, opener: Optional[Callable] = None, timeout: float = 3.0) -> bool:
    """POST one event to the BFF intake. True on 2xx. Refuses a non-loopback URL; never logs the secret."""
    if not secret or not is_loopback_url(url):
        return False
    req = urllib.request.Request(
        url,
        data=json.dumps(event).encode("utf-8"),
        headers={"content-type": "application/json", SECRET_HEADER: secret},
        method="POST",
    )
    with (opener or urllib.request.urlopen)(req, timeout=timeout) as res:
        return 200 <= int(getattr(res, "status", 200)) < 300
