"""Inbound owner proof + ``pre_gateway_dispatch`` decision (spec T2 / A4).

Hook: ``pre_gateway_dispatch`` — fired once per non-internal inbound event, AFTER the
internal-event guard and BEFORE auth/pairing (``hermes_cli/plugins.py:136-139``;
fire site + handler ``gateway/run_inbound.py:111-146`` invoked at ``:270``). Allowed
returns: ``{"action":"skip","reason"}`` drops the event (no Telegram session is created);
``{"action":"rewrite","text"}``; ``allow``/None = normal pipeline.

Owner proof (owner decision, section F5; never hardcoded):

    env  HERMES_BOT_OWNER_TELEGRAM_ID
    else env  TELEGRAM_HOME_CHANNEL
    else the profile's telegram ``home_channel`` (config fallback)

FAIL CLOSED: an unknown/empty owner id, a non-DM, a bot sender, or any non-owner
sender is ignored (``skip``) and never delivered — no pairing offer (F5).
Non-Telegram platforms are left alone (``allow``).
"""

from __future__ import annotations

import logging
import os
import re
import threading
from typing import Any, Callable, Mapping, Optional

try:  # loaded as a package submodule by the Hermes plugin loader
    from . import deliver as _deliver_mod
    from . import redact
except ImportError:  # imported top-level (unit tests / direct use)
    import deliver as _deliver_mod  # type: ignore[no-redef]
    import redact  # type: ignore[no-redef]

log = logging.getLogger(__name__)

# Owner decision (S09 section 12): 20 owner DMs per rolling 60 s per owner chat.
MAX_INBOUND_PER_MINUTE = 20
RATE_WINDOW_S = 60

# Owner-target env vars (spec F1/F5 + A17: TELEGRAM_HOME_CHANNEL is the home channel).
OWNER_ENV = "HERMES_BOT_OWNER_TELEGRAM_ID"
HOME_CHANNEL_ENV = "TELEGRAM_HOME_CHANNEL"

# Reason strings are asserted by unit tests; keep them stable.
REASON_NON_OWNER = "telegram-bridge: non-owner sender ignored (fail closed)"
REASON_ROUTED = "telegram-bridge: owner message routed into Bot Chat"
REASON_DELIVER_FAILED = "telegram-bridge: owner message delivery failed (kept out of the Telegram session lane)"
REASON_RATE_LIMITED = "telegram-bridge: owner message rate limited (too many in one minute)"
REASON_DUPLICATE = "telegram-bridge: duplicate Telegram update ignored"

REASON_SECRET_HELD = "telegram-bridge: a message that looks like a credential was not passed on (secrets are not accepted in chat)"

# Telegram has no secure channel: a secret typed into the chat would become an ordinary Bot Chat message, readable by the
# model and written to the transcript. The app answers a secret request in a masked field instead. This is a CONSERVATIVE
# net for the obvious cases only (well-known provider token shapes and private-key blocks); it is not a classifier.
_SECRET_SHAPES = re.compile(
    r"(?:"
    r"sk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}"  # OpenAI / Anthropic style keys
    r"|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"  # GitHub
    r"|xox[abprs]-[A-Za-z0-9-]{10,}"  # Slack
    r"|AKIA[0-9A-Z]{16}"  # AWS access key id
    r"|AIza[0-9A-Za-z_-]{30,}"  # Google API key
    r"|glpat-[A-Za-z0-9_-]{20,}"  # GitLab
    r"|hf_[A-Za-z0-9]{30,}"  # Hugging Face
    r"|\d{6,}:[A-Za-z0-9_-]{30,}"  # Telegram bot token
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r")"
)

# Said to the owner, in Telegram, when a message is held back. Plain words, no em-dash.
SECRET_HELD_REPLY = (
    "I did not pass that on. Secrets are not accepted in Telegram chat. "
    "Open Hermes Bot on your phone or computer to share it safely."
)


def looks_like_secret(text: Any) -> bool:
    """True when *text* contains a well-known credential shape. Never logs or returns the text."""
    return bool(_SECRET_SHAPES.search(text)) if isinstance(text, str) else False


_nonowner_lock = threading.Lock()
_nonowner_count = 0


def reset_counters() -> None:
    """Test seam: zero the non-owner drop counter."""
    global _nonowner_count
    with _nonowner_lock:
        _nonowner_count = 0


def _count_nonowner() -> int:
    global _nonowner_count
    with _nonowner_lock:
        _nonowner_count += 1
        return _nonowner_count


