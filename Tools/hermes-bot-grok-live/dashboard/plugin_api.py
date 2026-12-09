"""Grok Live: the app's realtime voice socket, relayed to xAI with this box's sign-in.

Ported from Hermes Conduit's `notifier/dashboard/api/grok_live.py` (MIT, Copyright (c) 2026 Hermes Conduit
contributors; the license is in ../LICENSE.conduit and the repository's NOTICE.md). What changed: one profile (the
one `hermes serve` started with), no Conduit proxy or profile parameter, and the limiter inlined.

The socket below opens `wss://api.x.ai/v1/realtime` with this box's xAI credential and relays frames both ways
without reading or changing them; only the Authorization header is added. The credential is the box's SuperGrok
sign-in (`hermes auth add xai-oauth`) or, without one, XAI_API_KEY: the order Hermes' own xAI endpoints use. Neither
is ever sent to the app or logged. The app owns the conversation (session.update, tools, audio).

A relay rather than a token for the phone: a SuperGrok bearer is proven on the realtime socket, while minting a
phone token from one is not.

Routes, mounted by `hermes serve` under /api/plugins/hermes-bot-grok-live/:
  GET  status  -> {ok, available, reason, auth, model, voice, transport}
  WS   socket  -> xAI realtime events, relayed (close codes in README.md)
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import re
import threading
import time
import urllib.parse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Deque, Dict, Optional, Tuple

from fastapi import APIRouter, HTTPException, Response, WebSocket

logger = logging.getLogger("hermes_bot_grok_live")
router = APIRouter()

GROK_LIVE_URL = "wss://api.x.ai/v1/realtime"
GROK_LIVE_DEFAULT_MODEL = "grok-voice-latest"
GROK_LIVE_DEFAULT_VOICE = "eve"
GROK_LIVE_MODEL_ENV_VAR = "HERMES_BOT_GROK_LIVE_MODEL"
GROK_LIVE_CONNECT_TIMEOUT_S = 15.0
# The app sends audio throughout the call (silence while muted); release a quiet client's slot.
GROK_LIVE_IDLE_S = 60.0
# A call connects once (plus a retry or two); cap a looping client.
GROK_LIVE_LIMIT = 10
GROK_LIVE_WINDOW_S = 60.0
# Open relays at once on this box. A call holds one; a reconnect briefly overlaps the socket it replaces.
GROK_LIVE_MAX_OPEN = 3
GROK_LIVE_STATUS_LIMIT = 30
# Refused upgrades on the whole box: past this they're turned away before the handshake (a bare 403).
GROK_LIVE_AUTH_FAILURE_LIMIT = 30
# The app's frames are 100 ms audio chunks and a session.update carrying the instructions; xAI's carry audio.
GROK_LIVE_MAX_CLIENT_FRAME_BYTES = 256 * 1024
GROK_LIVE_MAX_SERVER_FRAME_BYTES = 16 * 1024 * 1024
# Close reasons travel in a control frame: at most 123 bytes.
_CLOSE_REASON_MAX_BYTES = 120
_GROK_LIVE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

# Close codes the app reads. 4xxx won't change on retry, except 4502 (xAI unreachable or dropped mid-call).
GROK_CLOSE_UNAUTHORIZED = 4401
GROK_CLOSE_NO_CREDENTIAL = 4503
GROK_CLOSE_REFUSED = 4400
GROK_CLOSE_RATE_LIMITED = 4429
GROK_CLOSE_UNREACHABLE = 4502
GROK_CLOSE_FAILED = 4500

# Bounds the box's work before a call connects (a SuperGrok refresh is a network call). It can't interrupt a
# Hermes call already on a worker, so status has its own pool: a stuck refresh never blocks the readiness check.
GROK_LIVE_SETUP_TIMEOUT_S = GROK_LIVE_CONNECT_TIMEOUT_S + 10

GROK_LIVE_NO_CREDENTIAL = ("Grok Live needs xAI on the Hermes box: sign in with SuperGrok "
                           "(`hermes auth add xai-oauth`) or set XAI_API_KEY.")
GROK_LIVE_SIGN_IN_FAILED = ("The Hermes box couldn't read its xAI sign-in; try again, or sign in "
                            "again with `hermes auth add xai-oauth`.")


class TokenError(Exception):
    """A refusal before any xAI contact; ``status`` is the HTTP status it means."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class SlidingLimiter:
    """At most ``limit`` acquisitions per ``window_s`` (Conduit's _MintLimiter, one bucket)."""

    def __init__(self, limit: int, window_s: float, message: str, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.window_s = window_s
        self.message = message
        self.clock = clock
        self._times: Deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        now = self.clock()
        with self._lock:
            while self._times and now - self._times[0] >= self.window_s:
                self._times.popleft()
            if len(self._times) >= self.limit:
                raise TokenError(429, self.message)
            self._times.append(now)


_setup_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="grok-live")
_status_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="grok-live-status")
_start_limiter = SlidingLimiter(GROK_LIVE_LIMIT, GROK_LIVE_WINDOW_S, "Too many Grok Live connections; try again shortly")
_status_limiter = SlidingLimiter(GROK_LIVE_STATUS_LIMIT, GROK_LIVE_WINDOW_S,
                                 "Too many Grok Live status checks; try again shortly")
