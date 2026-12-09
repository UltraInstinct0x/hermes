"""The Grok Live relay: refusals, close codes, limits and the credential order, against fakes only.

Adapted from Hermes Conduit's notifier/tests/test_grok_live.py (MIT, see ../LICENSE.conduit). No test reaches xAI:
`_connect_xai` is replaced by a scripted upstream, and Hermes' modules are stand-ins.
"""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("hermes_bot_grok_live_api", ROOT / "dashboard" / "plugin_api.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


api = _load()


@pytest.fixture
def hermes(monkeypatch, tmp_path):
    """Hermes stand-ins: config, .env, the xAI resolver, the profile scope, the dashboard WS auth and a home whose
    auth.json starts absent (``state.home``)."""
    state = types.SimpleNamespace(config={}, env={}, credentials={"provider": "xai-oauth", "api_key": "oauth-token"},
                                  resolver_error=None, ws_auth=True, ws_allowed=True, scopes=[], resolved_in=[],
                                  home=tmp_path)

    def resolve():
        state.resolved_in.append(list(state.active))
        if state.resolver_error:
            raise state.resolver_error
        return state.credentials

    state.active = []

    @contextlib.contextmanager
    def scope(profile):
        state.scopes.append(profile)
        state.active.append(profile)
        try:
            yield
        finally:
            state.active.pop()

    hermes_cli = types.ModuleType("hermes_cli")
    hermes_cli.__path__ = []
    config = types.ModuleType("hermes_cli.config")
    config.load_config = lambda: state.config
    config.get_env_value = lambda key: state.env.get(key)
    profiles = types.ModuleType("hermes_cli.web_server_profiles")
    profiles._config_profile_scope = scope
    chat = types.ModuleType("hermes_cli.web_server_chat")
    chat._ws_auth_ok = lambda ws: state.ws_auth
    chat._ws_request_is_allowed = lambda ws: state.ws_allowed
    xai = types.ModuleType("hermes_cli.auth_xai")
    xai.resolve_xai_http_credentials = resolve
    constants = types.ModuleType("hermes_constants")
    constants.get_hermes_home = lambda: state.home
    for name, module in {"hermes_cli": hermes_cli, "hermes_cli.config": config,
                         "hermes_cli.web_server_profiles": profiles, "hermes_cli.web_server_chat": chat,
                         "hermes_cli.auth_xai": xai, "hermes_constants": constants}.items():
        monkeypatch.setitem(sys.modules, name, module)
    for name, limit in (("_start_limiter", api.GROK_LIVE_LIMIT), ("_status_limiter", api.GROK_LIVE_STATUS_LIMIT),
                        ("_auth_failure_limiter", api.GROK_LIVE_AUTH_FAILURE_LIMIT)):
        monkeypatch.setattr(api, name, api.SlidingLimiter(limit, api.GROK_LIVE_WINDOW_S, f"{name} full"))
    monkeypatch.setattr(api, "_open_relays", 0)
    return state


class FakeUpstream:
    """xAI's side: records what the app sent, replays scripted frames, then closes."""

    def __init__(self, frames=(), close_code=1000, close_reason="", hold=True):
        self.sent = []
        self.frames = list(frames)
        self.close_code = close_code
        self.close_reason = close_reason
        self.closed = False
        self.hold = hold
        self.release = asyncio.Event()

    async def send(self, frame):
        self.sent.append(frame)
        if frame == "finish":
            self.release.set()

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        for frame in self.frames:
            yield frame
        if self.hold:
            await self.release.wait()

    async def close(self):
        self.closed = True


@pytest.fixture
def xai(monkeypatch):
    state = types.SimpleNamespace(connects=[], upstream=FakeUpstream(), error=None)

    async def connect(url, headers):
        state.connects.append((url, headers))
        if state.error:
            raise state.error
        return state.upstream

    monkeypatch.setattr(api, "_connect_xai", connect)
    return state


class FakeSocket:
    """The app's side of the socket, shaped like Starlette's WebSocket as the route uses it."""

    def __init__(self, incoming=()):
        self.incoming = list(incoming)
        self.accepted = False
        self.sent = []
        self.close_code = None
        self.close_reason = None
        self.query_params = {}

    async def accept(self):
        self.accepted = True

    async def receive(self):
        if self.incoming:
            item = self.incoming.pop(0)
            if isinstance(item, float):
                await asyncio.sleep(item)
                return await self.receive()
            return item
        await asyncio.sleep(3600)

    async def send_text(self, text):
        self.sent.append(text)

    async def send_bytes(self, data):
        self.sent.append(data)

    async def close(self, code=1000, reason=""):
        if self.close_code is None:
            self.close_code, self.close_reason = code, reason


def text(frame):
    return {"type": "websocket.receive", "text": frame}


def run(ws):
    asyncio.run(asyncio.wait_for(api.grok_live_socket(ws), timeout=5))
    return ws


# --- Status -------------------------------------------------------------------------------------------------


def status():
    response = api.Response()
    return asyncio.run(api.get_status(response)), response


def test_status_reports_the_subscription_inside_the_launch_profile_scope(hermes):
    body, response = status()
    assert body == {"ok": True, "available": True, "auth": "subscription", "reason": None,
                    "model": "grok-voice-latest", "voice": "eve", "transport": "relay"}
    assert response.headers["Cache-Control"] == "no-store"
    # The resolver ran inside _config_profile_scope(None), on the worker thread.
    assert hermes.resolved_in == [[None]]


def test_status_reports_an_api_key_and_the_configured_voice(hermes):
    hermes.credentials = {"provider": "xai", "api_key": "key"}
    hermes.config = {"voice": {"grok_live": {"model": "grok-voice-2", "voice": "ara"}}}
    body, _ = status()
    assert (body["auth"], body["model"], body["voice"]) == ("api_key", "grok-voice-2", "ara")


def test_status_model_env_wins_and_bad_names_fall_back(hermes):
    hermes.env = {api.GROK_LIVE_MODEL_ENV_VAR: "grok-voice-env"}
    hermes.config = {"voice": {"grok_live": {"voice": "bad voice;rm"}}}
    body, _ = status()
    assert (body["model"], body["voice"]) == ("grok-voice-env", "eve")


def test_status_without_a_credential_says_how_to_sign_in(hermes):
    hermes.credentials = {"provider": "xai", "api_key": ""}
    body, _ = status()
    assert body["available"] is False and body["auth"] is None
    assert "hermes auth add xai-oauth" in body["reason"]


def test_a_failed_sign_in_is_never_swapped_for_the_billed_key(hermes):
    hermes.resolver_error = RuntimeError("refresh failed with secret detail")
    hermes.env = {"XAI_API_KEY": "billed"}
    body, _ = status()
    assert body["available"] is False
    assert body["reason"] == api.GROK_LIVE_SIGN_IN_FAILED
    assert "secret detail" not in body["reason"]


def write_auth(hermes, store):
    (hermes.home / "auth.json").write_text(json.dumps(store) if isinstance(store, dict) else store)


# What Hermes leaves after a refresh that failed for good: the tokens cleared, the provider kept with its error.
QUARANTINED = {"providers": {"xai-oauth": {"tokens": {}, "last_auth_error": {"code": "xai_refresh_failed"}}}}


@pytest.mark.parametrize("store", [
    QUARANTINED,
    {"credential_pool": {"xai-oauth": [{"id": "a", "access_token": "expired"}]}},
    "{not json",
], ids=["quarantined sign-in", "pool-only sign-in", "unreadable store"])
def test_a_sign_in_that_did_not_resolve_never_falls_back_to_the_billed_key(hermes, store):
    # Hermes' resolver swallows the OAuth failure and answers with XAI_API_KEY: the plugin must not take it.
    hermes.credentials = {"provider": "xai", "api_key": "billed"}
    write_auth(hermes, store)
    body, _ = status()
    assert (body["available"], body["auth"], body["reason"]) == (False, None, api.GROK_LIVE_SIGN_IN_FAILED)


def test_the_billed_key_is_used_once_the_sign_in_is_logged_out(hermes):
    # `hermes logout` deletes providers.xai-oauth and the pool rows; other providers stay.
    hermes.credentials = {"provider": "xai", "api_key": "billed"}
    write_auth(hermes, {"providers": {"openai-codex": {}}, "credential_pool": {"xai-oauth": []}})
    body, _ = status()
    assert (body["available"], body["auth"]) == (True, "api_key")


def test_a_working_sign_in_on_file_is_the_subscription(hermes):
    write_auth(hermes, {"providers": {"xai-oauth": {"tokens": {"access_token": "a", "refresh_token": "r"}}}})
    body, _ = status()
    assert (body["available"], body["auth"]) == (True, "subscription")


def test_an_unrecognized_resolver_answer_is_refused(hermes):
    hermes.credentials = ("tuple", "answer")
    body, _ = status()
    assert body["reason"] == api.GROK_LIVE_SIGN_IN_FAILED


def test_status_is_rate_limited(hermes, monkeypatch):
    monkeypatch.setattr(api, "_status_limiter", api.SlidingLimiter(1, 60, "too many"))
    status()
    with pytest.raises(api.HTTPException) as raised:
        status()
    assert raised.value.status_code == 429


def test_a_hermes_without_the_resolver_reads_the_env_key(hermes, monkeypatch):
    # None in sys.modules is how Python says "no such module", whatever an editable install could find.
    monkeypatch.setitem(sys.modules, "hermes_cli.auth_xai", None)
    monkeypatch.setitem(sys.modules, "tools.xai_http", None)
    hermes.env = {"XAI_API_KEY": "key"}
    body, _ = status()
    assert (body["available"], body["auth"]) == (True, "api_key")


# --- Socket refusals ----------------------------------------------------------------------------------------


def test_socket_refuses_without_dashboard_auth_with_4401(hermes, xai):
    hermes.ws_auth = False
    ws = run(FakeSocket())
    assert ws.accepted and ws.close_code == 4401
    assert xai.connects == []


def test_socket_refuses_a_disallowed_origin(hermes, xai):
    hermes.ws_allowed = False
    assert run(FakeSocket()).close_code == 4401


def test_refused_upgrades_past_the_cap_get_a_bare_refusal(hermes, xai, monkeypatch):
    hermes.ws_auth = False
    monkeypatch.setattr(api, "_auth_failure_limiter", api.SlidingLimiter(0, 60, "full"))
    ws = run(FakeSocket())
    assert not ws.accepted and ws.close_code == 4401


def test_socket_fails_closed_without_hermes_ws_auth(hermes, xai, monkeypatch):
    monkeypatch.setitem(sys.modules, "hermes_cli.web_server_chat", None)
    assert run(FakeSocket()).close_code == 4401


def test_socket_without_a_credential_closes_4503_and_says_why(hermes, xai):
    hermes.credentials = {"provider": "xai", "api_key": ""}
    ws = run(FakeSocket())
    assert ws.close_code == 4503
    assert "xai-oauth" in ws.close_reason and len(ws.close_reason.encode()) <= 123
    assert xai.connects == []


def test_socket_with_a_failed_sign_in_closes_4503(hermes, xai):
    hermes.resolver_error = RuntimeError("boom")
    assert run(FakeSocket()).close_code == 4503


def test_socket_with_a_sign_in_that_did_not_resolve_closes_4503_without_calling_xai(hermes, xai):
    hermes.credentials = {"provider": "xai", "api_key": "billed"}
    write_auth(hermes, QUARANTINED)
    ws = run(FakeSocket())
    assert ws.close_code == 4503 and ws.close_reason and api.GROK_LIVE_SIGN_IN_FAILED.startswith(ws.close_reason)
    assert xai.connects == []


def test_socket_starts_are_capped_with_4429(hermes, xai, monkeypatch):
    monkeypatch.setattr(api, "_start_limiter", api.SlidingLimiter(0, 60, "too many"))
    assert run(FakeSocket()).close_code == 4429


def test_open_relays_are_capped_with_4429(hermes, xai, monkeypatch):
    monkeypatch.setattr(api, "_open_relays", api.GROK_LIVE_MAX_OPEN)
    assert run(FakeSocket()).close_code == 4429


def test_setup_that_hangs_closes_as_retryable_4502(hermes, xai, monkeypatch):
    async def slow(fn, executor):
        await asyncio.sleep(10)

    monkeypatch.setattr(api, "_run_scoped", slow)
    monkeypatch.setattr(api, "GROK_LIVE_SETUP_TIMEOUT_S", 0.05)
    assert run(FakeSocket()).close_code == 4502


def test_a_host_failure_is_not_reported_as_a_missing_credential(hermes, xai, monkeypatch):
    def broken():
        raise KeyError("scope")

    monkeypatch.setattr(api, "_socket_setup", broken)
    ws = run(FakeSocket())
    assert ws.close_code == 4500 and "KeyError" in ws.close_reason


@pytest.mark.parametrize("http_status,code,words", [
    (401, 4400, "SuperGrok sign-in"), (403, 4400, "SuperGrok sign-in"), (429, 4429, "rate limiting"),
    (400, 4400, "refused the call"), (503, 4502, "unavailable"),
])
def test_xai_refusing_the_upgrade_maps_to_a_close(hermes, xai, http_status, code, words):
    xai.error = api.UpstreamRefused(http_status)
    ws = run(FakeSocket())
    assert ws.close_code == code and words in ws.close_reason


def test_a_refused_api_key_is_named(hermes, xai):
    hermes.credentials = {"provider": "xai", "api_key": "key"}
    xai.error = api.UpstreamRefused(401)
    assert "XAI_API_KEY" in run(FakeSocket()).close_reason


def test_unreachable_xai_never_echoes_the_error(hermes, xai):
    xai.error = OSError("dns for api.x.ai with Bearer oauth-token failed")
    ws = run(FakeSocket())
    assert ws.close_code == 4502 and ws.close_reason == "Could not reach xAI"


# --- Relaying -----------------------------------------------------------------------------------------------


def test_relays_both_ways_with_the_box_bearer_and_never_rewrites(hermes, xai):
    update = '{"type":"session.update","session":{"instructions":"x"}}'
    xai.upstream = FakeUpstream(frames=['{"type":"session.updated"}', b"\x00\x01"])
    ws = run(FakeSocket([text(update), text("finish")]))
    url, headers = xai.connects[0]
    assert url == "wss://api.x.ai/v1/realtime?model=grok-voice-latest"
    assert headers == {"Authorization": "Bearer oauth-token"}
    assert xai.upstream.sent == [update, "finish"]
    assert ws.sent == ['{"type":"session.updated"}', b"\x00\x01"]
    assert xai.upstream.closed
    # The bearer never reaches the app.
    assert not any("oauth-token" in str(frame) for frame in ws.sent)
    assert api._open_relays == 0


def test_xai_close_codes_are_forwarded_and_its_own_become_4400(hermes, xai):
    xai.upstream = FakeUpstream(close_code=1000, close_reason="bye", hold=False)
    ws = run(FakeSocket())
    assert (ws.close_code, ws.close_reason) == (1000, "bye")
    xai.upstream = FakeUpstream(close_code=4502, close_reason="xai says", hold=False)
    ws = run(FakeSocket())
    assert ws.close_code == 4400 and "4502" in ws.close_reason


def test_a_dropped_xai_connection_is_retryable(hermes, xai):
    xai.upstream = FakeUpstream(close_code=None, hold=False)
    ws = run(FakeSocket())
    assert ws.close_code == 4502


def test_oversized_frames_close_1009(hermes, xai):
    big = "x" * (api.GROK_LIVE_MAX_CLIENT_FRAME_BYTES + 1)
    ws = run(FakeSocket([text(big)]))
    assert ws.close_code == 1009
    assert xai.upstream.sent == []


def test_a_quiet_client_is_closed_1000(hermes, xai, monkeypatch):
    monkeypatch.setattr(api, "GROK_LIVE_IDLE_S", 0.05)
    ws = run(FakeSocket())
    assert (ws.close_code, ws.close_reason) == (1000, "Idle for too long")


def test_the_app_hanging_up_closes_xai_without_a_close_to_the_app(hermes, xai):
    ws = run(FakeSocket([{"type": "websocket.disconnect"}]))
    assert xai.upstream.closed and ws.close_code is None


def test_close_reason_is_clamped_to_a_control_frame():
    assert len(api.close_reason("é" * 200).encode("utf-8")) <= 123


def test_async_auth_checks_are_awaited(hermes, xai, monkeypatch):
    async def deny(ws):
        return False

    monkeypatch.setattr(sys.modules["hermes_cli.web_server_chat"], "_ws_auth_ok", deny)
    assert run(FakeSocket()).close_code == 4401