def normalize_chat_id(value: Any) -> Optional[str]:
    """Telegram ids arrive as str or int; compare as stripped strings. Empty => None."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _default_config_home_channel() -> Optional[str]:
    """Profile telegram home_channel chat id (config fallback).

    Mirrors the home-target resolution in ``cron/scheduler_delivery.py:432-438`` /
    ``:480-489``; best-effort and lazy so import never needs the core package.
    """
    try:
        from cron.scheduler_delivery import _get_config_home_channel  # type: ignore[import-not-found]

        home = _get_config_home_channel("telegram")
        return getattr(home, "chat_id", None)
    except Exception as exc:
        redact.log_code(log, "TB-OWNER-CONFIG", exc)
        return None


def resolve_owner_chat_id(
    *,
    env: Optional[Mapping[str, str]] = None,
    config_home_channel: Optional[Callable[[], Optional[str]]] = None,
) -> Optional[str]:
    """Owner Telegram chat id from env, else the profile home_channel. Never hardcoded."""
    environ: Mapping[str, str] = os.environ if env is None else env
    override = normalize_chat_id(environ.get(OWNER_ENV))
    if override:
        return override
    home_env = normalize_chat_id(environ.get(HOME_CHANNEL_ENV))
    if home_env:
        return home_env
    getter = config_home_channel or _default_config_home_channel
    try:
        return normalize_chat_id(getter())
    except Exception as exc:
        redact.log_code(log, "TB-OWNER-RESOLVE", exc)
        return None


def _platform_value(source: Any) -> Optional[str]:
    """Platform name for a SessionSource (``Platform`` enum or a bare string fake)."""
    platform = getattr(source, "platform", None)
    value = getattr(platform, "value", platform)
    return value if isinstance(value, str) else None


def is_owner_dm(event: Any, owner_chat_id: Optional[str]) -> bool:
    """Proof that ``event`` is the owner's private Telegram DM.

    Requires platform telegram, ``chat_type == "dm"``, not a bot, and BOTH
    ``source.user_id`` and ``source.chat_id`` equal the owner id (in a Telegram DM the
    two are the same numeric id). Any missing/unknown piece fails closed.
    """
    if not owner_chat_id:
        return False
    source = getattr(event, "source", None)
    if source is None:
        return False
    if _platform_value(source) != "telegram":
        return False
    if getattr(source, "chat_type", None) != "dm":
        return False
    if getattr(source, "is_bot", False):
        return False
    user_id = normalize_chat_id(getattr(source, "user_id", None))
    chat_id = normalize_chat_id(getattr(source, "chat_id", None))
    return user_id == owner_chat_id and chat_id == owner_chat_id


def delivery_key(event: Any) -> Optional[str]:
    """Idempotency key: Telegram ``platform_update_id`` first, else ``chat_id::message_id``.

    Returns the deterministic delivery id (``deliver.delivery_id_for``) or None when the
    event carries neither id (then no dedup and no delivery id is possible).
    """
    source = getattr(event, "source", None)
    chat_id = getattr(source, "chat_id", None)
    update_id = getattr(event, "platform_update_id", None)
    if update_id is not None:
        return _deliver_mod.delivery_id_for("telegram", chat_id, update_id)
    message_id = getattr(event, "message_id", None)
    if message_id:
        return _deliver_mod.delivery_id_for("telegram", chat_id, message_id)
    return None


def inbound_text(event: Any) -> str:
    """Text to deliver: the caption/text verbatim, or a marker for caption-less media.

    A local media path is never delivered (spec S09 R9a).
    """
    text = getattr(event, "text", "") or ""
    if text.strip():
        return text
    media_types = getattr(event, "media_types", None) or []
    if media_types:
        return f"[telegram media: {media_types[0]}]"
    return text


def _drop_non_owner(source: Any, owner_chat_id: Optional[str]) -> dict:
    count = _count_nonowner()
    redact.log_code(
        log, "TB-INBOUND-NONOWNER",
        count=count,
        chat_type=getattr(source, "chat_type", None),
        has_user="true" if getattr(source, "user_id", None) else "false",
        owner="present" if owner_chat_id else "MISSING",
    )
    return {"action": "skip", "reason": REASON_NON_OWNER}


def decide(
    event: Any,
    *,
    owner_chat_id: Optional[str],
    deliver: Optional[Callable[[str], Any]] = None,
    rate_limiter: Any = None,
    ledger: Any = None,
    on_secret: Optional[Callable[[], Any]] = None,
) -> dict:
    """Pure ``pre_gateway_dispatch`` decision for one event.

    ``deliver(text)`` is called exactly once with the message text for a proven owner DM;
    it is the injection seam for the unit test (D1) and for the real Bot Chat delivery.
    A delivery exception still returns ``skip`` so no Telegram session is created.

    A message that looks like a credential (``looks_like_secret``) is NOT delivered: Telegram has no secure channel,
    so ``on_secret()`` (when given) tells the owner plainly to use the app, and the event is skipped. The text is
    never logged; only a count-free log code is written.

    Order: owner proof, duplicate check (``ledger``), rate limit (``rate_limiter``),
    delivery. Both optional collaborators default to off. A key is recorded in the ledger
    only after a successful delivery, so a failed delivery can be retried by a replay.
    """
    source = getattr(event, "source", None)
    if _platform_value(source) != "telegram":
        return {"action": "allow"}

    if not is_owner_dm(event, owner_chat_id):
        return _drop_non_owner(source, owner_chat_id)

    key = delivery_key(event)
    if ledger is not None and key is not None and ledger.contains(key):
        redact.log_code(log, "TB-INBOUND-DUP", key=redact.fingerprint_8(key))
        return {"action": "skip", "reason": REASON_DUPLICATE}

    if rate_limiter is not None and not rate_limiter.allow(owner_chat_id):
        redact.log_code(
            log, "TB-INBOUND-RATE",
            count=rate_limiter.count(owner_chat_id) + 1,
            limit=rate_limiter.max_events, window_s=int(rate_limiter.window_s),
        )
        return {"action": "skip", "reason": REASON_RATE_LIMITED}

    if looks_like_secret(inbound_text(event)):
        redact.log_code(log, "TB-INBOUND-SECRET-HELD")
        if on_secret is not None:
            try:
                on_secret()
            except Exception as exc:  # telling the owner must never break the decision
                redact.log_code(log, "TB-INBOUND-SECRET-REPLY", exc)
        return {"action": "skip", "reason": REASON_SECRET_HELD}

    if deliver is not None:
        try:
            deliver(inbound_text(event))
        except Exception as exc:
            redact.log_code(log, "TB-INBOUND-DELIVER", exc)
            return {"action": "skip", "reason": REASON_DELIVER_FAILED}
    if ledger is not None and key is not None:
        ledger.add(key)
    return {"action": "skip", "reason": REASON_ROUTED}