_auth_failure_limiter = SlidingLimiter(GROK_LIVE_AUTH_FAILURE_LIMIT, GROK_LIVE_WINDOW_S,
                                       "Too many refused Grok Live connections")
# Open relays. Only touched on the event loop, so no lock.
_open_relays = 0


# --- Hermes seams -----------------------------------------------------------------------------------------------


def _scope():
    """The launch profile's home and secret scope (``_config_profile_scope(None)``), as Hermes' own routes use.

    Entered inside the worker thread: the request's scope doesn't follow ``run_in_executor``, and without it
    the xAI resolver's pool read fails quietly and would look like a missing sign-in.
    """
    try:
        from hermes_cli.web_server_profiles import _config_profile_scope
    except ImportError as exc:
        if exc.name not in ("hermes_cli", "hermes_cli.web_server_profiles"):
            raise
        return contextlib.nullcontext()
    return _config_profile_scope(None)


async def _run_scoped(fn: Callable[[], Any], executor: ThreadPoolExecutor) -> Any:
    def scoped() -> Any:
        with _scope():
            return fn()

    return await asyncio.get_running_loop().run_in_executor(executor, scoped)


def _env_value(name: str) -> str:
    try:
        from hermes_cli.config import get_env_value
    except ImportError:
        return ""
    try:
        return str(get_env_value(name) or "").strip()
    except Exception as exc:  # noqa: BLE001 - a broken .env read is logged by type only
        logger.warning("Grok Live could not read %s: %s", name, type(exc).__name__)
        return ""


