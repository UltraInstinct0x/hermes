"""Against the Hermes Agent source (HERMES_SOURCE), in a throwaway HERMES_HOME: the plugin manager loads the
plugin and registers both tools, a delegated child is refused through the real dispatcher, and the dashboard
discovery finds the routes and lets them mount once the plugin is in plugins.enabled, and an outcome reaches the
gateway's plugin-turn host through core's own ``inject_message`` (its permission and routing), never a real gateway."""
from __future__ import annotations

import json
import shutil

import pytest
from harness import HOME, PLUGIN_DIR, SOURCE, snapshot

PREFIX = "/api/plugins/hermes-bot-phone"
CONFIG = "plugins:\n  enabled: [hermes-bot-phone]\n{grant}security:\n  allow_lazy_installs: false\n"
GRANT = "  entries:\n    hermes-bot-phone:\n      allow_gateway_injection: true\n"


@pytest.fixture(scope="module")
def hermes():
    if SOURCE is None:
        pytest.skip("set HERMES_SOURCE to a Hermes Agent checkout")
    target = HOME / "plugins" / "hermes-bot-phone"
    if not target.exists():
        shutil.copytree(PLUGIN_DIR, target, ignore=shutil.ignore_patterns("tests", "__pycache__", ".pytest_cache"))
    (HOME / "config.yaml").write_text(CONFIG.format(grant=GRANT))
    from hermes_cli import plugins

    plugins.discover_plugins(force=True)
    return plugins


def test_tools_register_and_answer(hermes):
    from tools.registry import registry

    for name in ("neo_calendar", "neo_phone"):
        assert registry.get_entry(name) is not None, f"{name} wasn't registered"
    answer = json.loads(registry.dispatch("neo_calendar", {"action": "overview"}, session_id="main-1"))
    assert answer["error"] == "nothing_shared"


def test_a_delegated_child_is_refused(hermes):
    from tools.registry import registry

    hermes.invoke_hook("subagent_start", parent_session_id="main-1", child_session_id="child-1", child_goal="x")
    refused = json.loads(registry.dispatch("neo_phone", {"action": "alarms"}, session_id="child-1"))
    assert refused["error"] == "subagent"
    from agent.delegation_context import delegated_child_context

    with delegated_child_context("child-2"):
        assert json.loads(registry.dispatch("neo_calendar", {"action": "overview"}, session_id="main-1"))["error"] == "subagent"
    hermes.invoke_hook("subagent_stop", parent_session_id="main-1", child_session_id="child-1", child_status="completed")
    assert json.loads(registry.dispatch("neo_phone", {"action": "alarms"}, session_id="child-1")).get("error") != "subagent"


