"""Tiny recorded fakes for the Hermes core symbols the plugin imports lazily (spec R16).

``install()`` puts stand-in modules into ``sys.modules`` so the plugin runs with no
Hermes source tree and no network. All behaviour lives in the single ``STATE`` object:
tests set its fields and read its recorded calls; ``STATE.reset()`` restores defaults.
No MagicMock anywhere. Tokens here are obviously fake.
"""

from __future__ import annotations

import sys
import types

FAKE_TOKEN = "sk-test-0000"


class FakeReceipt:
    def __init__(self, message_id):
        self.message_id = message_id


class FakeAdapter:
    """Live Telegram adapter stand-in: records ``send`` calls under its ``name``."""

    def __init__(self, state, name="primary"):
        self._state = state
        self.name = name

    async def send(self, chat_id, text, metadata=None):
        self._state.adapter_sends.append(
            {"chat_id": chat_id, "text": text, "metadata": metadata, "adapter": self.name}
        )
        if self._state.adapter_error:
            raise RuntimeError(self._state.adapter_error)
        return FakeReceipt(len(self._state.adapter_sends))


class FakeState:
    def __init__(self):
        self.reset()

    def reset(self):
        self.home = "/fake/hermes/home"
        self.home_override: "str | None" = None
        self.profile = "fakeprofile"
        self.profile_map: dict = {}
        self.profile_for_home: "str | None" = None
        self.current_profile: "str | None" = None
        self.secrets: dict = {}
        self.scope_home: "str | None" = None
        self.live_owner = None
        self.live_deliveries = []
        self.adapter_present = True
        self.adapter_error = None
        self.adapter_lookup_error = None
        self.authorization_adapter_error = None
        self.adapters_by_profile: "dict | None" = None
        self.primary_adapter = FakeAdapter(self, "primary")
        self.secondary_adapter = FakeAdapter(self, "hermesbot")
        self.adapter_sends = []
        self.oneshot_sends = []
        self.mirror_writes = []
        self.mirror_error = None
        self.home_channel = None
        self.profile_error = None
        self.secret_error = None
        self.runner_present = True
        self.runner_lookup_error = None


STATE = FakeState()


def _module(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


def _get_hermes_home():
    return STATE.home


def _get_hermes_home_override():
    return STATE.home_override


def _profile_name_for_home(path):
    if STATE.profile_map:
        return STATE.profile_map.get(str(path))
    return STATE.profile_for_home


def _get_active_profile_name():
    if STATE.profile_error:
        raise RuntimeError(STATE.profile_error)
    return STATE.profile


def _current_profile_name(default=None):
    """Scope-aware resolver mirroring ``hermes_cli.profiles.current_profile_name``: the bound
    HERMES_HOME override's profile wins, else the process-global active profile."""
    if STATE.current_profile is not None:
        return STATE.current_profile
    if STATE.home_override and STATE.profile_map:
        name = STATE.profile_map.get(str(STATE.home_override))
        if name:
            return name
    return STATE.profile or default


class FakeRunner:
    """GatewayRunner stand-in exposing the profile-scoped adapter map (authz_mixin shape)."""

    def _authorization_adapter(self, platform, profile=None):
        if STATE.authorization_adapter_error:
            raise RuntimeError(STATE.authorization_adapter_error)
        if not STATE.adapter_present:
            return None
        if STATE.adapters_by_profile is not None:
            return STATE.adapters_by_profile.get(profile)
        return STATE.primary_adapter

    def _adapters_for_profile(self, profile=None):
        if STATE.authorization_adapter_error:
            raise RuntimeError(STATE.authorization_adapter_error)
        if not STATE.adapter_present:
            return {}
        if STATE.adapters_by_profile is not None:
            adapter = STATE.adapters_by_profile.get(profile)
            return {"telegram": adapter} if adapter is not None else {}
        return {"telegram": STATE.primary_adapter}


def _gateway_runner_ref():
    if STATE.adapter_lookup_error or STATE.runner_lookup_error:
        raise RuntimeError(STATE.adapter_lookup_error or STATE.runner_lookup_error)
    if not STATE.runner_present:
        return None
    return FakeRunner()


def _get_secret(name, default=""):
    if STATE.secret_error:
        raise RuntimeError(STATE.secret_error)
    return STATE.secrets.get(name, default)


def _current_secret_scope():
    if STATE.secret_error:
        raise RuntimeError(STATE.secret_error)
    return STATE.secrets if STATE.secrets else None


def _current_secret_scope_home():
    return STATE.scope_home


def _load_env_file(path):
    """Minimal real .env tokenizer stand-in: enough for the profile-file test."""
    from pathlib import Path

    env_path = Path(path)
    if not env_path.is_file():
        return {}
    values = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        values[key.strip().removeprefix("export").strip()] = value.strip().strip("'\"")
    return values


def _find_canonical_live_owner(home):
    return STATE.live_owner


def _deliver_to_live_owner(home, owner, message, *, delivery_id=None, author=None,
                           notification_category="result"):
    record = {"delivery_id": delivery_id, "message": message, "status": "queued"}
    STATE.live_deliveries.append(record)
    return record


def _live_adapter(platform):
    if STATE.adapter_lookup_error:
        raise RuntimeError(STATE.adapter_lookup_error)
    if not STATE.adapter_present:
        return None, None
    return object(), FakeAdapter(STATE)


async def _send_telegram(token, chat_id, message, media_files=None, thread_id=None,
                         disable_link_previews=False, force_document=False):
    STATE.oneshot_sends.append({"chat_id": chat_id, "text": message, "token": token})
    return {"success": True}


def _write_mirror(home=None, text=None):
    if STATE.mirror_error:
        raise RuntimeError(STATE.mirror_error)
    STATE.mirror_writes.append({"home": home, "text": text})


def _get_config_home_channel(platform):
    if STATE.home_channel is None:
        return None
    return types.SimpleNamespace(chat_id=STATE.home_channel)


class SessionDB:
    def __init__(self, db_path=None, read_only=False):
        self.db_path = db_path
        self.read_only = read_only

    def get_session_by_title(self, title):
        return None

    def get_compression_tip(self, session_id):
        return None

    def close(self):
        pass


def install():
    """Install the shim modules (idempotent)."""
    existing = sys.modules.get("hermes_constants")
    if existing is not None and hasattr(existing, "_FAKE"):
        return
    _module("hermes_constants", _FAKE=True, get_hermes_home=_get_hermes_home,
            get_hermes_home_override=_get_hermes_home_override,
            profile_name_for_home=_profile_name_for_home)
    _module("hermes_cli")
    _module("hermes_cli.profiles", get_active_profile_name=_get_active_profile_name,
            current_profile_name=_current_profile_name)
    _module("agent")
    _module("agent.secret_scope", get_secret=_get_secret,
            current_secret_scope=_current_secret_scope,
            current_secret_scope_home=_current_secret_scope_home,
            load_env_file=_load_env_file)
    _module("tools")
    _module("tools.bot_live_delivery", find_canonical_live_owner=_find_canonical_live_owner,
            deliver_to_live_owner=_deliver_to_live_owner)
    _module("tools.send_message_senders", _live_adapter=_live_adapter, _send_telegram=_send_telegram)
    _module("gateway")
    _module("gateway.run", _gateway_runner_ref=_gateway_runner_ref)
    _module("gateway.mirror", write_mirror=_write_mirror)
    _module("cron")
    _module("cron.scheduler_delivery", _get_config_home_channel=_get_config_home_channel)
    _module("hermes_state", SessionDB=SessionDB)
