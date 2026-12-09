"""hermes-bot-fabric: leave a durable trace when a session ends or is compacted.

A profile-local plugin (Hermes Agent 0.21.x), no core change. When a session of the profile is
finalized, or its context is compacted, ONE cheap auxiliary-model call distils the recent
conversation into (a) a vault note under `(020) Sessions/<agent>/<date>-<slug>.md` and (b) a few
durable facts for mem0. It does not depend on the agents remembering to do either.

  core.py      pure: settings, redaction, window choice, request/answer, note render/merge, ledger
  adapters.py  state.db (read-only), vault, mem0 REST, ledger, spool, content-free decisions log
  runtime.py   Fabric: hook entry points, worker, distill, deliver
  cli.py       hermes fabric status|run|drain|verify

Events (verified in hermes-agent 0.21.x): `on_session_finalize` (session end: CLI/TUI close, gateway
reset or shutdown) and `pre_auxiliary_call` with aux_task == "compression" (compaction; the only
plugin-visible compaction signal, `session:compress` is a gateway file hook that serve processes
never fire). `on_session_end` fires after EVERY turn, so it is deliberately not used.
"""
from __future__ import annotations

from pathlib import Path

# Relative imports are deferred into the functions: pytest (importlib mode) loads this file by
# path, and the Hermes loader only needs register(ctx).


def _install_home() -> Path | None:
    """The profile this copy of the plugin is installed in: <profile>/plugins/hermes-bot-fabric.
    A shared process (hermes serve) may run turns of several profiles; the plugin only ever works
    on the profile it was installed into, whatever scope the current turn runs in."""
    here = Path(__file__).resolve().parent
    return here.parent.parent if here.parent.name == "plugins" else None


def _default_home() -> Path:
    home = _install_home()
    if home is not None:
        return home
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        import os
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()


def register(ctx, *, home: Path | None = None, background: bool = True):
    from . import cli
    from .runtime import Fabric
    fabric = Fabric(ctx, Path(home) if home is not None else _default_home(), background=background)
    ctx.register_hook("on_session_finalize", lambda **kw: fabric.on_finalize(**kw))
    ctx.register_hook("pre_auxiliary_call", lambda **kw: fabric.on_aux_call(**kw))
    ctx.register_hook("on_session_end", lambda **kw: fabric.on_turn_end(**kw))
    if hasattr(ctx, "register_cli_command"):
        ctx.register_cli_command("fabric", "Session notes and mem0 facts on session end or compaction",
                                 cli.setup, lambda args: cli.execute(fabric, args))
    if background:
        fabric.start()
    return fabric
