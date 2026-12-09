"""Wake lanes: how a check-in reaches the profile's canonical Bot Chat.

Two real lanes, the same two the cron `bot-chat` delivery uses (cron/scheduler_delivery.py
`_deliver_to_bot_chat`), in the same order:

1. LiveOwnerLane: the Bot Chat is open in a live session that advertises a mailbox consumer.
   `tools.bot_live_delivery.deliver_to_live_owner` writes a durable, at-most-once envelope; the
   owner runs it as a normal turn. Admission is immediate, the outcome arrives later (poll).
2. CliLane: nobody owns the Bot Chat. Run `hermes chat -c "Bot Chat" -Q` as the profile, once.

If someone owns the Bot Chat but cannot receive mailbox deliveries (an attached CLI, an older
app build), neither lane may write: a second writer is exactly what the cron lane defers
to avoid. The probe says "busy_elsewhere" and the wake is retried on a later tick without
spending any budget.

A future no-turn "notice" lane plugs in through `LaneSet.register(lane, first=True)`: anything
with `name`, `probe(home)`, `deliver(home, message, delivery_id)` and `poll(home, delivery_id)`.
Hermes imports are lazy and injectable so the core tests need no Hermes.
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

READY, BUSY_ELSEWHERE, UNAVAILABLE = "ready", "busy_elsewhere", "unavailable"

_FAILED = {"failed", "cancelled", "ambiguous"}
_BANNER = ("Resumed session", "session_id:")
CLI_TIMEOUT_SECONDS = 600


@dataclass(frozen=True)
class LaneResult:
    status: str            # accepted | settled | failed | uncertain
    delivery_id: str = ""
    reply: str = ""
    detail: str = ""       # short and safe to show; never raw provider text
    never_ran: bool = False  # failed before any agent turn started: safe to try again


# A queued check-in the live owner has not claimed after this long is taken back. Measured on the box
# (2026-10-13 08:01 local): a wake was pinned to a live session whose poller had wedged on its own
# history_lock (fork PR #4); the receipt stayed `queued` for 10+ hours and the wake was silently lost.
STALLED_QUEUE_SECONDS = 15 * 60


def _from_record(record: dict | None, delivery_id: str) -> LaneResult:
    """Map a bot_live_delivery receipt to a LaneResult."""
    if record is None:
        return LaneResult("uncertain", delivery_id, detail="receipt not readable")
    status = record.get("status")
    if status == "settled":
        return LaneResult("settled", delivery_id, reply=str(record.get("reply") or ""))
    if status in ("queued", "claimed"):
        return LaneResult("accepted", delivery_id, detail=status)
    if status in _FAILED:
        never_ran = status == "cancelled" and not record.get("claimed_at")
        return LaneResult("failed", delivery_id, detail=str(record.get("reason") or status), never_ran=never_ran)
    return LaneResult("uncertain", delivery_id, detail=f"unknown receipt status {status!r}")


class LiveOwnerLane:
    name = "live_owner"

    def __init__(self, api=None):
        self._api = api

    @property
    def api(self):
        if self._api is None:
            self._api = importlib.import_module("tools.bot_live_delivery")
        return self._api

    def probe(self, home: Path) -> str:
        try:
            return READY if self.api.find_canonical_live_owner(home) else UNAVAILABLE
        except Exception:
            return UNAVAILABLE

    def deliver(self, home: Path, message: str, delivery_id: str) -> LaneResult:
        try:
            owner = self.api.find_canonical_live_owner(home)
            if owner is None:
                return LaneResult("failed", delivery_id, detail="no live owner")
            record = self.api.deliver_to_live_owner(home, owner, message, delivery_id=delivery_id)
        except Exception as exc:
            return LaneResult("uncertain", delivery_id, detail=type(exc).__name__)
        return _from_record(record, delivery_id)

    def poll(self, home: Path, delivery_id: str) -> LaneResult:
        try:
            return _from_record(self.api.read_delivery_result(home, delivery_id), delivery_id)
        except Exception as exc:
            return LaneResult("uncertain", delivery_id, detail=type(exc).__name__)

    def reclaim(self, home: Path, delivery_id: str, queued_for: float) -> LaneResult | None:
        """Take back a check-in that is still `queued` when its owner is gone or never claims it.

        The same fence the DM lane uses (tools/bot_mode_dm.py `_wait_live_dm`): `cancel_queued_delivery`
        runs under the mailbox lock, so either the cancel wins (the turn never runs, `never_ran`) or the
        owner's claim won and we keep waiting for its outcome. Returns None while there is nothing to do."""
        try:
            record = self.api.read_delivery_result(home, delivery_id)
            if record is None or record.get("status") != "queued":
                return None
            try:
                held = self.api.owner_holds_delivery(home, record)
            except Exception:
                held = None
            if held is not False and queued_for < STALLED_QUEUE_SECONDS:
                return None
            reason = "owner_gone" if held is False else "owner_stalled"
            record = self.api.cancel_queued_delivery(
                home, delivery_id, error="The Bot Chat owner did not take the check-in", reason=reason)
        except Exception as exc:
            return LaneResult("uncertain", delivery_id, detail=type(exc).__name__)
        if record is not None and record.get("status") == "cancelled":
            return LaneResult("failed", delivery_id, detail=reason, never_ran=not record.get("claimed_at"))
        return None


