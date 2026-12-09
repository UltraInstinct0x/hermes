"""The model-facing tool: read the check-in settings, or make them quieter. Nothing else.

Anything that would make check-ins reach further (sooner, more per day, wider hours, ending a
pause early, a timezone that opens new hours, turning them on) is refused with the exact operator
command to hand the user. Enabling, binding and the ledger are not reachable from here at all,
because anything the model reads can be prompt-injected.
"""
from __future__ import annotations

import json

from . import core
from .core import LEVELS, TOOL_FIELDS

TOOL_NAME = "companion_checkin"
TOOLSET = "companion"

SCHEMA = {
    "name": TOOL_NAME,
    "description": (
        "Read or change how you proactively check in with the user in this chat. You check in after"
        " the chat has been quiet for base_minutes, doubling the wait after each check-in they do not"
        " answer (capped at a week), only between active_start and active_end in the USER's"
        " timezone. This tool can only make check-ins quieter: level 'less', a higher base_minutes,"
        " fewer max_daily_wakes, paused_until 'off' or a later ISO time, a later active_start or"
        " earlier active_end. Anything that makes check-ins reach further is refused with an"
        " ask_user_to_run command: tell the user to run that exact command themselves. Map requests:"
        " 'check in less' -> level less; 'quiet until Monday' -> paused_until as ISO with their UTC"
        " offset; 'stop checking in' -> paused_until 'off'; 'not before 9am' -> active_start 9. After"
        " set, confirm the change from the returned status in plain words."),
    "parameters": {
        "type": "object", "additionalProperties": False, "required": ["action"],
        "properties": {
            "action": {"type": "string", "enum": ["status", "set"]},
            "level": {"type": "string", "enum": list(LEVELS)},
            "base_minutes": {"type": "integer", "minimum": 15, "maximum": 1440},
            "max_daily_wakes": {"type": "integer", "minimum": 0, "maximum": 12},
            "active_start": {"type": "integer", "minimum": 0, "maximum": 23},
            "active_end": {"type": "integer", "minimum": 0, "maximum": 23},
            "timezone": {"type": "string"},
            "paused_until": {"type": "string"},
        },
    },
}

_VISIBLE = ("base_minutes", "active_start", "active_end", "timezone", "paused_until",
            "max_daily_wakes")


def _view(runtime) -> dict:
    """What the model may see: settings and timing, never the ledger, routes or paths."""
    snap = runtime.snapshot()
    return {"enabled": snap["enabled"], "paused": snap["paused"], "level": snap["level"],
            "settings": {k: snap["settings"][k] for k in _VISIBLE},
            "timezone_known": bool(snap["settings"]["timezone"]),
            "next_check_in": snap["next_check_in"], "last_result": snap["last_result"]}


def operator_command(runtime, changes: dict) -> str:
    return (f"hermes -p {runtime.home.name} companion configure --settings "
            f"'{json.dumps(changes, sort_keys=True)}'")


ISSUE_TOOL_NAME = "companion_issue"

ISSUE_SCHEMA = {
    "name": ISSUE_TOOL_NAME,
    "description": (
        "Keep the user's list of open issues: questions that are not settled yet and that the user"
        " wants to hear about the moment they change (a payment that has not arrived, a failing check,"
        " a decision someone owes them). Use it in routines and tasks: 'open' when you find something"
        " unresolved, 'update' when you learn something new about it, 'resolve' when it is settled with a"
        " verified result. An update or a resolve makes the bot tell the user in the Bot Chat shortly"
        " after (within the active hours); opening is quiet unless announce is true. Do not open issues"
        " for things that are fine, and use a stable id so later runs update the same issue."),
    "parameters": {
        "type": "object", "additionalProperties": False, "required": ["action"],
        "properties": {
            "action": {"type": "string", "enum": ["list", "open", "update", "resolve"]},
            "id": {"type": "string", "description": "stable id, lowercase, e.g. invoice-1042"},
            "title": {"type": "string", "description": "one line the user recognises"},
            "detail": {"type": "string", "description": "what is known now; for resolve, the verified result"},
            "announce": {"type": "boolean"},
        },
    },
}


def handle_issue(runtime, args) -> str:
    """The issue tool handler. Always returns a JSON string and never raises."""
    args = args if isinstance(args, dict) else {}
    try:
        action = args.get("action")
        if action == "list":
            return json.dumps({"ok": True, "issues": runtime.list_issues()}, ensure_ascii=False)
        if action not in ("open", "update", "resolve"):
            return json.dumps({"ok": False, "error": f"unknown action {action!r}"})
        known = {i["id"]: i for i in runtime.list_issues()}
        if action == "update" and args.get("id") not in known:
            return json.dumps({"ok": False, "error": "no such issue; open it first"})
        out = runtime.write_issue(
            args.get("id"), writer="tool", title=args.get("title"), detail=args.get("detail"),
            source="agent", status="resolved" if action == "resolve" else "open", announce=args.get("announce"))
        return json.dumps({"ok": True, **out})
    except ValueError as exc:
        return json.dumps({"ok": False, "error": str(exc)})
    except Exception as exc:
        return json.dumps({"ok": False, "error": type(exc).__name__})


def handle(runtime, args) -> str:
    """The tool handler. Always returns a JSON string and never raises."""
    args = args if isinstance(args, dict) else {}
    try:
        action = args.get("action")
        if action == "status":
            return json.dumps({"ok": True, **_view(runtime)})
        if action != "set":
            return json.dumps({"ok": False, "error": f"unknown action {action!r}"})
        changes = {k: v for k, v in args.items() if k != "action"}
        if not changes:
            return json.dumps({"ok": False, "error": "set needs at least one setting"})
        outside = set(changes) - TOOL_FIELDS
        if outside:
            return json.dumps({"ok": False, "error": "operator-only setting: " + ", ".join(sorted(outside))})
        policy, _valid, _state = runtime.store.load()
        new = core.apply_changes(policy, changes)
        if "base_minutes" in changes or "level" in changes:
            if new.base_minutes < 15:
                raise ValueError("base_minutes must be a whole number from 15 to 1440")
        reason = core.loosens(policy, new, runtime.clock())
        if reason:
            return json.dumps({
                "ok": False,
                "error": f"That change would {reason}; the tool can only make check-ins quieter.",
                "ask_user_to_run": operator_command(runtime, changes)})
        runtime.update_policy(changes)
        return json.dumps({"ok": True, **_view(runtime)})
    except ValueError as exc:
        return json.dumps({"ok": False, "error": str(exc)})
    except Exception as exc:
        return json.dumps({"ok": False, "error": type(exc).__name__})
