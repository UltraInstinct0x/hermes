"""Post one plain line into the Bot Chat without starting an agent turn.

Used when an open issue changed but the bot's own reply did not carry it (the turn answered [SILENT],
failed, or was lost): the owner still gets the change, as a line from the Companion. It is the same
no-turn row cron's `notice` mode writes (`display_kind=cron_notice`, assistant role), so every client
already renders and syncs it; `display_metadata.source = "companion"` lets them draw it as the bot
speaking instead of a routine result. Same two lanes as cron (cron/scheduler_delivery.py):

1. a live owner advertises a mailbox: `deliver_to_live_owner(..., notice=...)`; the owner posts the row
   and settles the receipt (and since fork PR #3 a receipt pinned to a dead lease is adopted);
2. nobody owns the chat: `SessionDB.append_cron_notice` on the Bot Chat tip, idempotent on the id.

An owner that cannot take a mailbox delivery (an attached CLI) means "deferred": try again later,
never a second writer. Hermes imports are lazy and injectable so the tests need no Hermes.
"""
from __future__ import annotations

import hashlib
import importlib
from pathlib import Path

SOURCE = "companion"
POSTED, QUEUED, DEFERRED, FAILED = "posted", "queued", "deferred", "failed"


def notice_id(wake_id: str) -> str:
    """A stable 64-hex id per wake: a retry finds the same receipt or row instead of posting twice."""
    return hashlib.sha256(f"companion-notice:{wake_id}".encode()).hexdigest()


def metadata(delivery_id: str) -> dict:
    return {"delivery_id": delivery_id, "source": SOURCE, "notification_category": "result"}


def _append_direct(home: Path, text: str, meta: dict) -> bool:
    module = importlib.import_module("hermes_state")
    db = module.SessionDB(db_path=Path(home) / "state.db")
    try:
        row = db.get_session_by_title("Bot Chat")
        if not row:
            return False
        session_id = db.get_compression_tip(row["id"]) or row["id"]
        db.append_cron_notice(session_id, text, meta)
        return True
    finally:
        close = getattr(db, "close", None)
        if callable(close):
            close()


def post(home: Path, text: str, wake_id: str, *, api=None, direct=_append_direct) -> tuple[str, str]:
    """(outcome, detail). Never raises; `detail` is short and safe to log (no text)."""
    delivery_id = notice_id(wake_id)
    meta = metadata(delivery_id)
    try:
        api = api or importlib.import_module("tools.bot_live_delivery")
        owner = api.find_canonical_live_owner(home)
        if owner is not None:
            record = api.deliver_to_live_owner(home, owner, text, delivery_id=delivery_id, notice=meta)
            status = (record or {}).get("status")
            if status == "settled":
                return POSTED, "live_owner"
            if status in ("queued", "claimed"):
                return QUEUED, "live_owner"
            return FAILED, f"receipt {status}"
        if api.find_canonical_owner(home):
            return DEFERRED, "owner_without_mailbox"
        return (POSTED, "direct") if direct(home, text, meta) else (FAILED, "no Bot Chat")
    except Exception as exc:
        return FAILED, type(exc).__name__