Runner = Callable[[list, dict, float], "tuple[int, str]"]


def _default_env(home: Path) -> dict:
    """The child's environment, built like the cron lane builds it for a target profile."""
    try:
        from agent.delegation_context import delegated_child_subprocess_env
        from tools.environments.local import served_profile_child_env
        return served_profile_child_env(
            delegated_child_subprocess_env(os.environ), target_home=home, inherit_credentials=True)
    except Exception:
        env = dict(os.environ)
        env["HERMES_HOME"] = str(home)
        return env


def _default_argv(home: Path) -> list | None:
    if importlib.util.find_spec("hermes_cli") is not None:
        argv = [sys.executable, "-m", "hermes_cli.main"]
    else:
        binary = shutil.which("hermes")
        if not binary:
            return None
        argv = [binary]
    if Path(home).parent.name != "profiles":
        argv += ["-p", "default"]
    return argv


def _default_runner(argv: list, env: dict, timeout: float) -> "tuple[int, str]":
    done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=timeout,
                          cwd=env.get("HERMES_HOME") or None, errors="replace")
    return done.returncode, done.stdout or ""


def _answer(stdout: str) -> str:
    """-Q prints a resume banner then the answer; keep only the answer."""
    lines = [ln for ln in stdout.splitlines()
             if ln.strip() and not ln.strip().lstrip("↻ ").startswith(_BANNER)]
    return "\n".join(lines).strip()


class CliLane:
    name = "cli"

    def __init__(self, api=None, runner: Runner | None = None, argv: list | None = None,
                 env: dict | None = None, timeout: float = CLI_TIMEOUT_SECONDS):
        self._api = api
        self._runner = runner or _default_runner
        self._argv, self._env, self._timeout = argv, env, timeout

    @property
    def api(self):
        if self._api is None:
            self._api = importlib.import_module("tools.bot_live_delivery")
        return self._api

    def probe(self, home: Path) -> str:
        try:
            if self.api.find_canonical_live_owner(home):
                return UNAVAILABLE          # the live lane owns this
            if self.api.find_canonical_owner(home):
                return BUSY_ELSEWHERE       # an owner that cannot take a mailbox delivery
        except Exception:
            return UNAVAILABLE              # cannot prove nobody owns it: do not write
        return READY if (self._argv or _default_argv(home)) else UNAVAILABLE

    def deliver(self, home: Path, message: str, delivery_id: str) -> LaneResult:
        base = self._argv or _default_argv(home)
        if not base:
            return LaneResult("failed", delivery_id, detail="hermes command not found")
        query = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt",
                                             prefix="hermes-companion-", delete=False) as fh:
                fh.write(message)
                query = fh.name
            argv = [*base, "chat", "--in", "~", "-c", "Bot Chat", "-Q", "--query-file", query]
            code, stdout = self._runner(argv, self._env or _default_env(home), self._timeout)
        except subprocess.TimeoutExpired:
            # The killed turn may already have persisted the message: never replay it.
            return LaneResult("uncertain", delivery_id, detail="timed out")
        except Exception as exc:
            return LaneResult("failed", delivery_id, detail=type(exc).__name__)
        finally:
            if query:
                try:
                    os.unlink(query)
                except OSError:
                    pass
        if code != 0:
            return LaneResult("failed", delivery_id, detail=f"exit code {code}")
        return LaneResult("settled", delivery_id, reply=_answer(stdout))

    def poll(self, home: Path, delivery_id: str) -> LaneResult | None:
        return None  # synchronous: nothing is ever "accepted"


class LaneSet:
    """Ordered lanes; the first one whose probe says ready delivers."""

    def __init__(self, lanes: list | None = None):
        self.lanes = list(lanes) if lanes is not None else [LiveOwnerLane(), CliLane()]

    def register(self, lane, *, first: bool = False) -> None:
        self.lanes.insert(0, lane) if first else self.lanes.append(lane)

    def choose(self, home: Path):
        """(lane, 'ready') | (None, 'busy_elsewhere') | (None, 'unavailable')."""
        blocked = False
        for lane in self.lanes:
            state = lane.probe(home)
            if state == READY:
                return lane, READY
            blocked = blocked or state == BUSY_ELSEWHERE
        return None, (BUSY_ELSEWHERE if blocked else UNAVAILABLE)

    def by_name(self, name: str):
        return next((lane for lane in self.lanes if lane.name == name), None)
