"""Send-path profile scoping (v0.2.2): a reply goes through the ADAPTER OF THE PROFILE THE TURN
BELONGS TO, never the process-global default profile's bot.

Root cause pinned here: ``_send_telegram`` used ``_live_adapter("telegram")``, whose implicit
``get_active_profile_name()`` returns the LAUNCH profile under the multiplexer; a secondary
profile's turn then posted from the default profile's bot. The fix resolves the profile from the
ACTIVE turn scope first and picks the adapter from that profile's scoped map
(``runner._authorization_adapter(platform, profile)``), failing closed to the profile-scoped
one-shot sender — never to another profile's adapter.

Fakes only: no network, no gateway, no state.db.
"""

import conftest  # noqa: F401  (path + fake_hermes setup under unittest discovery)

import sys

import fake_hermes
from fakes import load_package

STATE = fake_hermes.STATE

DEFAULT_HOME = "/root"
PROFILE_HOME = DEFAULT_HOME + "/profiles/hermesbot"
PROFILE_NAME = "hermesbot"
SCOPE_TOKEN = "111111:hermesbot-scope-token-aaaaaaaa"
DEFAULT_TOKEN = "222222:default-process-token-bbbbbbbb"


def _module():
    module = load_package()
    module.reset_state()
    return module


def _enter_hermesbot(monkeypatch):
    """Point the ACTIVE turn scope at hermesbot and make the process globals disagree."""
    STATE.home = DEFAULT_HOME
    STATE.home_override = PROFILE_HOME
    STATE.profile = "default"                       # process-global: the WRONG profile
    STATE.profile_map = {PROFILE_HOME: PROFILE_NAME}
    STATE.secrets = {"TELEGRAM_BOT_TOKEN": SCOPE_TOKEN}
    STATE.scope_home = PROFILE_HOME
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", DEFAULT_TOKEN)  # process env: the WRONG bot


def test_secondary_profile_sends_through_its_own_adapter_never_primary(monkeypatch):
    """(a) The scope reports hermesbot: the send goes through HER adapter, not the primary."""
    module = _module()
    _enter_hermesbot(monkeypatch)
    STATE.adapters_by_profile = {
        "default": STATE.primary_adapter, PROFILE_NAME: STATE.secondary_adapter,
    }

    result = module._send_telegram("555", "hello", True)

    assert result.get("adapter") is True
    assert [s["adapter"] for s in STATE.adapter_sends] == [PROFILE_NAME]
    assert "primary" not in [s["adapter"] for s in STATE.adapter_sends]
    assert STATE.oneshot_sends == []
    assert STATE.adapter_sends[0]["metadata"] == {"disable_notification": True}


def test_secondary_without_adapter_falls_to_oneshot_with_profile_token(monkeypatch):
    """(b) Non-default profile with no adapter of its own: one-shot, never the primary adapter."""
    module = _module()
    _enter_hermesbot(monkeypatch)
    # The default bot IS connected, but hermesbot owns no adapter: fail closed.
    STATE.adapters_by_profile = {"default": STATE.primary_adapter}

    result = module._send_telegram("555", "hello", False)

    assert result.get("adapter") is False
    assert STATE.adapter_sends == []                       # never the primary adapter
    assert len(STATE.oneshot_sends) == 1
    assert STATE.oneshot_sends[0]["token"] == SCOPE_TOKEN   # the profile's own token
    assert STATE.oneshot_sends[0]["token"] != DEFAULT_TOKEN


def test_default_profile_keeps_using_the_primary_adapter(monkeypatch):
    """(c) The default profile is unchanged: it still resolves to the primary adapter."""
    module = _module()
    STATE.home = DEFAULT_HOME
    STATE.home_override = None
    STATE.profile = "default"
    STATE.profile_map = {}
    STATE.adapters_by_profile = {"default": STATE.primary_adapter}
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", DEFAULT_TOKEN)

    result = module._send_telegram("555", "hello", True)

    assert result.get("adapter") is True
    assert [s["adapter"] for s in STATE.adapter_sends] == ["primary"]
    assert STATE.oneshot_sends == []


def test_missing_core_runner_degrades_to_oneshot_without_raising(monkeypatch):
    """(d) Older core with no ``gateway.run`` runner symbol: degrade to the one-shot path."""
    module = _module()
    _enter_hermesbot(monkeypatch)
    monkeypatch.setitem(sys.modules, "gateway.run", None)  # older core: symbol unavailable

    result = module._send_telegram("555", "hello", True)

    assert "error" not in result
    assert result.get("adapter") is False
    assert STATE.adapter_sends == []
    assert [s["token"] for s in STATE.oneshot_sends] == [SCOPE_TOKEN]


def test_runner_receives_the_scope_profile_not_the_process_global(monkeypatch):
    """The profile handed to the runner is the turn's, never ``get_active_profile_name()``."""
    module = _module()
    _enter_hermesbot(monkeypatch)
    seen = {}

    class _Recorder:
        def _authorization_adapter(self, platform, profile=None):
            seen["platform"] = platform
            seen["profile"] = profile
            return STATE.secondary_adapter

    import gateway.run as gateway_run  # the fake module installed by fake_hermes

    monkeypatch.setattr(gateway_run, "_gateway_runner_ref", lambda: _Recorder())

    result = module._send_telegram("555", "hello", True)

    assert seen["profile"] == PROFILE_NAME           # the SCOPE profile, not 'default'
    assert seen["profile"] != STATE.profile          # and not the process-global launch profile
    assert result.get("adapter") is True
