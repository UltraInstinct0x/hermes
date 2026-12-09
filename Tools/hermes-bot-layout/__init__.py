"""hermes-bot-layout: the app_layout tool for the Hermes Bot app.

Single source of truth for the grammar text is grammar.txt next to this file (mirrored from
docs/guide/bot-layout-grammar.md in the app repo). The renderer parser is
src/lib/runtime-store.ts parseUiLayoutPreset. Keep the three in sync in one commit.
"""
from __future__ import annotations

import os
import re

_HERE = os.path.dirname(os.path.abspath(__file__))

_VERBS = {
    "open", "move", "focus", "close", "close-pane", "single", "widths", "order",
    # legacy forms the renderer still accepts
    "split", "beside", "ratio", "width", "default", "close-secondary",
}


def _grammar() -> str:
    try:
        with open(os.path.join(_HERE, "grammar.txt"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return "Arrange the Hermes Bot app panes and tabs (grammar file missing)."


def _bad_verbs(commands: str) -> list[str]:
    bad = []
    for raw in commands.split(";"):
        cmd = raw.strip()
        if not cmd:
            continue
        verb = re.split(r"[:@]", cmd, 1)[0].strip().lower()
        if verb not in _VERBS:
            bad.append(cmd)
    return bad


def _handler(args, **_kw):
    from tools import desktop_ui
    from tools.registry import tool_error

    commands = str((args or {}).get("commands", "")).strip()
    if not commands:
        return tool_error("commands is required, e.g. open:url:https://a.com@new;open:history@left")
    bad = _bad_verbs(commands)
    if bad:
        return tool_error("Unknown layout command(s): " + ", ".join(bad) + ". Valid verbs: "
                          + ", ".join(sorted(v for v in _VERBS if v not in {"beside", "width", "close-secondary"})) + ".")
    return desktop_ui.emit_or_error(
        "layout.apply", {"preset": commands}, "Failed to apply layout: ",
        "app_layout only works when the Hermes Bot app is the live client of this turn.",
        {"success": True, "commands": commands, "note": "Sent to the app. A failure note in the app means a command did not resolve."},
    )


def register(ctx) -> None:
    schema = {
        "name": "app_layout",
        "description": _grammar(),
        "parameters": {
            "type": "object",
            "properties": {
                "commands": {
                    "type": "string",
                    "description": "One or more layout commands separated by ';', e.g. open:url:https://a.com@new;open:history@left",
                },
            },
            "required": ["commands"],
        },
    }
    ctx.register_tool(name="app_layout", toolset="desktop_ui", schema=schema, handler=_handler, emoji="🪟")