def _settings() -> Dict[str, Any]:
    """The launch profile's ``voice.grok_live`` block, or {}."""
    try:
        from hermes_cli.config import load_config
        config = load_config()
    except ImportError:
        return {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Grok Live could not read the Hermes config: %s", type(exc).__name__)
        return {}
    voice = config.get("voice") if isinstance(config, dict) else None
    live = voice.get("grok_live") if isinstance(voice, dict) else None
    return live if isinstance(live, dict) else {}


def _name(value: Any, fallback: str) -> str:
    text = str(value or "").strip()
    return text if _GROK_LIVE_NAME.fullmatch(text) else fallback


def model_and_voice(live: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    live = _settings() if live is None else live
    model = _name(_env_value(GROK_LIVE_MODEL_ENV_VAR) or live.get("model"), GROK_LIVE_DEFAULT_MODEL)
    return model, _name(live.get("voice"), GROK_LIVE_DEFAULT_VOICE)


def _absent(exc: ImportError, *names: str) -> None:
    """Only a Hermes without the module falls back; a broken import inside it is a failed sign-in."""
    if exc.name not in names:
        logger.warning("Grok Live could not load the xAI sign-in: %s", type(exc).__name__)
        raise TokenError(503, GROK_LIVE_SIGN_IN_FAILED)


def _xai_resolver() -> Optional[Callable[[], Any]]:
    """Hermes' published xAI resolver (``hermes_cli.auth_xai``, ``tools.xai_http`` before), else None."""
    try:
        from hermes_cli.auth_xai import resolve_xai_http_credentials
        return resolve_xai_http_credentials
    except ImportError as exc:
        _absent(exc, "hermes_cli", "hermes_cli.auth_xai")
    try:
        from tools.xai_http import resolve_xai_http_credentials
        return resolve_xai_http_credentials
    except ImportError as exc:
        _absent(exc, "tools", "tools.xai_http")
    return None


def _xai_sign_in_on_file() -> bool:
    """Whether this profile holds an xAI sign-in, working or not; an unreadable store counts as one.

    Reads ``auth.json`` as Hermes' ``has_xai_credentials`` does. A refresh that fails for good clears the tokens but
    keeps ``providers.xai-oauth`` (with ``last_auth_error``); only ``hermes logout`` removes it and the pool rows.
    """
    try:
        from hermes_constants import get_hermes_home
        path = get_hermes_home() / "auth.json"
        if not path.exists():
            return False
        store = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001 - the type only
        logger.warning("Grok Live could not read the xAI sign-in store: %s", type(exc).__name__)
        return True
    providers = store.get("providers") if isinstance(store, dict) else None
    pool = store.get("credential_pool") if isinstance(store, dict) else None
    return ((isinstance(providers, dict) and "xai-oauth" in providers)
            or (isinstance(pool, dict) and bool(pool.get("xai-oauth"))))


def credentials() -> Tuple[str, str]:
    """(bearer, "subscription" | "api_key"); TokenError(503) when there is none.

    The resolver already falls back to XAI_API_KEY itself, and it does so quietly when a SuperGrok sign-in can't
    refresh (its OAuth branch swallows the failure). So an API key is taken only from a box with no xAI sign-in on
    file; with one, a key answer means the sign-in failed, and that is a refusal, never per-token billing.
    """
    token, auth = "", ""
    resolve = _xai_resolver()
    if resolve is None:
        token, auth = _env_value("XAI_API_KEY"), "api_key"
    else:
        try:
            resolved = resolve()
        except Exception as exc:  # noqa: BLE001 - the type only: the text could carry detail
            logger.warning("Grok Live could not read the xAI sign-in: %s", type(exc).__name__)
            raise TokenError(503, GROK_LIVE_SIGN_IN_FAILED)
        if resolved is not None and not isinstance(resolved, dict):
            # A resolver this plugin doesn't understand: refusing beats guessing past a sign-in to the billed key.
            logger.warning("Grok Live does not recognize the xAI sign-in (%s)", type(resolved).__name__)
            raise TokenError(503, GROK_LIVE_SIGN_IN_FAILED)
        if isinstance(resolved, dict):
            token = str(resolved.get("api_key") or "").strip()
            auth = "subscription" if resolved.get("provider") == "xai-oauth" else "api_key"
        if auth != "subscription" and _xai_sign_in_on_file():
            logger.warning("Grok Live: the xAI sign-in on this box did not resolve; the billed key is not used")
            raise TokenError(503, GROK_LIVE_SIGN_IN_FAILED)
    if not token or any(c in token for c in "\r\n"):
        raise TokenError(503, GROK_LIVE_NO_CREDENTIAL)
    return token, auth


# --- Status -----------------------------------------------------------------------------------------------------


def status() -> Dict[str, Any]:
    """Credential readiness only; whether xAI takes it is learnt when a call connects.

    ``voice`` is the configured voice the app puts in its session.update; the relay never sets one.
    """
    _status_limiter.acquire()
    model, voice = model_and_voice()
    answer: Dict[str, Any] = {"model": model, "voice": voice, "transport": "relay"}
    try:
        _, auth = credentials()
    except TokenError as exc:
        return {**answer, "available": False, "auth": None, "reason": str(exc)}
    return {**answer, "available": True, "auth": auth, "reason": None}


@router.get("/status")
async def get_status(response: Response) -> Dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    no_store = {"Cache-Control": "no-store"}
    try:
        return {"ok": True, **(await asyncio.wait_for(_run_scoped(status, _status_executor),
                                                       timeout=GROK_LIVE_SETUP_TIMEOUT_S))}
    except asyncio.TimeoutError:
        logger.warning("Grok Live status timed out")
        raise HTTPException(status_code=504, detail="Grok Live status timed out", headers=no_store)
    except TokenError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc), headers=no_store)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Grok Live status failed: %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail=f"Grok Live status failed on the box ({type(exc).__name__})",
                            headers=no_store)


# --- Socket -----------------------------------------------------------------------------------------------------


def close_reason(text: str) -> str:
    data = text.encode("utf-8", "replace")[:_CLOSE_REASON_MAX_BYTES]
    return data.decode("utf-8", "ignore")


async def _ws_authorized(ws: WebSocket) -> bool:
    """The dashboard's own WebSocket auth, the pair every core socket and the bundled kanban plugin run.

    Plugin routes inherit the dashboard's HTTP auth middleware, but WebSocket upgrades skip it, so the socket
    checks for itself (`?token=` from the BFF, or a dashboard `?ticket=`). Fails closed when this Hermes has
    no such check.
    """
    try:
        from hermes_cli.web_server_chat import _ws_auth_ok, _ws_request_is_allowed
    except ImportError:
        logger.warning("Grok Live socket refused: this Hermes has no dashboard WebSocket auth")
        return False
    try:
        for check in (_ws_auth_ok, _ws_request_is_allowed):
            result = check(ws)
            # An async check would otherwise be a coroutine, which is truthy.
            if inspect.isawaitable(result):
                result = await result
            if not result:
                return False
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Grok Live socket auth check failed: %s", type(exc).__name__)
        return False


