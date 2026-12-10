"""A standing system prompt section for the Hermes app's chats: this is the app, so Markdown and widgets render.

Hermes files a chat the app opens through ``hermes serve`` (a Bot Chat) as a local session, so its turns get Hermes's
CLI platform hint, which says Markdown does NOT render. That's wrong in the app, and the widgets section never
says otherwise. This section is the same kind of prompt block as the widgets section, for the same sessions
(``Widgets.session(...).app``: marked by the app, or one of the configured app platforms), so a chat keeps it rather
than hearing it once. Hermes freezes it into a session's prompt when the session starts and renders it again at each
compaction (with the id the chat had before compacting, which the app marks), so a chat already running gets it at
its next compaction or ``/new``. It lives apart from the widgets section, which is already at its 4,000-character
limit.
"""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("hermes_app_widgets")

TEXT = (
    "## Hermes app\n"
    "This chat is read in the Hermes app, not in a terminal. Markdown renders here (headings, lists, tables, code "
    "blocks, links), and so do widgets from the `widget` tool. Where an earlier platform note says this is a plain "
    "terminal where Markdown doesn't render, that note is about another client: format your replies for the app.\n"
)


def section(widgets: Any, info: Any) -> str:
    """The section's text for an app session, else ``""`` (a subagent, a messaging chat, a chat the app never
    marked)."""
    try:
        platform = str((info or {}).get("platform") or "").lower()
        session_id = str((info or {}).get("session_id") or "")
        if platform == "subagent":
            return ""
        return TEXT if widgets.session(session_id, platform).app else ""
    except Exception:
        logger.debug("widgets: app section failed", exc_info=True)
        return ""