def test_dashboard_routes_are_discovered_and_mount(hermes):
    from hermes_cli.web_server_dashboard import _discover_dashboard_plugins, _plugin_api_mount_skip_reason

    found = [p for p in _discover_dashboard_plugins() if p["name"] == "hermes-bot-phone"]
    assert found and found[0]["source"] == "user" and found[0]["_api_file"] == "plugin_api.py"
    assert _plugin_api_mount_skip_reason(found[0], {"hermes-bot-phone"}, set()) is None
    assert _plugin_api_mount_skip_reason(found[0], set(), set()) == "not in plugins.enabled"
    import importlib.util

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    spec = importlib.util.spec_from_file_location("hermes_bot_phone_mounted", f"{found[0]['_dir']}/plugin_api.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    app = FastAPI()
    app.include_router(module.router, prefix=PREFIX)
    client = TestClient(app)
    assert client.post(f"{PREFIX}/sync", json=snapshot()).json() == {"ok": True, "changes": []}
    # The route and the tools share the store in the Hermes root.
    from tools.registry import registry

    events = json.loads(registry.dispatch("neo_calendar", {"action": "overview"}, session_id="main-1"))
    assert events["ok"] is True and events["devices"][0]["name"] == "Test iPhone"
    assert (HOME / "hermes-bot-phone" / "phone.sqlite3").exists()


class Gateway:
    """Stands in for the live gateway's plugin-turn host (``gateway/run_plugin_injection.py``
    ``_schedule_plugin_message_injection``): it takes a turn only for a live local session of the plugin's profile."""

    def __init__(self, live: set[str]) -> None:
        self.live = live
        self.turns: list[dict] = []

    def __call__(self, *, content, plugin_id, session_key=None, origin=None, plugin_home=None, keyless=False,
                 calling_session_key=""):
        if keyless or origin is not None or session_key not in self.live:
            return False
        self.turns.append({"session_key": session_key, "content": content, "plugin_id": plugin_id,
                           "plugin_home": plugin_home})
        return True


@pytest.fixture
def gateway(hermes):
    manager = hermes.get_plugin_manager()
    [loaded] = [p for p in manager._plugins.values() if p.manifest.name == "hermes-bot-phone"]
    loaded.module._teller.stop()  # the test ticks it itself
    host = Gateway({"agent:main:local:dm:sess-live"})
    owner = object()
    manager.set_gateway_message_injector(owner, host)
    yield host, loaded.module._teller
    manager.clear_gateway_message_injector(owner)


def _ask_and_answer(key: str) -> str:
    from gateway.session_context import scoped_session_key
    from tools.registry import registry

    with scoped_session_key(key):
        queued = json.loads(registry.dispatch("neo_phone", {"action": "set_timer", "seconds": 120, "label": "Tea"},
                                              session_id="sess-live"))
    assert queued["ok"] is True, queued
    import importlib.util

    spec = importlib.util.spec_from_file_location("hermes_bot_phone_route_store", PLUGIN_DIR / "store.py")
    store_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(store_mod)
    store = store_mod.PhoneStore(HOME)
    store.pending_for("dev-0123456789")
    assert store.record_outcome({"device_id": "dev-0123456789", "change_id": queued["change_id"],
                                 "outcome": "applied"})["state"] == "applied"
    return queued["change_id"]


def _sync():
    import importlib.util

    spec = importlib.util.spec_from_file_location("hermes_bot_phone_sync_store", PLUGIN_DIR / "store.py")
    store_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(store_mod)
    store_mod.PhoneStore(HOME).ingest(snapshot())


def test_an_outcome_starts_one_turn_through_core(gateway):
    host, teller = gateway
    _sync()
    change_id = _ask_and_answer("agent:main:local:dm:sess-live")
    assert teller.tick() == 1 and teller.tick() == 0
    [turn] = host.turns
    assert turn["session_key"] == "agent:main:local:dm:sess-live" and turn["plugin_id"] == "hermes-bot-phone"
    assert turn["content"].startswith(f"[Phone change {change_id} was applied")
    assert turn["plugin_home"].resolve() == HOME.resolve()


def test_a_chat_that_is_gone_gets_no_turn(gateway):
    host, teller = gateway
    _sync()
    _ask_and_answer("agent:main:local:dm:sess-deleted")
    assert teller.tick() == 0 and host.turns == []


def test_without_the_permission_core_starts_no_turn(gateway):
    host, teller = gateway
    _sync()
    (HOME / "config.yaml").write_text(CONFIG.format(grant=""))
    try:
        _ask_and_answer("agent:main:local:dm:sess-live")
        assert teller.tick() == 0 and host.turns == []
    finally:
        (HOME / "config.yaml").write_text(CONFIG.format(grant=GRANT))


def _card_from_chat(hermes, key: str, *, worker: bool = False) -> str:
    """A card made by kanban_create in a chat's turn: core's post_tool_call reaches the plugin with the turn's key."""
    import os

    from gateway.session_context import scoped_session_key
    from hermes_cli import kanban_db, kanban_db_connect

    kanban_db.init_db()
    with kanban_db_connect.connect_closing() as conn:
        task_id = kanban_db.create_task(conn, title="Pick a venue", assignee="hermesbot", created_by="default",
                                        session_id="sess-live")
    if worker:
        os.environ["HERMES_KANBAN_TASK"] = "t_worker"
    try:
        with scoped_session_key(key):
            hermes.invoke_hook("post_tool_call", tool_name="kanban_create", args={"title": "Pick a venue"},
                               result=json.dumps({"ok": True, "task_id": task_id}), session_id="sess-live",
                               task_id="", tool_call_id="call-1", turn_id="turn-1", duration_ms=3, status="ok")
    finally:
        os.environ.pop("HERMES_KANBAN_TASK", None)
    with kanban_db_connect.connect_closing() as conn:
        assert kanban_db.block_task(conn, task_id, kind="needs_input", reason="Which venue?")
    return task_id


def _answer_in_needs_you(task_id: str, author: str = "dashboard") -> None:
    from hermes_cli import kanban_db, kanban_db_connect

    with kanban_db_connect.connect_closing() as conn:
        kanban_db.add_comment(conn, task_id, author, "The second venue")
        assert kanban_db.unblock_task(conn, task_id)


def test_a_board_answer_starts_one_turn_through_core(hermes, gateway):
    host, teller = gateway
    task_id = _card_from_chat(hermes, "agent:main:local:dm:sess-live")
    teller.tick()  # the first look marks where the board is
    _answer_in_needs_you(task_id)
    assert teller.tick() == 1 and teller.tick() == 0
    [turn] = host.turns
    assert turn["session_key"] == "agent:main:local:dm:sess-live" and turn["plugin_id"] == "hermes-bot-phone"
    assert turn["content"].startswith(f'[Board card {task_id} answered: "The second venue"]')


def test_a_board_answer_for_a_chat_that_is_gone_gets_no_turn(hermes, gateway):
    host, teller = gateway
    task_id = _card_from_chat(hermes, "agent:main:local:dm:sess-deleted")
    teller.tick()
    _answer_in_needs_you(task_id)
    assert teller.tick() == 0 and host.turns == []


def test_a_bots_comment_and_a_workers_card_start_no_turn(hermes, gateway):
    host, teller = gateway
    bot = _card_from_chat(hermes, "agent:main:local:dm:sess-live")
    worker = _card_from_chat(hermes, "agent:main:local:dm:sess-live", worker=True)
    teller.tick()
    _answer_in_needs_you(bot, author="default")  # kanban_comment from the root profile's Bot
    _answer_in_needs_you(worker)  # a card a dispatcher worker made records no chat of its own
    assert teller.tick() == 0 and host.turns == []


def test_a_card_made_outside_the_gateway_records_no_chat(hermes):
    """``hermes serve`` (no gateway plugin-turn host) loads the plugin too; it records nothing it couldn't tell."""
    import sqlite3

    _card_from_chat(hermes, "agent:main:local:dm:sess-serve")
    path = HOME / "hermes-bot-phone" / "board.sqlite3"
    keys = []
    if path.exists():
        with sqlite3.connect(path) as db:
            keys = [row[0] for row in db.execute("SELECT session_key FROM origins")]
    assert "agent:main:local:dm:sess-serve" not in keys
