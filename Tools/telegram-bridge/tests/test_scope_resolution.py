"""Multiplex-safe resolution: the profile home and bot token come from the ACTIVE turn
scope, not the process-global active profile and not ``os.environ``.

Root cause pinned here: the bridge runs INSIDE a gateway that multiplexes profiles, so
``get_active_profile_name()`` returns the LAUNCH profile and ``os.environ`` holds the
launch bot's token; the CLI Bot Chat lane then spawns with no ``-p`` (wrong bot) and the
typing indicator talks to the wrong bot. The fix reads the context-local home override,
derives the profile id from it, and reads the token from the per-turn secret scope first.

Fakes only: no network, no gateway, no state.db.
"""

import conftest  # noqa: F401  (path + fake_hermes setup under unittest discovery)

import logging
from pathlib import Path

import deliver
import fake_hermes
from fakes import load_package

STATE = fake_hermes.STATE

DEFAULT_HOME = "/root"
PROFILE_HOME = DEFAULT_HOME + "/profiles/hermesbot"
PROFILE_NAME = "hermesbot"
SCOPE_TOKEN = "111111:hermesbot-scope-token-aaaaaaaa"
DEFAULT_TOKEN = "222222:default-process-token-bbbbbbbb"
FILE_TOKEN = "333333:hermesbot-file-token-cccccccc"


def _module():
    module = load_package()
    module.reset_state()
    return module


def _enter_profile(monkeypatch, module, home):
    """Point the ACTIVE turn scope at *home* and make the process globals disagree."""
    STATE.home = DEFAULT_HOME
    STATE.home_override = str(home)
    STATE.profile = "default"           # process-global: the WRONG profile
    STATE.profile_map = {str(home): PROFILE_NAME}
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", DEFAULT_TOKEN)  # process env: the WRONG bot


# --- (a) scope override wins over the process globals ------------------------------

def test_home_override_resolves_profile_and_scope_token(monkeypatch):
    module = _module()
    _enter_profile(monkeypatch, module, PROFILE_HOME)
    STATE.secrets = {"TELEGRAM_BOT_TOKEN": SCOPE_TOKEN}
    STATE.scope_home = PROFILE_HOME

    assert module._active_home() == Path(PROFILE_HOME)
    assert module._profile_name() == PROFILE_NAME
    assert module._profile_name(Path(PROFILE_HOME)) == PROFILE_NAME
    assert module._telegram_token() == SCOPE_TOKEN
    assert module._telegram_token() != DEFAULT_TOKEN


def test_deliver_passes_the_scope_profile_into_the_cli_lane(monkeypatch):
    """The registered hook routes the message with the SCOPE profile, not 'default'."""
    from fakes import FakeEvent, FakeSource

    module = _module()
    _enter_profile(monkeypatch, module, PROFILE_HOME)
    STATE.secrets = {"TELEGRAM_BOT_TOKEN": SCOPE_TOKEN}
    STATE.scope_home = PROFILE_HOME
    monkeypatch.setenv("HERMES_BOT_OWNER_TELEGRAM_ID", "555")

    captured = {}

    def fake_deliver(home, text, *, profile="", delivery_id=None):
        captured["profile"] = profile
        return {"lane": "live", "receipt": {}}

    class _NoopIndicator:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            pass

        def stop(self):
            pass

    monkeypatch.setattr(module.deliver_mod, "deliver_inbound", fake_deliver)
    monkeypatch.setattr(module.typing_mod, "TypingIndicator", _NoopIndicator)

    module._deliver_owner_message(
        Path(PROFILE_HOME), FakeEvent("hi", FakeSource(user_id="555", chat_id="555")), "hi"
    )
    assert captured["profile"] == PROFILE_NAME


# --- (b) no override -> the old process-global path --------------------------------

def test_no_override_falls_back_to_process_global(monkeypatch):
    module = _module()
    STATE.home = DEFAULT_HOME
    STATE.home_override = None
    STATE.profile = "default"
    STATE.profile_map = {}
    STATE.profile_for_home = None
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", DEFAULT_TOKEN)

    assert module._active_home() == Path(DEFAULT_HOME)
    assert module._profile_name() == "default"
    assert module._telegram_token() == DEFAULT_TOKEN


# --- (c) the argv that spawned the wrong bot ---------------------------------------

def test_named_profile_pins_the_dash_p_flag():
    """With a profile name the CLI lane gets ``-p <name>``; with '' it does not — this is
    why resolving 'default' spawned the default profile's bot."""
    named = deliver.build_cli_argv(PROFILE_NAME, "/tmp/q.txt", hermes_bin="/usr/bin/hermes")
    assert "-p" in named and named[named.index("-p") + 1] == PROFILE_NAME

    bare = deliver.build_cli_argv("", "/tmp/q.txt", hermes_bin="/usr/bin/hermes")
    assert "-p" not in bare
    assert bare[0] == "/usr/bin/hermes"


# --- token source order: scope -> profile .env -> os.environ ------------------------

def test_profile_env_file_used_when_scope_absent_and_beats_process_env(monkeypatch, tmp_path):
    module = _module()
    home = tmp_path / "profiles" / PROFILE_NAME
    home.mkdir(parents=True)
    (home / ".env").write_text(f"TELEGRAM_BOT_TOKEN={FILE_TOKEN}\n", encoding="utf-8")

    STATE.home = DEFAULT_HOME
    STATE.home_override = str(home)
    STATE.profile_map = {str(home): PROFILE_NAME}
    STATE.secrets = {}
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", DEFAULT_TOKEN)

    assert module._profile_name() == PROFILE_NAME
    assert module._telegram_token() == FILE_TOKEN
    assert module._telegram_token() != DEFAULT_TOKEN


def test_foreign_scope_home_warns_once_and_prefers_profile_file(monkeypatch, tmp_path, caplog):
    module = _module()
    home = tmp_path / "profiles" / PROFILE_NAME
    home.mkdir(parents=True)
    (home / ".env").write_text(f"TELEGRAM_BOT_TOKEN={FILE_TOKEN}\n", encoding="utf-8")

    STATE.home = DEFAULT_HOME
    STATE.home_override = str(home)
    STATE.profile_map = {str(home): PROFILE_NAME}
    STATE.secrets = {"TELEGRAM_BOT_TOKEN": DEFAULT_TOKEN}   # a DIFFERENT home's token
    STATE.scope_home = DEFAULT_HOME                          # foreign scope stamp
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", DEFAULT_TOKEN)

    with caplog.at_level(logging.WARNING):
        token = module._telegram_token()

    assert token == FILE_TOKEN
    assert token != DEFAULT_TOKEN
    lines = [r.getMessage() for r in caplog.records if "token/profile mismatch" in r.getMessage()]
    assert lines == [f"telegram-bridge: token/profile mismatch (profile={PROFILE_NAME})"]
    assert SCOPE_TOKEN not in caplog.text and DEFAULT_TOKEN not in caplog.text


def test_token_is_empty_when_no_source_can_supply_it(monkeypatch, tmp_path):
    module = _module()
    STATE.home = str(tmp_path)          # no .env here
    STATE.home_override = None
    STATE.secrets = {}
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert module._telegram_token() == ""