class UpstreamRefused(Exception):
    """xAI answered the WebSocket upgrade with an HTTP error; ``status`` is its HTTP status."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status = status_code


async def _connect_xai(url: str, headers: Dict[str, str]) -> Any:
    """Opens the realtime socket to xAI with the `websockets` package Hermes ships."""
    try:
        from websockets.asyncio.client import connect
        kwargs: Dict[str, Any] = {"additional_headers": headers}
    except ImportError:  # websockets < 13
        from websockets import connect  # type: ignore[no-redef]
        kwargs = {"extra_headers": headers}
    try:
        from websockets.exceptions import InvalidStatus
    except ImportError:
        InvalidStatus = None  # type: ignore[assignment]
    try:
        from websockets.exceptions import InvalidStatusCode
    except ImportError:
        InvalidStatusCode = None  # type: ignore[assignment]
    try:
        return await connect(url, max_size=GROK_LIVE_MAX_SERVER_FRAME_BYTES,
                             open_timeout=GROK_LIVE_CONNECT_TIMEOUT_S, **kwargs)
    except Exception as exc:
        if InvalidStatus is not None and isinstance(exc, InvalidStatus):
            raise UpstreamRefused(int(getattr(exc.response, "status_code", 0) or 0))
        if InvalidStatusCode is not None and isinstance(exc, InvalidStatusCode):
            raise UpstreamRefused(int(getattr(exc, "status_code", 0) or 0))
        raise


def refusal(status_code: int, auth: str) -> Tuple[int, str]:
    if status_code in (401, 403):
        who = "the SuperGrok sign-in" if auth == "subscription" else "XAI_API_KEY"
        return GROK_CLOSE_REFUSED, f"xAI refused {who} (HTTP {status_code})"
    if status_code == 429:
        return GROK_CLOSE_RATE_LIMITED, "xAI is rate limiting voice (HTTP 429)"
    if 400 <= status_code < 500:
        return GROK_CLOSE_REFUSED, f"xAI refused the call (HTTP {status_code})"
    return GROK_CLOSE_UNREACHABLE, f"xAI voice is unavailable (HTTP {status_code or 'error'})"


def forwardable_close(code: Optional[int], reason: str) -> Tuple[int, str]:
    """xAI's close as one the app can be sent.

    Standard codes pass through (bar 1005/1006/1015, which can't go on the wire). xAI's own 3000-4999 codes
    become the plugin's refusal, so the plugin's codes (4401, 4503, 4502...) always mean what the plugin says.
    """
    if code is not None and 3000 <= code <= 4999:
        return GROK_CLOSE_REFUSED, f"xAI closed the call ({code}): {reason}" if reason else f"xAI closed the call ({code})"
    if code is None or code in (1005, 1006, 1015) or not 1000 <= code <= 1014:
        return GROK_CLOSE_UNREACHABLE, "The connection to xAI was lost"
    return code, reason


def _socket_setup() -> Tuple[str, str, str]:
    """(bearer, auth, model) for one relay connection, inside the launch profile's scope."""
    _start_limiter.acquire()
    token, auth = credentials()
    return token, auth, model_and_voice()[0]


@router.websocket("/socket")
async def grok_live_socket(ws: WebSocket) -> None:
    global _open_relays
    authorized = await _ws_authorized(ws)
    if not authorized:
        try:
            _auth_failure_limiter.acquire()
        except TokenError:
            await ws.close(code=GROK_CLOSE_UNAUTHORIZED)
            return
    # Accepted before refusing: a close before the accept reaches the app as a bare HTTP 403, and every
    # refusal below should say why.
    await ws.accept()

    async def refuse(code: int, reason: str) -> None:
        with contextlib.suppress(Exception):
            await ws.close(code=code, reason=close_reason(reason))

    if not authorized:
        await refuse(GROK_CLOSE_UNAUTHORIZED, "Dashboard sign-in required")
        return
    try:
        token, auth, model = await asyncio.wait_for(_run_scoped(_socket_setup, _setup_executor),
                                                    timeout=GROK_LIVE_SETUP_TIMEOUT_S)
    except asyncio.TimeoutError:
        logger.warning("Grok Live socket setup timed out")
        await refuse(GROK_CLOSE_UNREACHABLE, "The Hermes box timed out reading its xAI sign-in")
        return
    except TokenError as exc:
        if exc.status == 429:
            code = GROK_CLOSE_RATE_LIMITED
        elif str(exc) in (GROK_LIVE_NO_CREDENTIAL, GROK_LIVE_SIGN_IN_FAILED):
            code = GROK_CLOSE_NO_CREDENTIAL
        else:
            code = GROK_CLOSE_FAILED
        logger.warning("Grok Live socket refused: %s", exc)
        await refuse(code, str(exc))
        return
    except Exception as exc:  # noqa: BLE001 - the type only: the text could quote the credential
        logger.warning("Grok Live socket setup failed: %s", type(exc).__name__)
        await refuse(GROK_CLOSE_FAILED, f"Grok Live failed on the box ({type(exc).__name__})")
        return

    if _open_relays >= GROK_LIVE_MAX_OPEN:
        await refuse(GROK_CLOSE_RATE_LIMITED, "Too many Grok Live calls are open on this box")
        return
    _open_relays += 1
    try:
        await _relay(ws, refuse, token, auth, model)
    finally:
        _open_relays = max(0, _open_relays - 1)


async def _relay(ws: WebSocket, refuse: Callable[[int, str], Any], token: str, auth: str, model: str) -> None:
    """One call's relay, from connecting to xAI to forwarding its close. The bearer lives only in this call's
    upgrade headers; it is never stored or logged."""
    url = f"{GROK_LIVE_URL}?{urllib.parse.urlencode({'model': model})}"
    try:
        upstream = await _connect_xai(url, {"Authorization": f"Bearer {token}"})
    except UpstreamRefused as exc:
        logger.warning("xAI refused the Grok Live socket: HTTP %s", exc.status)
        await refuse(*refusal(exc.status, auth))
        return
    except Exception as exc:  # noqa: BLE001 - the type only: the text could quote the request
        logger.warning("Grok Live could not reach xAI: %s", type(exc).__name__)
        await refuse(GROK_CLOSE_UNREACHABLE, "Could not reach xAI")
        return

    async def client_to_xai() -> None:
        while True:
            message = await asyncio.wait_for(ws.receive(), timeout=GROK_LIVE_IDLE_S)
            if message.get("type") == "websocket.disconnect":
                return
            text, data = message.get("text"), message.get("bytes")
            size = len(text.encode("utf-8")) if text is not None else len(data or b"")
            if size > GROK_LIVE_MAX_CLIENT_FRAME_BYTES:
                raise ValueError("frame too large")
            if text is not None:
                await upstream.send(text)
            elif data is not None:
                await upstream.send(data)

    async def xai_to_client() -> None:
        async for frame in upstream:
            if isinstance(frame, str):
                await ws.send_text(frame)
            else:
                await ws.send_bytes(bytes(frame))

    try:
        from websockets.exceptions import ConnectionClosed
    except ImportError:
        ConnectionClosed = ()  # type: ignore[assignment,misc]

    outbound = asyncio.create_task(client_to_xai())
    inbound = asyncio.create_task(xai_to_client())
    try:
        done, _ = await asyncio.wait({outbound, inbound}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        # Also on cancellation (shutdown): the tasks and the credentialed upstream never outlive the handler.
        for task in (outbound, inbound):
            task.cancel()
        with contextlib.suppress(Exception):
            await upstream.close()
        await asyncio.gather(outbound, inbound, return_exceptions=True)
    outbound_failure = None if outbound.cancelled() else outbound.exception()
    inbound_failure = None if inbound.cancelled() else inbound.exception()
    upstream_gone = bool(ConnectionClosed) and isinstance(outbound_failure, ConnectionClosed)
    if outbound in done and not upstream_gone:
        if isinstance(outbound_failure, ValueError):
            await refuse(1009, "Frame too large")
        elif isinstance(outbound_failure, asyncio.TimeoutError):
            await refuse(1000, "Idle for too long")
        # Otherwise the app hung up (or its socket broke): nothing to tell it.
        return
    # xAI ended the call, seen by either side of the relay.
    if inbound_failure is not None and not (ConnectionClosed and isinstance(inbound_failure, ConnectionClosed)):
        logger.warning("Grok Live relay from xAI failed: %s", type(inbound_failure).__name__)
    code = getattr(upstream, "close_code", None)
    reason = str(getattr(upstream, "close_reason", "") or "")
    logger.info("xAI closed the Grok Live socket: code=%s", code)
    await refuse(*forwardable_close(code, reason))
