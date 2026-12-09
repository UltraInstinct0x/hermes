"""telegram-bridge — make Telegram a SURFACE of the single canonical "Bot Chat".

Registered hooks (spec A4, A5):

  pre_gateway_dispatch  route an owner Telegram DM into the Bot Chat and DROP the
                        Telegram event, so no ``agent:<profile>:telegram:dm:*``
                        session is ever created (``gateway/run_inbound.py:270``).
  on_stream_end         mirror the Bot Chat reply back to Telegram, silenced while a
                        presence surface is fresh (``agent/stream_delivery.py:296``).

Fail-closed: the owner chat id comes from ``HERMES_BOT_OWNER_TELEGRAM_ID`` or the
profile's ``TELEGRAM_HOME_CHANNEL``/home_channel; anything unknown is ignored. No
hermes-agent core change — this package lives in the profile's plugins dir.

See README.md for the presence contract, install steps and rollback.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any, Optional

try:  # loaded by the Hermes plugin loader as ``hermes_plugins.telegram_bridge``
    from . import botchat, deliver as deliver_mod, inbound, outbound, presence, ratelimit, redact
    from . import typing_indicator as typing_mod
except ImportError:  # imported as a top-level module (unit tests / direct use)
    import botchat  # type: ignore[no-redef]
    import deliver as deliver_mod  # type: ignore[no-redef]
    import inbound  # type: ignore[no-redef]
    import outbound  # type: ignore[no-redef]
    import presence  # type: ignore[no-redef]
    import ratelimit  # type: ignore[no-redef]
    import redact  # type: ignore[no-redef]
    import typing_indicator as typing_mod  # type: ignore[no-redef]

log = logging.getLogger(__name__)

# Per-turn idempotency for mirrored replies (one Telegram send per Bot Chat turn).
_LEDGER = outbound.MemoryLedger()
# Inbound idempotency (keyed on update id, else chat_id::message_id) and rate limit.
_INBOUND_LEDGER = outbound.MemoryLedger(max_size=4096)
_RATE_LIMITER = ratelimit.SlidingWindowLimiter(
    inbound.MAX_INBOUND_PER_MINUTE, inbound.RATE_WINDOW_S
)
# One lock per owner chat: deliveries for a chat run strictly in arrival order.
_CHAT_LOCKS: dict[str, asyncio.Lock] = {}


def reset_state() -> None:
    """Test seam: clear in-process ledgers, limiter and chat locks."""
    global _LEDGER, _INBOUND_LEDGER, _RATE_LIMITER
    _LEDGER = outbound.MemoryLedger()
    _INBOUND_LEDGER = outbound.MemoryLedger(max_size=4096)
    _RATE_LIMITER = ratelimit.SlidingWindowLimiter(
        inbound.MAX_INBOUND_PER_MINUTE, inbound.RATE_WINDOW_S
    )
    _CHAT_LOCKS.clear()
    inbound.reset_counters()


def _hermes_home() -> Path:
    from hermes_constants import get_hermes_home  # type: ignore[import-not-found]

    return Path(get_hermes_home())


def _active_home() -> Path:
    """Home of the ACTIVE turn scope: context-local override first, else the fallback.

    The multiplexing gateway serves several profiles from one process, so the
    process-global home/profile are NOT the turn's. ``get_hermes_home_override`` is the
    context-local Hermes home the router installed for the scope this hook runs in; only
    when it is absent (single-profile process, older core) is the previous resolution used.
    """
    try:
        from hermes_constants import get_hermes_home_override  # type: ignore[import-not-found]

        override = get_hermes_home_override()
    except Exception as exc:
        redact.log_code(log, "TB-PROFILE", exc)
        override = None
    if override:
        return Path(override)
    return _hermes_home()


def _profile_name(home: Optional[Path] = None) -> str:
    """Profile id owning ``home``; the process-global active profile is only a fallback.

    ``profile_name_for_home`` derives the canonical id from the turn's home (the
    multiplex-safe source). Only when that cannot name the home (a non-profile home, or an
    older core) does the previous process-global ``get_active_profile_name`` apply.
    """
    if home is None:
        try:
            home = _active_home()
        except Exception as exc:
            redact.log_code(log, "TB-PROFILE", exc)
            home = None
    if home is not None:
        try:
            from hermes_constants import profile_name_for_home  # type: ignore[import-not-found]

            name = profile_name_for_home(home)
            if name:
                return name
        except Exception as exc:
            redact.log_code(log, "TB-PROFILE", exc)
    try:
        from hermes_cli.profiles import get_active_profile_name  # type: ignore[import-not-found]

        return get_active_profile_name() or ""
    except Exception as exc:
        redact.log_code(log, "TB-PROFILE", exc)
        return ""


def _scope_token() -> tuple[str, Optional[str]]:
    """``TELEGRAM_BOT_TOKEN`` from the ACTIVE turn secret scope, plus that scope's home.

    The multiplexer installs the routed profile's ``.env`` values as a per-turn secret
    scope WITHOUT mutating ``os.environ``; reading it here gives each profile its own bot.
    Returns ``("", None)`` when no scope is installed or the API is unavailable.
    """
    try:
        from agent.secret_scope import (  # type: ignore[import-not-found]
            current_secret_scope, current_secret_scope_home,
        )

        scope = current_secret_scope()
        if not scope:
            return "", None
        token = scope.get("TELEGRAM_BOT_TOKEN") or ""
        scope_home: Optional[str] = None
        try:
            scope_home = current_secret_scope_home()
        except Exception:
            scope_home = None
        return token, scope_home
    except Exception as exc:
        redact.log_code(log, "TB-TOKEN", exc)
        return "", None


def _env_file_token(home: Path) -> str:
    """``TELEGRAM_BOT_TOKEN`` from the profile's own ``<home>/.env``; ``""`` when absent.

    Parsing goes through the core ``load_env_file`` tokenizer when present so the bridge
    reads a ``.env`` exactly as Hermes does (a missing file is ``{}``, never an error). A
    tiny reader covers an older core without that helper.
    """
    env_path = Path(home) / ".env"
    try:
        from agent.secret_scope import load_env_file  # type: ignore[import-not-found]

        return load_env_file(env_path).get("TELEGRAM_BOT_TOKEN") or ""
    except Exception:
        pass
    try:
        text = env_path.read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        if key.strip().removeprefix("export").strip() == "TELEGRAM_BOT_TOKEN":
            return value.strip().strip("'\"")
    return ""


def _telegram_token() -> str:
    """Bot token for the ACTIVE profile: turn secret scope, then its ``.env``, then env.

    The process ``os.environ`` value belongs to the gateway's LAUNCH profile and is the
    wrong bot under the multiplexer, so it is the LAST resort. The token is never logged.
    When a scope is installed for a different home than the resolved one, the two do not
    belong together: warn once and prefer the profile's own file.
    """
    try:
        home: Optional[Path] = _active_home()
    except Exception as exc:
        redact.log_code(log, "TB-TOKEN", exc)
        home = None
    profile = _profile_name(home)
    scope_token, scope_home = _scope_token()
    mismatch = bool(scope_home) and home is not None and str(Path(scope_home)) != str(home)
    token = "" if (mismatch or not scope_token) else scope_token
    if not token and home is not None:
        token = _env_file_token(home)
    if mismatch:
        log.warning("telegram-bridge: token/profile mismatch (profile=%s)", profile or "?")
    if not token:
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    redact.register_secret(token)
    return token


def _scope_profile_name(home: Optional[Path] = None) -> str:
    """Profile id of the CURRENT TURN's scope — never the process-global launch profile.

    ``current_profile_name()`` is the scope-aware core resolver: under the multiplexer it honours
    the bound HERMES_HOME override and reports the routed profile, while ``get_active_profile_name``
    (the process-global launch profile) does not. Only when the core symbol is absent (older core)
    does the plugin's own home-derived ``_profile_name`` apply. This is the identity a reply is
    sent AS.
    """
    try:
        from hermes_cli.profiles import current_profile_name  # type: ignore[import-not-found]

        name = current_profile_name()
        if name:
            return name
    except Exception as exc:
        redact.log_code(log, "TB-PROFILE", exc)
    return _profile_name(home)


def _platform_member(name: str = "telegram"):
    """Core ``Platform`` member for *name* when importable, else the raw string.

    Core keys its adapter maps on the ``Platform`` enum (``gateway/config.py:217``); an
    older/absent core keeps the string so the lookup degrades rather than raising.
    """
    try:
        from gateway.config import Platform  # type: ignore[import-not-found]

        return Platform(name)
    except Exception:
        return name


def _profile_scoped_adapter(profile: str):
    """Live Telegram adapter for *profile* ONLY; ``None`` when that profile owns none.

    The runner comes from ``gateway.run._gateway_runner_ref()`` (the in-process gateway); the
    adapter is resolved through the profile-scoped core map
    (``GatewayAuthorizationMixin._authorization_adapter(platform, profile)``), falling back to
    ``_adapters_for_profile(profile)[platform]``. Both are fail-closed for a secondary profile: a
    profile with no adapter for the platform yields ``None`` and must NEVER borrow the default
    profile's bot (``gateway/authz_mixin.py::_adapters_for_profile`` — "replies, tool sends,
    marker-file notices out the wrong bot"). When the runner or either core symbol is absent
    (standalone process / older core) this returns ``None`` so the caller uses the profile-scoped
    one-shot sender instead — never a primary adapter belonging to another profile.
    """
    try:
        from gateway.run import _gateway_runner_ref  # type: ignore[import-not-found]

        runner = _gateway_runner_ref()
    except Exception as exc:
        redact.log_code(log, "TB-SEND-ADAPTER", exc)
        return None
    if runner is None:
        return None
    platform = _platform_member("telegram")
    try:
        resolve = getattr(runner, "_authorization_adapter", None)
        if callable(resolve):
            adapter = resolve(platform, profile)
            if adapter is not None:
                return adapter
    except Exception as exc:
        redact.log_code(log, "TB-SEND-ADAPTER", exc)
    try:
        adapters_for = getattr(runner, "_adapters_for_profile", None)
        if callable(adapters_for):
            scoped = adapters_for(profile)
            if not isinstance(scoped, dict):
                return None
            adapter = scoped.get(platform)
            if adapter is None and platform != "telegram":
                adapter = scoped.get("telegram")
            return adapter
    except Exception as exc:
        redact.log_code(log, "TB-SEND-ADAPTER", exc)
    return None


def _log_into_bot_chat(home: Path, text: str) -> None:
    """Spec B2: a plugin send failure is logged INTO the Bot Chat (transcript-only mirror)."""
    try:
        from gateway import mirror  # type: ignore[import-not-found]

        mirror_fn = getattr(mirror, "write_mirror", None) or getattr(mirror, "mirror_message", None)
        if not callable(mirror_fn):
            raise ImportError("gateway.mirror has no write_mirror or mirror_message")
    except Exception as exc:
        redact.log_code(log, "TB-MIRROR-IMPORT", exc, note=text)
        return
    try:
        mirror_fn(home=str(home), text=text)
    except Exception as exc:
        redact.log_code(log, "TB-MIRROR-WRITE", exc, note=text)


def _send_telegram(chat_id: str, text: str, silent: bool) -> dict:
    """Send ``text`` to the owner's Telegram chat with a presence-derived notification flag.

    The reply goes out through the ADAPTER OF THE PROFILE THE TURN BELONGS TO: the scope profile
    is resolved first (``_scope_profile_name``) and the adapter is picked from that profile's
    scoped map (``runner._authorization_adapter(platform, profile)``), never the process-global
    default profile's bot. A secondary profile with no adapter of its own falls through to the
    profile-scoped one-shot sender — never to a primary adapter belonging to another profile.

    ``metadata`` carries either ``disable_notification`` (silent) or ``notify=True`` (ring) — the
    adapter turns presence/``notify`` into the Bot API flag in "important" mode
    (``plugins/platforms/telegram/adapter.py:891-896``). Standalone (CLI-lane subprocess / older
    core): the one-shot sender (A16) cannot set the notify flag, so it is best-effort.

    ``on_stream_end`` runs on a worker thread (``agent/plugin_stream_hooks.py:52-74``),
    hence a fresh event loop per send.
    """
    metadata = {"disable_notification": True} if silent else {"notify": True}
    # Resolve the turn's profile in the CALLING context (the stream worker thread) so the
    # scope-aware resolver sees the routed profile, not the process-global launch profile.
    profile = _scope_profile_name()

    async def _go() -> dict:
        adapter = _profile_scoped_adapter(profile)
        if adapter is not None:
            res = await adapter.send(chat_id, text, metadata=metadata)
            return {"adapter": True, "message_id": getattr(res, "message_id", None)}
        token = _telegram_token()
        if not token:
            return {"error": "no live telegram adapter and no TELEGRAM_BOT_TOKEN"}
        from tools.send_message_senders import _send_telegram as _oneshot  # type: ignore[import-not-found]

        # The one-shot sender has no notification flag: silence/ring is best-effort here.
        redact.log_code(log, "TB-SEND-ONESHOT", silent_flag="true" if silent else "false")
        res = await _oneshot(token, chat_id, text)
        return {"adapter": False, **(res or {})}

    try:
        result = asyncio.run(_go())
    except Exception as exc:
        redact.log_code(log, "TB-SEND", exc)
        return {"error": redact.describe(exc)}
    if result.get("error"):
        redact.log_code(log, "TB-SEND", result["error"])
    return result


def _on_stream_end(
    *,
    turn_id: str = "",
    session_id: str = "",
    final_text: str = "",
    finished: bool = True,
    error: Optional[str] = None,
    surface: str = "",
    **_: Any,
) -> None:
    """Observer hook (``agent/stream_delivery.py:296``). Never raises into the stream worker."""
    try:
        if error:
            return
        if not (final_text or "").strip():
            return
        home = _active_home()
        owner = inbound.resolve_owner_chat_id()
        surfaces = presence.read_surfaces(presence.presence_path(home))
        log.warning("telegram-bridge on_stream_end: session=%s turn=%s chars=%d pid=%d",
                    session_id, turn_id, len(final_text or ""), os.getpid())
        result = outbound.mirror_reply(
            session_id=session_id,
            final_text=final_text,
            turn_id=turn_id,
            is_bot_chat_fn=lambda sid: botchat.is_bot_chat_session(sid, home),
            owner_chat_id=owner,
            send_fn=_send_telegram,
            surfaces=surfaces,
            now=time.time(),
            ledger=_LEDGER,
        )
        log.warning("telegram-bridge on_stream_end result: %s", {k: v for k, v in result.items() if k != "error"})
        if not result.get("sent") and result.get("reason") not in {
            "not-bot-chat", "empty", "duplicate", "no-owner-chat-id", "media-only",
        }:
            _log_into_bot_chat(home, f"[telegram-bridge] reply mirror failed: {result}")
    except Exception as exc:  # observer hooks must not raise (plugins.py docs)
        redact.log_code(log, "TB-STREAM", exc)


def _mirror_cli_lane_reply(home: Path, chat_id: Optional[str], result: dict,
                           delivery_id: Optional[str]) -> dict:
    """Deferred/CLI lane only: send the subprocess's reply back to Telegram directly.

    The live lane is untouched — its reply is mirrored by ``on_stream_end`` in-process.
    The CLI lane's subprocess has no stream hook, so its captured reply is sent here
    through ``outbound.mirror_cli_reply`` (same presence rule, same ledger, keyed on the
    Telegram delivery id). Never raises into the inbound decision.
    """
    try:
        if result.get("lane") != "cli":
            return {"sent": False, "reason": "not-cli-lane"}
        cli_result = result.get("result") or {}
        reply = (cli_result.get("reply_text") or "").strip()
        if not reply:
            return {"sent": False, "reason": "no-reply-text"}
        if not chat_id:
            return {"sent": False, "reason": "no-owner-chat-id"}
        if not delivery_id:
            # No deterministic idempotency key -> refuse to risk a double-post.
            log.warning("telegram-bridge: CLI-lane reply has no delivery id; not mirroring")
            return {"sent": False, "reason": "no-delivery-id"}
        surfaces = presence.read_surfaces(presence.presence_path(home))
        mirror = outbound.mirror_cli_reply(
            delivery_id=delivery_id,
            final_text=reply,
            owner_chat_id=chat_id,
            send_fn=_send_telegram,
            surfaces=surfaces,
            now=time.time(),
            ledger=_LEDGER,
        )
        if not mirror.get("sent") and mirror.get("reason") not in {"duplicate", "media-only"}:
            _log_into_bot_chat(home, f"[telegram-bridge] CLI-lane reply mirror not sent: {mirror}")
        return mirror
    except Exception as exc:  # never let the mirror break the inbound decision
        redact.log_code(log, "TB-CLI-MIRROR", exc)
        return {"sent": False, "reason": "mirror-error", "error": redact.describe(exc)}


def _chat_lock(chat_id: str) -> asyncio.Lock:
    lock = _CHAT_LOCKS.get(chat_id)
    if lock is None:
        lock = _CHAT_LOCKS[chat_id] = asyncio.Lock()
    return lock


def _deliver_owner_message(home: Path, event: Any, text: str) -> None:
    """Deliver one owner message into the Bot Chat with a typing indicator for the turn."""
    source = getattr(event, "source", None)
    chat_id = getattr(source, "chat_id", None)
    delivery_id = inbound.delivery_key(event)

    # Owner inbound: show "typing…" immediately and keep it alive for the whole delivery
    # (the deferred/CLI lane blocks on a `hermes chat` subprocess). Bounded to this call;
    # a typing failure is absorbed inside the indicator and never reaches the hook.
    indicator = typing_mod.TypingIndicator(
        chat_id, sender=typing_mod.bot_api_sender(_telegram_token())
    )
    indicator.start()
    try:
        result = deliver_mod.deliver_inbound(
            home, text, profile=_profile_name(home),
            delivery_id=delivery_id,
        )
        if result.get("error"):
            raise RuntimeError(result["error"])
        mirrored = _mirror_cli_lane_reply(home, chat_id, result, delivery_id)
        log.warning("telegram-bridge inbound delivered: lane=%s mirror=%s",
                    result.get("lane"), {k: v for k, v in (mirrored or {}).items() if k != "error"})
    finally:
        indicator.stop()


async def _on_pre_gateway_dispatch(*, event: Any = None, gateway: Any = None,
                                   session_store: Any = None, **_: Any) -> dict:
    """Route an owner DM into the Bot Chat and drop the Telegram event.

    Async because the deferred/CLI lane shells out to a Bot Chat turn; the live-owner
    mailbox path returns immediately. Invoked via ``ainvoke_hook``
    (``gateway/run_inbound.py:270``), so a coroutine is awaited on the gateway loop.
    Owner deliveries for one chat hold a per-chat lock for the whole delivery so two quick
    messages cannot start Bot Chat turns out of order.
    """
    if event is None:
        return {"action": "allow"}
    try:
        home = _active_home()
        owner = inbound.resolve_owner_chat_id()

        def _decide() -> dict:
            return inbound.decide(
                event, owner_chat_id=owner,
                deliver=lambda text: _deliver_owner_message(home, event, text),
                rate_limiter=_RATE_LIMITER, ledger=_INBOUND_LEDGER,
                # Telegram has no secure channel: a credential typed here is held back and the owner is told plainly.
                on_secret=lambda: _send_telegram(owner, inbound.SECRET_HELD_REPLY, silent=False),
            )

        if not inbound.is_owner_dm(event, owner):
            return await asyncio.to_thread(_decide)  # not owner: counted drop or allow
        async with _chat_lock(owner):
            return await asyncio.to_thread(_decide)
    except Exception as exc:
        redact.log_code(log, "TB-HOOK", exc)
        return {"action": "allow"}


def _self_check_line(profile: str) -> str:
    """One line naming which inputs are present; never prints a token or an id value."""
    try:
        home = _active_home()
    except Exception as exc:
        redact.log_code(log, "TB-HOOK", exc)
        home = None
    owner = inbound.resolve_owner_chat_id()
    token = _telegram_token()
    presence_ok = bool(home) and presence.presence_path(home).is_file()
    return (
        f"telegram-bridge self-check: profile={profile or '?'} "
        f"owner_id={'present' if owner else 'MISSING'} "
        f"token={'present' if token else 'MISSING'} "
        f"presence_file={'present' if presence_ok else 'MISSING'} "
        f"home={home if home else '?'}"
    )


def register(ctx) -> None:
    """Plugin entry point: register the two hooks (spec T1)."""
    ctx.register_hook("pre_gateway_dispatch", _on_pre_gateway_dispatch)
    ctx.register_hook("on_stream_end", _on_stream_end)
    # Visible at the gateway's default log level: proves the bridge is loaded for a profile
    # and which inputs are missing. Reports presence only, never a token or an id value.
    try:
        profile = _profile_name()
        log.warning("telegram-bridge registered (profile=%s)", profile or "?")
        log.warning("%s", _self_check_line(profile))
    except Exception as exc:  # diagnostics must never break loading
        redact.log_code(log, "TB-HOOK", exc)
