"""Outbound mirror: Bot Chat reply -> Telegram (spec T5 / A5, A6, A16).

``on_stream_end`` payload keys (``agent/stream_delivery.py:283-296``):
``turn_id, iteration, session_id, model, provider, surface, final_text, finished, error``.

Only the canonical Bot Chat session is mirrored (spec A10); raw cron output is never
mirrored (spec F6 / G). The notification flag follows presence:

    surface fresh  -> silent   (adapter metadata WITHOUT ``notify``; in "important" mode
                                the send is silent by default — ``telegram/adapter.py:891-896``)
    else           -> rings    (metadata ``notify=True``)

Idempotency: a per-turn ledger keyed on ``turn_id`` (fallback ``session_id``) guarantees
one Telegram send per turn, so a replayed hook payload cannot double-post (spec D5).

``send_fn`` is injectable: production wires the live Telegram adapter / send_message
sender; tests pass a recorder.
"""

from __future__ import annotations

import logging
import re
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

try:  # loaded as a package submodule by the Hermes plugin loader
    from . import presence as _presence
    from . import redact
except ImportError:  # imported top-level (unit tests / direct use)
    import presence as _presence  # type: ignore[no-redef]
    import redact  # type: ignore[no-redef]

log = logging.getLogger(__name__)

# Telegram message cap, in UTF-16 code units (``telegram/adapter.py:519``, ``:3928``).
TELEGRAM_LIMIT = 4096

_MEDIA_LINE = re.compile(r"^(media|MEDIA):")

SendFn = Callable[[str, str, bool], Any]
IsBotChatFn = Callable[[str], bool]


class MemoryLedger:
    """Bounded in-process set of already-mirrored turn ids (oldest evicted first)."""

    def __init__(self, max_size: int = 4096) -> None:
        self._seen: "OrderedDict[str, None]" = OrderedDict()
        self.max_size = max_size

    def contains(self, key: str) -> bool:
        return key in self._seen

    def add(self, key: str) -> None:
        self._seen[key] = None
        self._seen.move_to_end(key)
        while len(self._seen) > self.max_size:
            self._seen.popitem(last=False)


class FileLedger:
    """Best-effort durable ledger (one id per line) so a gateway restart does not re-send.

    Read is tolerant: a missing/unreadable file starts empty. Write is append-only and
    never raises — idempotency degrades to the in-memory view rather than blocking a send.
    """

    def __init__(self, path: Path | str, max_size: int = 4096) -> None:
        self.path = Path(path)
        self.max_size = max_size
        self._seen: "OrderedDict[str, None]" = OrderedDict()
        self._load()

    def _load(self) -> None:
        try:
            for line in self.path.read_text(encoding="utf-8-sig").splitlines():
                key = line.strip()
                if key:
                    self._seen[key] = None
        except OSError:
            pass

    def contains(self, key: str) -> bool:
        return key in self._seen

    def add(self, key: str) -> None:
        if key in self._seen:
            return
        self._seen[key] = None
        while len(self._seen) > self.max_size:
            self._seen.popitem(last=False)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(key + "\n")
        except OSError as exc:
            log.warning("telegram-bridge: ledger append failed for %s: %s", key, exc)


def decide_silent(
    surfaces: Mapping[str, float], now: float, threshold: float = _presence.IDLE_THRESHOLD_S
) -> bool:
    """Silent iff ANY presence surface is fresh (owner decision, section F4)."""
    return _presence.is_silent(surfaces, now, threshold)


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _fit_prefix(text: str, limit: int) -> int:
    """Largest index ``i`` such that ``text[:i]`` is at most ``limit`` UTF-16 units."""
    units = 0
    for index, char in enumerate(text):
        units += 2 if ord(char) > 0xFFFF else 1
        if units > limit:
            return index
    return len(text)


