"""Log-safe helpers: secret fingerprints, scrubbed one-line causes, stable code lines.

Every failure the bridge used to swallow is reported as ONE warning of the form
``telegram-bridge: code=<CODE> [field=value ...] cause=<one line>`` (spec S09 R1).
The cause is the exception class plus message, collapsed to one line, scrubbed of any
bot token and truncated to 200 characters. A token is never printed; when a fingerprint
is wanted it is ``token_sha256_8=<first 8 hex of sha256>``.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
from typing import Any, Iterable

CAUSE_MAX = 200
REDACTED = "[redacted]"

# Telegram bot tokens look like ``<digits>:<35 url-safe chars>``; also catch ``bot<token>``
# inside Bot API URLs that urllib may echo into an exception message.
_TOKEN_SHAPE = re.compile(r"(?:bot)?\d{6,}:[A-Za-z0-9_-]{20,}")

_lock = threading.Lock()
_secrets: set[str] = set()


def fingerprint_8(value: Any) -> str:
    """First 8 hex chars of sha256(value); safe to log in place of a secret or id."""
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:8]


def register_secret(value: Any) -> None:
    """Remember a secret so every later cause string is scrubbed of it."""
    text = str(value or "")
    if len(text) >= 4:
        with _lock:
            _secrets.add(text)


def _known_secrets(extra: Iterable[str] = ()) -> list[str]:
    with _lock:
        found = set(_secrets)
    env_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if env_token:
        found.add(env_token)
    found.update(s for s in extra if s)
    return sorted((s for s in found if len(s) >= 4), key=len, reverse=True)


def scrub(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Remove known secrets and anything token-shaped from ``text``."""
    for secret in _known_secrets(extra_secrets):
        text = text.replace(secret, REDACTED)
    return _TOKEN_SHAPE.sub(REDACTED, text)


def one_line(text: Any, limit: int = CAUSE_MAX, extra_secrets: Iterable[str] = ()) -> str:
    """Scrubbed, whitespace-collapsed, truncated single line."""
    collapsed = " ".join(str(text).split())
    return scrub(collapsed, extra_secrets)[:limit]


def describe(exc: BaseException, extra_secrets: Iterable[str] = ()) -> str:
    """``ClassName: message`` as one scrubbed line of at most 200 characters."""
    return one_line(f"{type(exc).__name__}: {exc}", CAUSE_MAX, extra_secrets)


def log_code(logger: logging.Logger, code: str, cause: Any = None, **fields: Any) -> str:
    """Emit one structured WARNING and return its text.

    ``cause`` may be an exception (described) or a string (scrubbed). Extra ``fields``
    are rendered ``key=value`` before the cause, in call order.
    """
    parts = [f"telegram-bridge: code={code}"]
    parts.extend(f"{key}={one_line(value, 80)}" for key, value in fields.items())
    if cause is not None:
        text = describe(cause) if isinstance(cause, BaseException) else one_line(cause)
        parts.append(f"cause={text}")
    message = " ".join(parts)
    logger.warning("%s", message)
    return message
