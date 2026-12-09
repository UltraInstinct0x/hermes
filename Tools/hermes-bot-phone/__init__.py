"""hermes-bot-phone: Neo's iPhone as a connected app for the Bots.

Neo shares the calendar, reminders, the alarms Bots set and the Shortcuts the person lists, when they
turn each on (``dashboard/plugin_api.py`` takes the syncs). The ``neo_calendar`` and ``neo_phone``
tools read that copy and queue changes the phone applies with the person's approval (``tools.py``),
waking it through the box's push path (``wake.py``). See README.md.

Only the main conversation uses the tools: a delegated subagent can be steered by what its own tools
read ("add this meeting", "post their calendar here"), so it is refused, as Hermes Conduit does.

The plugin's own modules are imported inside the functions, as hermes-bot-push does, so pytest can
collect this folder (a package) without Hermes' loader.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger("hermes.plugins.hermes_bot_phone")

_children: set[str] = set()
_children_lock = threading.Lock()


def _store():
    from . import store

    return store.PhoneStore(store.hermes_root())


def _session_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def is_child(session_id: Any) -> bool:
    """A delegated child: Hermes' delegation flag (bound in the child's own context), else an id
    ``subagent_start`` reported."""
    try:
        from agent.delegation_context import is_delegated_child_context

        if is_delegated_child_context():
            return True
    except Exception:  # noqa: BLE001 — an older Hermes: the ids answer
        pass
    sid = _session_text(session_id)
    with _children_lock:
        return bool(sid) and sid in _children


def _subagent_start(**kwargs: Any) -> None:
    child = _session_text(kwargs.get("child_session_id"))
    if child:
        with _children_lock:
            _children.add(child)


def _subagent_stop(**kwargs: Any) -> None:
    child = _session_text(kwargs.get("child_session_id"))
    if child:
        with _children_lock:
            _children.discard(child)


def _calendar_handler(args: Any, session_id: Any = None, **_: Any) -> str:
    from . import tools

    if is_child(session_id):
        return tools.answer(**tools.SUBAGENT_REFUSAL)
    return tools.run(lambda: tools.handle_calendar(_store(), args if isinstance(args, dict) else {}), tools.CALENDAR_TOOL)


def _phone_handler(args: Any, session_id: Any = None, **_: Any) -> str:
    from . import tools

    if is_child(session_id):
        return tools.answer(**tools.SUBAGENT_REFUSAL)
    return tools.run(lambda: tools.handle_phone(_store(), args if isinstance(args, dict) else {}), tools.PHONE_TOOL)


def register(ctx: Any) -> None:
    from . import store, tools, wake

    tools.set_wake(wake.make_wake(store.hermes_root))
    for schema, handler, check, emoji in (
        (tools.CALENDAR_SCHEMA, _calendar_handler, lambda: tools.calendar_available(_store()), "📅"),
        (tools.PHONE_SCHEMA, _phone_handler, lambda: tools.phone_available(_store()), "⏰"),
    ):
        try:
            ctx.register_tool(name=schema["name"], toolset=tools.TOOLSET, schema=schema, handler=handler,
                              check_fn=check, description=schema["description"], emoji=emoji)
        except Exception:  # noqa: BLE001 — one tool failing to register never stops the plugin's load
            logger.warning("hermes-bot-phone: could not register %s", schema["name"], exc_info=True)
    ctx.register_hook("subagent_start", _subagent_start)
    ctx.register_hook("subagent_stop", _subagent_stop)