def split_for_telegram(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Lossless ordered split: every chunk is <= ``limit`` UTF-16 units, join == text.

    Splits just after the last newline inside the window when there is one, else hard at
    the limit (never inside a surrogate pair). No character is dropped or added.
    """
    if limit < 2:
        raise ValueError("limit must be at least 2 UTF-16 units")
    if _utf16_len(text) <= limit:
        return [text]
    chunks: list[str] = []
    rest = text
    while _utf16_len(rest) > limit:
        end = _fit_prefix(rest, limit)
        newline = rest.rfind("\n", 0, end)
        cut = newline + 1 if newline >= 0 else end
        chunks.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        chunks.append(rest)
    return chunks


def sanitize_reply(text: str) -> str:
    """Drop ``MEDIA:`` directive lines so a local path never reaches Telegram (R9b)."""
    if "MEDIA:" not in text and "media:" not in text:
        return text
    kept = [line for line in text.split("\n") if not _MEDIA_LINE.match(line.strip())]
    return "\n".join(kept)


def mirror_reply(
    *,
    session_id: str,
    final_text: str,
    turn_id: str,
    is_bot_chat_fn: IsBotChatFn,
    owner_chat_id: Optional[str],
    send_fn: SendFn,
    surfaces: Mapping[str, float],
    now: float,
    ledger: MemoryLedger | FileLedger,
    threshold: float = _presence.IDLE_THRESHOLD_S,
) -> dict:
    """Send one Bot Chat reply to Telegram, or explain why nothing was sent.

    Returns ``{"sent": bool, "reason": str, ...}``. A failed send is NOT recorded in the
    ledger, so a later retry of the same turn id is allowed (at-least-once on failure,
    exactly-once on success).
    """
    if not is_bot_chat_fn(session_id):
        return {"sent": False, "reason": "not-bot-chat"}
    original = final_text or ""
    text = sanitize_reply(original)
    if not text.strip():
        return {"sent": False, "reason": "media-only" if original.strip() else "empty"}
    if not owner_chat_id:
        return {"sent": False, "reason": "no-owner-chat-id"}

    key = turn_id or session_id
    if ledger.contains(key):
        return {"sent": False, "reason": "duplicate"}

    silent = decide_silent(surfaces, now, threshold)
    chunks = split_for_telegram(text)
    result: Any = None
    for index, chunk in enumerate(chunks):
        try:
            result = send_fn(owner_chat_id, chunk, silent)
        except Exception as exc:
            redact.log_code(log, "TB-SEND", exc, chunk=f"{index + 1}/{len(chunks)}")
            return {"sent": False, "reason": "send-failed", "error": redact.describe(exc), "silent": silent}
        if isinstance(result, dict) and result.get("error"):
            return {"sent": False, "reason": "send-failed", "error": result["error"], "silent": silent}

    ledger.add(key)
    return {"sent": True, "silent": silent, "silent_flag": silent,
            "chunks": len(chunks), "result": result}


def mirror_cli_reply(
    *,
    delivery_id: str,
    final_text: str,
    owner_chat_id: Optional[str],
    send_fn: SendFn,
    surfaces: Mapping[str, float],
    now: float,
    ledger: MemoryLedger | FileLedger,
    threshold: float = _presence.IDLE_THRESHOLD_S,
) -> dict:
    """Direct Telegram mirror for the deferred/CLI lane reply (no ``on_stream_end``).

    The CLI lane (``deliver._default_send_cli``) is the canonical Bot Chat lane *by
    construction* — it shells out to ``hermes chat -c "Bot Chat"`` — so the session guard
    is satisfied explicitly and there is no stream hook to key on. Idempotency is keyed on
    the Telegram delivery id (``deliver.delivery_id_for(...)``) in the SAME ledger the
    ``on_stream_end`` mirror uses, so a replayed inbound cannot double-post; the reply is
    otherwise sent through the shared :func:`mirror_reply` (presence-derived silent/ring).
    """
    if not delivery_id:
        return {"sent": False, "reason": "no-delivery-id"}
    return mirror_reply(
        session_id=delivery_id,
        final_text=final_text,
        turn_id=delivery_id,
        is_bot_chat_fn=lambda _sid: True,
        owner_chat_id=owner_chat_id,
        send_fn=send_fn,
        surfaces=surfaces,
        now=now,
        ledger=ledger,
        threshold=threshold,
    )
