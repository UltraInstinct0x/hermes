"""Bot Chat detection (spec T4 / A10).

Canonical Bot Chat = the session row whose title is exactly ``"Bot Chat"``
(``tools/bot_live_delivery.py:42``), resolved to its compression tip so the
comparison survives transcript compression (``get_compression_tip``,
``hermes_state_compression.py:749``).

The SessionDB is injectable so this is unit-testable with a fake DB (no state.db,
no gateway). ``open_session_db`` is the only box-only piece and is imported lazily.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

try:  # loaded as a package submodule by the Hermes plugin loader
    from . import redact
except ImportError:  # imported top-level (unit tests / direct use)
    import redact  # type: ignore[no-redef]

log = logging.getLogger(__name__)

# Title literal: tools/bot_live_delivery.py:42 (get_session_by_title("Bot Chat")).
BOT_CHAT_TITLE = "Bot Chat"


def resolve_tip(db: Any) -> Optional[str]:
    """Compression tip session id for the row titled exactly ``Bot Chat``, else None.

    ``db`` is any object exposing ``get_session_by_title(title) -> dict | None``
    (``hermes_state_titles.py:186``) and ``get_compression_tip(session_id) -> str | None``
    (``hermes_state_compression.py:749``). Any failure is None (not fatal).
    """
    if db is None:
        return None
    try:
        row = db.get_session_by_title(BOT_CHAT_TITLE)
    except Exception as exc:
        redact.log_code(log, "TB-BOTCHAT-DB", exc)
        return None
    if not row:
        return None
    session_id = row.get("id") if isinstance(row, dict) else None
    if not session_id or not isinstance(session_id, str):
        return None
    try:
        return db.get_compression_tip(session_id) or session_id
    except AttributeError:
        # Method unavailable on this SessionDB: the row id itself is the tip.
        return session_id
    except Exception as exc:
        redact.log_code(log, "TB-BOTCHAT-DB", exc)
        return session_id


def open_session_db(home: Path | str) -> Any:
    """Open the profile's ``state.db`` read-only (box-only; lazy core import)."""
    from hermes_state import SessionDB  # type: ignore[import-not-found]

    return SessionDB(db_path=Path(home) / "state.db", read_only=True)


def canonical_bot_chat_session_id(home: Path | str, *, db: Any = None) -> Optional[str]:
    """Resolve the Bot Chat compression tip for ``home``; None when absent/unreadable."""
    own_db = db is None
    if own_db:
        if not (Path(home) / "state.db").is_file():
            return None
        try:
            db = open_session_db(home)
        except Exception as exc:
            redact.log_code(log, "TB-BOTCHAT-DB", exc)
            return None
    try:
        return resolve_tip(db)
    finally:
        if own_db and db is not None:
            try:
                db.close()
            except Exception as exc:
                redact.log_code(log, "TB-BOTCHAT-DB", exc)


def is_bot_chat_session(session_id: Optional[str], home: Path | str, *, db: Any = None) -> bool:
    """True iff ``session_id`` is the canonical Bot Chat tip for this profile."""
    if not session_id:
        return False
    return canonical_bot_chat_session_id(home, db=db) == session_id
