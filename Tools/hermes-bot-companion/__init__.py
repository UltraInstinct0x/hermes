"""hermes-bot-companion: idle check-ins from a Hermes Bot into its one canonical Bot Chat.

A profile-local plugin for the Hermes Bot profile (Hermes Agent 0.21.x). No Telegram, no UI
surface, no core change. Layout:

  core.py       pure policy, schedule, event ledger, decision, prompts (fully unit-tested)
  appraisal.py  pure worth-waking prompt, schema, validation
  runtime.py    the thin adapter: one tick wires the core to files, the model and a lane
  lanes.py      LiveOwnerLane / CliLane, the same lanes the cron bot-chat delivery uses
  activity.py   Bot Chat activity from the profile's state.db
  arming.py     gateway-owner.json + heartbeat.json: which process may dispatch, proven
  store.py      one private JSON file under an flock
  issues.py     pure open-issues ledger: what the owner wants to hear about when it changes
  notice.py     one plain no-turn line into the Bot Chat (the explanation line, test-line)
  push.py       message.proactive to the BFF intake, so a phone nobody looks at gets an alert
  tool.py       companion_checkin (read, or make quieter) and companion_issue (keep the open issues)
  cli.py        hermes companion status|why|report|issue|issues|test-line|bind|...

How a signal becomes a message the owner notices: WORKING-PATH.md.

Registration does not schedule wakes; the S35 native cron jobs own scheduling.
"""
from __future__ import annotations

import threading
from pathlib import Path

# Relative imports are deferred into the functions below: pytest (importlib mode) imports this
# file by path with no parent package, and the Hermes loader only needs register(ctx).


class _Runtimes:
    """One Runtime per profile home. The tool runs in whichever process serves the turn, so the
    home is resolved per call (the registration-time home is the fallback)."""

    def __init__(self, ctx, default_home: Path):
        from .runtime import Runtime
        self.ctx, self.default_home = ctx, Path(default_home)
        self.primary = Runtime(ctx, self.default_home)
        self._extra: dict[str, Runtime] = {}
        self._lock = threading.Lock()

    def current(self):
        from .runtime import Runtime, resolve_home
        home = resolve_home(self.default_home)
        try:
            same = home.resolve() == self.default_home.resolve()
        except OSError:
            same = False
        if same:
            return self.primary
        key = str(home)
        with self._lock:
            if key not in self._extra:
                self._extra[key] = Runtime(self.ctx, home)
            return self._extra[key]

    def close(self) -> None:
        self.primary.close()


def _default_home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        import os
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()


def register(ctx, *, home: Path | None = None):
    from . import cli, tool
    runtimes = _Runtimes(ctx, Path(home) if home is not None else _default_home())
    ctx.register_tool(
        name=tool.TOOL_NAME, toolset=tool.TOOLSET, schema=tool.SCHEMA,
        handler=lambda args, **_kw: tool.handle(runtimes.current(), args),
        check_fn=lambda: True)
    ctx.register_tool(
        name=tool.ISSUE_TOOL_NAME, toolset=tool.TOOLSET, schema=tool.ISSUE_SCHEMA,
        handler=lambda args, **_kw: tool.handle_issue(runtimes.current(), args),
        check_fn=lambda: True)
    ctx.on_unload(runtimes.close)
    if hasattr(ctx, "register_cli_command"):
        ctx.register_cli_command(
            "companion", "Idle check-ins into the bot's Bot Chat", cli.setup,
            lambda args: cli.execute(runtimes.current(), args))
    return runtimes.primary
