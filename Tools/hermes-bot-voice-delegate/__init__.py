"""hermes-bot-voice-delegate: the voice_delegate tool for the Hermes Bot app's voice agent.

The voice agent (profile ``hermesvoice``) answers what needs no tools or private data itself and
sends the deeper work off with this tool instead of ``message_agent``: the tool does not message
another agent. It emits the ``voice.delegate`` desktop event carrying the cleaned-up request, and the
app (electron/voice-agent.mjs) submits that text to the person's Bot Chat as an ordinary USER message,
tagged as a voice turn, plays a pre-recorded opening line of the chosen ``kind`` and ``lang``, and
reads the reply out as it streams, or hands it back to the voice agent to summarise, according to
``delivery``. Nothing the voice agent says reaches the Bot Chat.

Only works when the Hermes Bot app is the live client of the turn (like app_layout / app_voice).
"""
from __future__ import annotations

# Keep in step with MAX_PROMPT / MAX_CONTEXT and the filler kinds in electron/voice-agent.mjs and
# electron/voice-fillers.mjs.
MAX_PROMPT = 4000
MAX_CONTEXT = 300
DELIVERIES = ("summarize", "speak_full")
KINDS = ("thinking", "researching", "remembering", "planning", "working", "app")
LANGS = ("tr", "en")

_DESCRIPTION = (
    "Use this for deeper thinking, research and tools: any broad request to research, compare, "
    "investigate, learn or find out how to do something (by default, without being asked), long work, "
    "and whatever needs a shell, files, memory or notes, reminders, other Mac apps, or the person's own "
    "data. Showing or opening a page when the person asks to see it is yours, not this tool's: do that "
    "with your own tools first, then call this tool last in the same turn.\n"
    "Say NOTHING before calling it and nothing after: a pre-recorded opening line is played for you, "
    "so just call the tool.\n"
    "prompt: the request exactly as the person would have typed it themselves, in first person and "
    "in their language. Fix speech-to-text slips, drop fillers and false starts, spell out what "
    "'it' and 'that' refer to, keep every detail they gave, add nothing they did not say. Do not "
    "mention voice, a call, or yourself. Do not answer the request in the prompt.\n"
    "delivery: 'speak_full' when the person wants to HEAR the content itself (a joke, a story, an "
    "explanation, reading something out): the whole reply is read aloud. 'summarize' (default) for "
    "status, results and reports: long or structured replies are summarised for the ear.\n"
    "context: optional, at most 300 characters, only when the request refers back to something said "
    "earlier in the call and the prompt alone would be unclear.\n"
    "kind: which opening line fits what you are about to do: thinking, researching, remembering, "
    "planning, working, or app (something on screen). lang: tr or en, the language the person speaks."
)


def _choice(value, allowed, default):
    return value if value in allowed else default


def _handler(args, **_kw):
    from tools import desktop_ui
    from tools.registry import tool_error

    args = args or {}
    raw = args.get("prompt")
    prompt = raw.strip() if isinstance(raw, str) else ""
    if not prompt:
        return tool_error("prompt is required: the cleaned-up request in the person's own voice.")
    payload = {
        "prompt": prompt[:MAX_PROMPT],
        "delivery": _choice(args.get("delivery"), DELIVERIES, "summarize"),
        "kind": _choice(args.get("kind"), KINDS, "thinking"),
        "lang": _choice(args.get("lang"), LANGS, "tr"),
    }
    context = args.get("context")
    if isinstance(context, str) and context.strip():
        payload["context"] = context.strip()[:MAX_CONTEXT]
    return desktop_ui.emit_or_error(
        "voice.delegate", payload, "Failed to start that: ",
        "voice_delegate only works when the Hermes Bot app is the live client of this turn.",
        {"success": True},
    )


def register(ctx) -> None:
    schema = {
        "name": "voice_delegate",
        "description": _DESCRIPTION,
        "parameters": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "The corrected request, first person, as the person would type it.",
                },
                "delivery": {
                    "type": "string",
                    "enum": list(DELIVERIES),
                    "description": "speak_full: read the whole reply aloud. summarize (default): summarise long or structured replies.",
                },
                "context": {
                    "type": "string",
                    "description": "Optional, at most 300 characters: what the request refers back to.",
                },
                "kind": {
                    "type": "string",
                    "enum": list(KINDS),
                    "description": "Which pre-recorded opening line to play.",
                },
                "lang": {
                    "type": "string",
                    "enum": list(LANGS),
                    "description": "The language the person speaks.",
                },
            },
            "required": ["prompt"],
        },
    }
    ctx.register_tool(name="voice_delegate", toolset="desktop_ui", schema=schema, handler=_handler, emoji="🎙️")


__all__ = ["register", "MAX_PROMPT", "MAX_CONTEXT"]
