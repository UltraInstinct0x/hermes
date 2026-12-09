"""Inbound delivery of an owner message into the Bot Chat (spec T3).

Route (spec C / A12):

    live Bot Chat owner present
        -> tools/bot_live_delivery.deliver_to_live_owner(home, owner, text, ...)
           (durable at-most-once mailbox, "do not reimplement the mailbox")
    no live owner (app closed)
        -> the deferred/CLI lane: run a real Bot Chat turn with the message text,
           mirroring the documented CLI lane in ``cron/scheduler_delivery.py:900-925``
           (``hermes chat --in ~ -c "Bot Chat" --create-if-missing -Q --query-file``).

Both lanes persist into the SAME Bot Chat session, so the single-source-of-truth
invariant holds either way (spec A9 dependency note). The live lookup and both
senders are injectable so the routing is unit-testable without a gateway/state.db.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Callable, Optional

log = logging.getLogger(__name__)

FindLive = Callable[[Path | str], Optional[dict]]
SendLive = Callable[..., dict]
SendCli = Callable[..., dict]

# Title literal used by the Bot Chat resume/CLI lane (spec A10; scheduler_delivery.py:922).
BOT_CHAT_TITLE = "Bot Chat"

# Banner/trailer lines the CLI lane prints around the answer. Mirrors
# ``cron/scheduler_delivery.py::_BOT_CHAT_BANNER_PREFIXES`` (do not invent a parser):
# its ``_format_failure_streams`` drops a blank line and any line that, after
# ``lstrip("↻ ")``, starts with one of these prefixes.
CLI_BANNER_PREFIXES = ("Resumed session", "session_id:")
CLI_STDOUT_TAIL = 200
CLI_RAW_TAIL = 500


def parse_cli_reply(stdout: str) -> str:
    """Extract the assistant reply from the CLI lane's stdout.

    Mirrors ``cron/scheduler_delivery.py::_format_failure_streams``: drop blank lines and
    the ``↻ Resumed session …`` banner / ``session_id: …`` trailer (a leading ``↻ `` is
    stripped before the prefix test). Returns ``""`` when nothing survives, so the caller
    can refuse to send a guess (the raw tail is then logged).
    """
    kept: list[str] = []
    for line in (stdout or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lstrip("↻ ").startswith(CLI_BANNER_PREFIXES):
            continue
        kept.append(stripped)
    return "\n".join(kept).strip()


def delivery_id_for(*parts: Any) -> str:
    """Deterministic 64-hex id from arbitrary parts (mailbox ids must be 32-64 lowercase hex).

    Used so a replayed Telegram update/forward maps to the SAME idempotency key and the
    mailbox refuses an overwrite with a different payload
    (``tools/bot_live_delivery.py:210-218``).
    """
    raw = "\x1f".join("" if p is None else str(p) for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_cli_argv(profile: str, query_file: str, *, hermes_bin: Optional[str] = None) -> list[str]:
    """The Bot Chat CLI-lane argv (mirror of ``cron/scheduler_delivery.py:900-925``).

    Prefers the running install (``python -m hermes_cli.main``) over a PATH lookup, the
    same trust order the scheduler uses; ``-p <profile>`` only when a named profile is
    requested (a bare profile home needs no flag).
    """
    if hermes_bin is None:
        try:
            import importlib.util as _ilu

            found = _ilu.find_spec("hermes_cli") is not None
        except Exception:
            found = False
        if found:
            argv = [sys.executable, "-m", "hermes_cli.main"]
        else:
            hermes_bin = shutil.which("hermes")
            if not hermes_bin:
                raise RuntimeError("hermes command not found; cannot run the Bot Chat CLI lane")
            argv = [hermes_bin]
    else:
        argv = [hermes_bin]
    if profile:
        argv += ["-p", profile]
    argv += ["chat", "--in", "~", "-c", BOT_CHAT_TITLE, "--create-if-missing",
             "-Q", "--query-file", query_file]
    return argv


def _default_find_live_owner(home: Path | str) -> Optional[dict]:
    from tools.bot_live_delivery import find_canonical_live_owner  # type: ignore[import-not-found]

    return find_canonical_live_owner(home)


def _default_send_live(home: Path | str, owner: dict, text: str, *, delivery_id: Optional[str] = None) -> dict:
    from tools.bot_live_delivery import deliver_to_live_owner  # type: ignore[import-not-found]

    kwargs = {"delivery_id": delivery_id} if delivery_id else {}
    return deliver_to_live_owner(home, owner, text, **kwargs)


def _default_send_cli(home: Path | str, profile: str, text: str, *, delivery_id: Optional[str] = None) -> dict:
    """Run one Bot Chat turn through the CLI lane with ``text`` verbatim.

    No cron framing: this IS the owner's message, so it is passed as-is (unlike
    ``_deliver_to_bot_chat``, which wraps cron output). The message text is written to a
    temp file (``--query-file``) to avoid argv length/escaping issues.
    """
    import subprocess
    import tempfile

    argv = build_cli_argv(profile, "")
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt",
                                     prefix="hermes-tg-bridge-", delete=False) as fh:
        fh.write(text)
        query_file = fh.name
    argv = build_cli_argv(profile, query_file)
    env = dict(os.environ)
    try:
        proc = subprocess.run(argv, env=env, cwd=str(Path(home)), capture_output=True, text=True)
    except OSError as exc:
        return {"error": f"CLI lane failed to launch: {exc}"}
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-CLI_RAW_TAIL:]
        return {"error": f"CLI lane exited {proc.returncode}: {tail}"}
    stdout = proc.stdout or ""
    reply = parse_cli_reply(stdout)
    result: dict = {"lane": "cli", "stdout_tail": stdout.strip()[-CLI_STDOUT_TAIL:]}
    if reply:
        result["reply_text"] = reply
    else:
        # Cannot parse a reply -> never send a guess; log the raw tail and report why.
        result["reply_text"] = ""
        result["warning"] = "CLI stdout not parseable as a reply; nothing mirrored"
        log.warning(
            "telegram-bridge: CLI lane stdout not parseable as a reply; raw tail: %r",
            stdout.strip()[-CLI_RAW_TAIL:],
        )
    return result


def deliver_inbound(
    home: Path | str,
    text: str,
    *,
    profile: str = "",
    delivery_id: Optional[str] = None,
    find_live_owner: Optional[FindLive] = None,
    send_live: Optional[SendLive] = None,
    send_cli: Optional[SendCli] = None,
) -> dict:
    """Deliver one owner message into the Bot Chat; returns ``{"lane": ..., ...}``.

    Live owner -> mailbox (``{status, delivery_id, ...}`` receipt). No live owner ->
    CLI lane. An exception from either lane is returned as ``{"lane":..., "error":...}``
    so the caller (the hook) can log it without creating a Telegram session.
    """
    find_live = find_live_owner or _default_find_live_owner
    try:
        owner = find_live(home)
    except Exception as exc:
        return {"lane": "lookup", "error": f"live-owner lookup failed: {exc}"}

    if owner:
        deliver = send_live or _default_send_live
        try:
            receipt = deliver(home, owner, text, delivery_id=delivery_id)
        except Exception as exc:
            return {"lane": "live", "error": f"mailbox delivery failed: {exc}"}
        return {"lane": "live", "receipt": receipt}

    deliver = send_cli or _default_send_cli
    try:
        result = deliver(home, profile, text, delivery_id=delivery_id)
    except Exception as exc:
        return {"lane": "cli", "error": f"CLI lane delivery failed: {exc}"}
    return {"lane": "cli", "result": result}
