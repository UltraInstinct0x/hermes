"""The plugin loaded and driven by Hermes itself: core's memory-provider loader finds the copy in a
profile's plugins/ folder, and MemoryManager runs its hooks. Throwaway home, fake server."""

import json
import shutil
from pathlib import Path

import httpx
import pytest

from testkit import PLUGIN_DIR, FakeMem0, settle

ROW = {"id": "00000000-0000-4000-8000-00000000e001", "memory": "User moved and now lives with their sister", "agent_id": "botB", "user_id": "goku",
       "created_at": "2026-12-01T09:00:00+00:00", "score": 0.7}


@pytest.fixture
def home(tmp_path, monkeypatch):
    plugins = tmp_path / "plugins" / "mem0-goku"
    shutil.copytree(PLUGIN_DIR, plugins, ignore=shutil.ignore_patterns("__pycache__", "test_*", "conftest.py", "testkit.py"))
    (tmp_path / "config.yaml").write_text("memory:\n  provider: mem0-goku\n")
    (tmp_path / "mem0.json").write_text(json.dumps({"user_id": "goku", "agent_id": "testbot"}))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _load():
    from plugins.memory import load_memory_provider

    provider = load_memory_provider("mem0-goku")
    assert provider is not None and provider.name == "mem0-goku"
    return provider


def _drive(home, provider, server):
    from agent.memory_manager import MemoryManager

    manager = MemoryManager()
    manager.add_provider(provider)
    manager.initialize_all("00000000-0000-4000-8000-00000000d001", platform="cli", hermes_home=str(home), agent_context="primary")
    provider._transport = httpx.MockTransport(server.handler)

    manager.on_turn_start(1, "where do I live")
    block = manager.prefetch_all("where do I live")
    assert "[recorded 2026-12-01 · botB] User moved and now lives with their sister" in block

    manager.sync_all("I moved to a new flat last week.", "Congratulations.")
    manager.on_memory_write("add", "user", "Prefers short answers", metadata={"write_origin": "tool"})
    settle(provider)
    adds = server.calls("POST", "/memories")
    assert len(adds) == 2
    assert {a["json"]["agent_id"] for a in adds} == {"testbot"}
    names = {t["name"] for t in provider.get_tool_schemas()}
    assert {"mem0_update", "mem0_delete", "mem0_search"} <= names
    return manager


def test_core_loader_and_memory_manager_drive_the_plugin(home, monkeypatch):
    monkeypatch.setenv("MEM0_API_KEY", "test-key")
    monkeypatch.setenv("MEM0_HOST", "https://mem0.example.invalid")
    provider = _load()
    assert provider.is_available()
    manager = _drive(home, provider, FakeMem0([ROW]))
    manager.shutdown_all() if hasattr(manager, "shutdown_all") else provider.shutdown()


def test_multiplexed_gateway_reads_the_profiles_own_scoped_secrets(home):
    from agent.secret_scope import (UnscopedSecretError, reset_multiplex_context, reset_secret_scope,
                                    set_multiplex_context, set_secret_scope)

    provider = _load()
    mux = set_multiplex_context(True)
    try:
        with pytest.raises(UnscopedSecretError):
            provider.is_available()  # no profile scope bound: fail closed, never another profile's key
        scope = set_secret_scope({"MEM0_API_KEY": "scoped-key", "MEM0_HOST": "https://mem0.example.invalid"},
                                 profile_home=str(home))
        try:
            assert provider.is_available()
            _drive(home, provider, FakeMem0([ROW]))
            assert provider._api_key == "scoped-key"
        finally:
            reset_secret_scope(scope)
    finally:
        reset_multiplex_context(mux)
        provider.shutdown()


def test_fleet_provisioning_can_load_the_file_as_a_bare_module(home, monkeypatch):
    """hermes-bot-fleet's verify_mem0 loads __init__.py without a package and calls _load_config()."""
    import importlib.util

    monkeypatch.setenv("MEM0_AGENT_ID", "ignored-because-mem0-json-wins")
    monkeypatch.chdir(home)
    spec = importlib.util.spec_from_file_location("bp_mem0_goku", home / "plugins" / "mem0-goku" / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module._load_config().get("agent_id") == "testbot"
