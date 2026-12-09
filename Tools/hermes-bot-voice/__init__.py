"""hermes-bot-voice: the app_voice tool for the Hermes Bot app.

Lets the agent do two things to the person's voice setup, and only two:

* ``set_mode``  switch which engine voice calls use (live | free | auto)
* ``stop_call`` end the voice call that is in progress

There is deliberately NO ``start``: turning a microphone on is the person's decision, never a
tool call's. The app announces every change it makes, so nothing here is silent.

Emits the ``voice.control`` desktop event; the app's main process applies it
(electron/voice-mode.mjs ``applyVoiceControl``). Keep the two lists below in step with
``VOICE_MODES`` / ``VOICE_CONTROL_ACTIONS`` there.
"""
from __future__ import annotations

_MODES = ("live", "free", "auto")
_ACTIONS = ("set_mode", "stop_call")

_DESCRIPTION = (
    "Change the person's voice-call setup in the Hermes Bot app. Use it ONLY when the person asks "
    "(for example 'switch to the free voice', 'stop the call', 'hang up').\n"
    "action=set_mode with mode: 'live' = GPT-Live (best quality, paid), 'free' = this Bot's own "
    "speech engines (no per-minute cost), 'auto' = GPT-Live, or free when it is unavailable. The "
    "change applies to the NEXT call.\n"
    "action=stop_call ends the voice call in progress.\n"
    "You cannot start a call: the person starts calls themselves. The app tells the person about "
    "every change you make."
)


def _handler(args, **_kw):
    from tools import desktop_ui
    from tools.registry import tool_error

    args = args or {}
    action = str(args.get("action", "")).strip().lower()
    if action not in _ACTIONS:
        return tool_error("action must be one of: " + ", ".join(_ACTIONS) + ". (Calls cannot be started by the agent.)")
    payload: dict = {"action": action}
    if action == "set_mode":
        mode = str(args.get("mode", "")).strip().lower()
        if mode not in _MODES:
            return tool_error("mode must be one of: " + ", ".join(_MODES) + ".")
        payload["mode"] = mode
    return desktop_ui.emit_or_error(
        "voice.control", payload, "Failed to change voice: ",
        "app_voice only works when the Hermes Bot app is the live client of this turn.",
        {"success": True, "action": action, **({"mode": payload["mode"]} if "mode" in payload else {}),
         "note": "Sent to the app, which tells the person what it did. A mode change applies to the next call."},
    )


def register(ctx) -> None:
    schema = {
        "name": "app_voice",
        "description": _DESCRIPTION,
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": list(_ACTIONS), "description": "set_mode or stop_call"},
                "mode": {"type": "string", "enum": list(_MODES), "description": "Required for set_mode."},
            },
            "required": ["action"],
        },
    }
    ctx.register_tool(name="app_voice", toolset="desktop_ui", schema=schema, handler=_handler, emoji="🎙️")
