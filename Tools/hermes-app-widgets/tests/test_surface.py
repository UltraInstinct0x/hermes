"""The app's standing section (surface.py): through Hermes's own section renderer, only for the app's sessions."""
from __future__ import annotations

from harness import plugin_module


def sections(platform: str, session_id: str) -> dict:
    from hermes_cli.plugins import render_system_prompt_sections

    return {s.id: s for s in render_system_prompt_sections({"platform": platform, "session_id": session_id})}


def text(section) -> str:
    return getattr(section, "content", None) or getattr(section, "text", "") or str(section)


def test_an_app_marked_bot_chat_hears_markdown_renders_here(hermes):
    live = plugin_module("")._instance()
    live.mark_session("sess-bot-chat")
    rendered = sections("cli", "sess-bot-chat")
    assert "hermes-app-surface" in rendered
    body = text(rendered["hermes-app-surface"])
    assert "Markdown renders here" in body and "`widget` tool" in body
    assert "plain terminal" in body, "it says which earlier note it overrides"
    assert len(body) < 600


def test_the_section_is_only_for_the_apps_sessions(hermes):
    live = plugin_module("")._instance()
    live.mark_session("sess-bot-chat-2")
    assert "hermes-app-surface" not in sections("cli", "sess-a-terminal-chat")
    assert "hermes-app-surface" not in sections("telegram", "sess-tg-surface")
    assert "hermes-app-surface" not in sections("subagent", "sess-bot-chat-2")
    live.subagent_start(child_session_id="sess-helper-surface")
    live.mark_session("sess-helper-surface")
    assert "hermes-app-surface" not in sections("cli", "sess-helper-surface")


def test_a_broken_engine_renders_nothing():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "surface.py"
    spec = importlib.util.spec_from_file_location("surface_alone", path)
    surface = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(surface)

    class Broken:
        def session(self, *args):
            raise OSError("store unreadable")

    assert surface.section(Broken(), {"platform": "cli", "session_id": "x"}) == ""
