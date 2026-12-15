from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sqlite3
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def plugin(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "__init__.py"
    spec = importlib.util.spec_from_file_location("harness_test", path, submodule_search_locations=[str(path.parent)])
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def test_receipts_deduplicate_and_expire(plugin, tmp_path):
    receipts = importlib.import_module("harness_test.receipts")
    store = receipts.Receipts(tmp_path / "bot" / "receipts.sqlite3")
    first = receipts.Receipt("chat", "account", "cursor", "key", "source", 1, 10, 20)
    assert store.add(first)
    assert not store.add(first)
    assert store.add(receipts.Receipt("chat", "account", "cursor", "key", "source", 1, 20, 30))
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT count(*), min(created_at) FROM receipts").fetchone() == (1, 20)


def test_autonomy_observer_joins_worker_session_and_redacts_payload(plugin, monkeypatch, tmp_path):
    home = tmp_path / "profiles" / "hermesbot"
    home.mkdir(parents=True)
    monkeypatch.setitem(sys.modules, "hermes_constants", SimpleNamespace(
        get_hermes_home=lambda: home, get_default_hermes_root=lambda **kw: tmp_path))
    board = tmp_path / "kanban.db"
    monkeypatch.setenv("HERMES_KANBAN_TASK", "pilot-card")
    monkeypatch.setenv("HERMES_KANBAN_BOARD", "default")
    monkeypatch.setenv("HERMES_KANBAN_DB", str(board))
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", "23")
    monkeypatch.setenv("HERMES_KANBAN_CLAIM_LOCK", "private-claim-lock")
    hooks, unload = {}, []
    settings = {"autonomy_observation": True, "autonomy_inventory": {
        "project": "/private-project", "skills": {"triage": "1.0"},
        "read_only_sources": {"vault": {"status": "unavailable", "id": "private-vault"}},
        "supersaiyan_tools": {"private-unoffered-tool": "write"},
    }}
    ctx = SimpleNamespace(profile_name="hermesbot", get_config=settings.get,
                          register_hook=hooks.__setitem__, on_unload=unload.append,
                          register_system_prompt_section=lambda *args: None)
    writer = plugin.register(ctx)
    try:
        assert hooks["pre_llm_call"](session_id="private-session") is None
        request = {"body": {"tools": [{"type": "function", "function": {
            "name": "kanban_show", "parameters": {"description": "private-schema-text"}}}],
            "messages": ["private-message"]}, "headers": {"Authorization": "private-key"}}
        for _ in range(2):
            assert hooks["pre_api_request"](session_id="private-session", provider="test-provider",
                                            model="small-model", request=request) is None
        ctx.profile_name = "another-bot"
        hooks["pre_api_request"](session_id="other-session", provider="test-provider", request=request)
        writer.queue.join()
    finally:
        unload[0]()
        writer.thread.join(timeout=1)
    receipt = importlib.import_module("harness_test.receipts")
    autonomy = importlib.import_module("harness_test.autonomy")
    with sqlite3.connect(board) as db:
        db.execute("CREATE TABLE tasks (id, assignee, status, block_kind)")
        db.execute("INSERT INTO tasks VALUES ('pilot-card', 'hermesbot', 'blocked', NULL)")
        db.execute("CREATE TABLE task_runs (id, task_id, profile, status, outcome)")
        db.execute("INSERT INTO task_runs VALUES (23, 'pilot-card', 'hermesbot', 'blocked', 'blocked')")
        db.execute("CREATE TABLE task_events (id, task_id, run_id, kind, created_at, payload)")
        for i, kind in enumerate(("claimed", "spawned", "blocked")):
            db.execute("INSERT INTO task_events VALUES (?, 'pilot-card', 23, ?, 0, ?)", (
                i, kind, json.dumps({"reason": "Goal-mode judge ruled the goal unachievable: private-why"})))
    evidence = autonomy.kanban_evidence(board, "default", "pilot-card", "hermesbot")
    assert evidence["claims"] == evidence["spawns"] == 1
    run = evidence["runs"][0]["run"]
    assert {event["run"] for event in evidence["events"]} == {run}
    assert [event["goal_stop"] for event in evidence["events"]] == [None, None, "judge-blocked"]
    assert "private-why" not in json.dumps(evidence)
    with pytest.raises(ValueError, match="pilot card not found"):
        autonomy.kanban_evidence(board, "default", "pilot-card", "other")
    with sqlite3.connect(writer.store.path) as db:
        rows = db.execute("SELECT source, account, cursor, provenance FROM receipts ORDER BY id").fetchall()
    session = receipt.opaque("private-session")
    assert len(rows) == 2
    assert rows[0] == ("autonomy-run", session, run, "worker-turn")
    assert rows[1][:2] == ("autonomy-manifest", session)
    manifest = json.loads(rows[1][3])
    assert list(manifest["tool_schemas"]) == ["kanban_show"]
    assert manifest["provider"] == "test-provider" and manifest["model"] == "small-model"
    assert manifest["reviewed_inventory"] == {
        "project": receipt.opaque("/private-project"), "skills": {"triage": "1.0"},
        "read_only_sources": {"vault": {"status": "unavailable", "profile": "hermesbot"}},
        "supersaiyan_tools": {},
    }
    assert b"private-" not in writer.store.path.read_bytes()


def test_manifest_reads_bedrock_converse_tool_specs(plugin):
    autonomy = importlib.import_module("harness_test.autonomy")

    def manifest(body):
        return json.loads(autonomy.capability_manifest("hermesbot", "default", "bedrock", "model",
                                                      {"body": body}, {}))["tool_schemas"]

    schema = {"type": "object", "properties": {"query": {"type": "string"}}}
    bedrock = manifest({"toolConfig": {"tools": [
        {"toolSpec": {"name": "search", "inputSchema": {"json": schema}}},
        {"cachePoint": {"type": "default"}},
    ]}})
    assert list(bedrock) == ["search"]
    assert bedrock == manifest({"tools": [{"function": {"name": "search", "parameters": schema}}]})


def test_dispatch_heartbeat_is_root_scoped_and_reports_successful_pilot_ticks(plugin, monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "hermes_constants", SimpleNamespace(
        get_hermes_home=lambda: tmp_path, get_default_hermes_root=lambda **kw: tmp_path))
    hooks, unload = {}, []
    ctx = SimpleNamespace(profile_name="default", get_config={"autonomy_dispatch_tick": True}.get,
                          register_hook=hooks.__setitem__, on_unload=unload.append)
    writer = plugin.register(ctx)
    try:
        assert list(hooks) == ["on_kanban_dispatch_tick"]
        tick = hooks["on_kanban_dispatch_tick"]
        valid = dict(board="default", profile_name="default", dry_run=False, outcome="idle")
        for override in ({"board": "other"}, {"dry_run": True}, {"outcome": "skipped_locked"},
                         {"profile_name": "other"}, {}):
            tick(**(valid | override))
        writer.queue.join()
        with sqlite3.connect(writer.store.path) as db:
            assert db.execute("SELECT source, account, provenance FROM receipts").fetchall() == [
                ("dispatcher-tick", "default", "idle")]
        autonomy = importlib.import_module("harness_test.autonomy")
        assert autonomy.last_dispatch_tick(writer.store.path, "default") > 0
        assert autonomy.last_dispatch_tick(writer.store.path, "other") is None
    finally:
        unload[0]()
        writer.thread.join(timeout=1)


def test_shadow_registration_and_payloads(plugin, monkeypatch, tmp_path):
    home = tmp_path / "profiles" / "hermesbot"
    home.mkdir(parents=True)
    active_home = home
    monkeypatch.setitem(sys.modules, "hermes_constants", SimpleNamespace(
        get_hermes_home=lambda: active_home, get_default_hermes_root=lambda **kw: tmp_path))
    hooks, unload = {}, []
    settings = {"wake_chats": [["telegram", "route", "sender"]]}
    ctx = SimpleNamespace(profile_name="another-bot", get_config=settings.get, register_hook=hooks.__setitem__,
                          on_unload=unload.append)
    plugin.register(ctx)
    assert not hooks
    ctx.profile_name = "hermesbot"
    writer = plugin.register(ctx)
    assert set(hooks) == {"pre_llm_call", "pre_tool_call", "post_tool_call", "transform_tool_result",
                          "post_compaction", "post_gateway_admission"}
    try:
        kwargs = dict(tool_name="terminal", session_id="session", tool_call_id="call")
        assert hooks["pre_tool_call"](**kwargs, args={"command": "private command"}) is None
        assert hooks["post_tool_call"](**kwargs, status="ok", duration_ms=12, result="private result") is None
        assert hooks["post_compaction"](session_id="session", before_tokens=10, after_tokens=3) is None
        source = dict(platform="telegram", chat_id="route", chat_type="dm", user_id="sender")
        for msg, route in (("1", source), ("1", source), ("2", {**source, "user_id": "another"}),
                           ("3", {**source, "profile": "other"})):
            assert hooks["post_gateway_admission"](platform="telegram", source=route, message_id=msg,
                                                  text="private message") is None
        ctx.profile_name = "other"
        hooks["post_gateway_admission"](platform="telegram", source=source, message_id="4")
        ctx.profile_name = "hermesbot"
        active_home = tmp_path
        hooks["post_gateway_admission"](platform="telegram", source=source, message_id="5")
        writer.queue.join()
    finally:
        unload[0]()
        writer.thread.join(timeout=1)
    path = tmp_path / "plugin-data" / "hermes-bot-harness" / "hermesbot" / "receipts.sqlite3"
    with sqlite3.connect(path) as db:
        rows = db.execute("SELECT source, provenance, importance FROM receipts ORDER BY id").fetchall()
    receipts = importlib.import_module("harness_test.receipts")
    route_provenance = "gateway-admitted:telegram:" + receipts.opaque("telegram", "route", "sender")
    assert rows == [("tool-before", "exec", 0), ("tool-after", "exec:ok:12ms", 0),
                    ("compaction", "post-commit:10:3:-", 0), ("chat", route_provenance, 3),
                    ("chat", "gateway-admitted:telegram", 0)]
    assert b"private " not in path.read_bytes()


def test_the_open_items_section_is_for_the_pilot_profile_only(plugin, monkeypatch, tmp_path):
    home = tmp_path / "profiles" / "hermesbot"
    home.mkdir(parents=True)
    monkeypatch.setitem(sys.modules, "hermes_constants", SimpleNamespace(
        get_hermes_home=lambda: home, get_default_hermes_root=lambda **kw: tmp_path))
    sections, unload = {}, []
    ctx = SimpleNamespace(profile_name="another-bot", get_config=lambda key, default=None: default,
                          register_hook=lambda *a: None, on_unload=unload.append,
                          register_system_prompt_section=sections.__setitem__)
    plugin.register(ctx)
    assert sections == {}
    ctx.profile_name = "hermesbot"
    writer = plugin.register(ctx)
    try:
        text = sections["hermes-bot-open-items"]
        for tool in ("kanban_comment", "kanban_unblock", "kanban_complete", "cancel_change", "state elsewhere"):
            assert tool in text
        assert len(text) <= 1200
    finally:
        unload[0]()
        writer.thread.join(timeout=1)


def test_worker_on_another_board_only_gets_goal_context(plugin, monkeypatch, tmp_path):
    home = tmp_path / "profiles" / "hermesbot"
    home.mkdir(parents=True)
    monkeypatch.setitem(sys.modules, "hermes_constants", SimpleNamespace(
        get_hermes_home=lambda: home, get_default_hermes_root=lambda **kw: tmp_path))
    monkeypatch.setenv("HERMES_KANBAN_TASK", "worker-task")
    monkeypatch.setenv("HERMES_KANBAN_BOARD", "worker-board")
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "kanban/boards/worker-board/kanban.db"))
    with sqlite3.connect(tmp_path / "kanban.db") as db:
        db.execute("CREATE TABLE tasks (id, status, title, assignee, priority, created_at)")
        db.execute("INSERT INTO tasks VALUES ('other', 'ready', 'Other board', 'hermesbot', 0, 1)")
    with sqlite3.connect(home / "state.db") as db:
        db.execute("CREATE TABLE state_meta (key TEXT PRIMARY KEY, value TEXT)")
        db.execute("INSERT INTO state_meta VALUES (?, ?)",
                   ("goal:worker", json.dumps({"goal": "Finish", "status": "active"})))
    hooks = {}
    ctx = SimpleNamespace(profile_name="hermesbot", get_config={}.get, register_hook=hooks.__setitem__,
                          on_unload=lambda close: None)
    writer = plugin.register(ctx)
    try:
        context = hooks["pre_llm_call"](session_id="worker")["context"]
    finally:
        writer.close()
    view = json.loads(context.split("\n", 1)[1])
    assert view["goal"]["objective"] == "Finish"
    assert not view.get("assigned_kanban")


def test_turn_context_is_bounded_session_and_assignee_scoped(plugin, tmp_path):
    home = tmp_path / "profiles" / "hermesbot"
    home.mkdir(parents=True)
    with sqlite3.connect(home / "state.db") as db:
        db.execute("CREATE TABLE state_meta (key TEXT PRIMARY KEY, value TEXT)")
        db.executemany("INSERT INTO state_meta VALUES (?,?)", [
            ("goal:one", json.dumps({"goal": "Finish", "status": "active", "subgoals": ["Run tests"],
                                     "contract": {"verification": "Pass"}})),
            ("goal:two", json.dumps({"goal": "Private other session", "status": "active"})),
            ("goal:three", json.dumps({"goal": "👋" * 250, "status": "active", "subgoals": ["例" * 200] * 4})),
        ])
    board = tmp_path / "kanban.db"
    with sqlite3.connect(board) as db:
        db.execute("CREATE TABLE tasks (id, status, title, assignee, priority, created_at)")
        db.executemany("INSERT INTO tasks VALUES (?,?,?,?,?,?)", [
            ("t_one", "ready", "Ship", "hermesbot", 0, 1),
            ("t_two", "ready", "Other Bot", "other", 9, 1),
            ("t_done", "done", "Finished", "hermesbot", 0, 1),
        ])
    native = importlib.import_module("harness_test.native")
    context = native.turn_view(home, board, "hermesbot", "one")["context"]
    assert json.loads(context.split("\n", 1)[1]) == {
        "goal": {"objective": "Finish", "status": "active", "criteria": ["Run tests"],
                 "contract": {"verification": "Pass"}},
        "assigned_kanban": [{"id": "t_one", "status": "ready", "title": "Ship"}],
    }
    assert len(native.turn_view(home, board, "hermesbot", "three")["context"].encode()) <= native.MAX_BYTES
    assert native.turn_view(home, None, "hermesbot", "missing") is None


def test_email_configuration_does_not_start_a_reader(plugin):
    email = importlib.import_module("harness_test.email_source")
    assert email.EmailSource.from_config({}).status() == "disabled"
    assert email.EmailSource.from_config({"enabled": True}).status() == "not_configured"
    assert email.EmailSource.from_config({"enabled": True, "folder": "review",
                                         "credential_ref": "example"}).status() == "stub_no_reader"


def test_real_agent_fingerprint_and_config(plugin, tmp_path):
    source = os.environ.get("HERMES_SOURCE")
    if not source:
        pytest.skip("set HERMES_SOURCE to test against the Agent checkout")
    baseline = importlib.import_module("harness_test.baseline")
    hooks = tmp_path / "hooks" / "hermes-bot-companion"
    hooks.mkdir(parents=True)
    (hooks / "HOOK.yaml").touch()
    config = {"plugins": {"enabled": ["hermes-bot-companion", "hermes-bot-push"]},
              "memory": {"provider": "mem0-goku"}}
    result = baseline.report(Path(source), None, tmp_path, config)
    assert not result["violations"]
    assert result["api"]["plugin_rpc_registered"] and result["api"]["held_transform"]
    assert result["api"]["prompt_hooks_fired_live"] is None
    assert len(result["api"]["plugin_api_sha256"]) == 64
    config["plugins"]["enabled"].extend(["hermes-app-push", "proactive-primary", "hermes-bot-fabric"])
    violations = baseline.report(Path(source), None, tmp_path, config)["violations"]
    assert len(violations) == 3
    assert violations[0].startswith("expected exactly one configured memory facts writer;")
    assert violations[1:] == ["expected exactly one configured proactive dispatcher",
                              "proactive startup markers do not match the configured dispatcher"]
    assert baseline.gardener_check(tmp_path, None)["status"] == "available_not_run"


@pytest.mark.parametrize(("role", "provider", "violation"), [
    ("configured_notice_senders", "hermes-app-push", "expected at most one configured notice sender;"),
    ("configured_request_feed_providers", "hermes-bot-push",
     "expected at most one configured request feed provider;"),
])
def test_push_providers_are_counted_by_role(plugin, monkeypatch, tmp_path, role, provider, violation):
    baseline = importlib.import_module("harness_test.baseline")
    monkeypatch.setattr(baseline, "s35_static", lambda _: {})
    monkeypatch.setattr(baseline, "fingerprint", lambda _: {
        "missing_pilot_hooks": [], "plugin_rpc_registered": True, "held_transform": True,
        "pilot_dispatch": {}, "profile_scope": True, "stage_config_keys": True,
    })
    monkeypatch.setattr(subprocess, "check_output", lambda args, **_: "test-revision" if "rev-parse" in args else "")
    marker = tmp_path / "hooks/hermes-bot-companion/HOOK.yaml"
    marker.parent.mkdir(parents=True)
    marker.touch()
    plugins = {"enabled": ["hermes-bot-companion", "hermes-app-push", "hermes-bot-push"]}
    config = {"plugins": plugins, "memory": {"provider": "mem0-goku"}}

    result = baseline.report(tmp_path, None, tmp_path, config)
    assert result["configured_notice_senders"] == ["hermes-app-push"]
    assert result["configured_request_feed_providers"] == ["hermes-bot-push"]
    assert result["violations"] == []

    monkeypatch.setitem(baseline.PUSH_ROLES, "test-provider", role)
    plugins["enabled"].append("test-provider")
    plugins["disabled"] = ["test-provider"]
    result = baseline.report(tmp_path, None, tmp_path, config)
    assert result[role] == [provider]
    assert result["violations"] == []

    plugins["disabled"] = []
    result = baseline.report(tmp_path, None, tmp_path, config)
    assert result[role] == [provider, "test-provider"]
    assert len(result["violations"]) == 1
    assert result["violations"][0].startswith(violation)


def test_database_schema_checked_without_creating_missing_database(plugin, tmp_path):
    baseline = importlib.import_module("harness_test.baseline")
    state = tmp_path / "state.db"
    assert baseline.schema_fingerprint(tmp_path, {})["state"]["status"] == "not_present"
    assert not state.exists()
    with sqlite3.connect(state) as db:
        db.execute("CREATE TABLE state_meta (key TEXT)")
    report = baseline.schema_fingerprint(tmp_path, {})
    assert report["state"]["status"] == "incompatible"
    assert report["state"]["missing_columns"] == {"state_meta": ["value"]}
    with sqlite3.connect(state) as db:
        db.execute("ALTER TABLE state_meta ADD COLUMN value TEXT")
    with sqlite3.connect(tmp_path / "kanban.db") as db:
        db.execute("CREATE TABLE tasks (id, status, title, assignee, priority, created_at)")
    assert {check["status"] for check in baseline.schema_fingerprint(tmp_path, {}).values()} == {"compatible"}


def test_json_staging_with_stdlib_only(tmp_path):
    helper = Path(__file__).resolve().parents[1] / "pilot_config.py"
    original, staged = tmp_path / "config.yaml", tmp_path / "staged"
    document = {"plugins": {"enabled": ["hermes-bot-push"], "disabled": None}}
    original.write_text(json.dumps(document))
    result = subprocess.run(
        [sys.executable, "-IS", str(helper), str(tmp_path), str(original), str(staged)],
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(original.read_text()) == document
    plugins = json.loads(staged.read_text())["plugins"]
    assert plugins["enabled"] == ["hermes-bot-push", "hermes-bot-harness"]
    assert plugins["entries"]["hermes-bot-harness"]["settings"]["profiles"] == ["hermesbot"]


def test_gardener_timeout_skips_without_counts(plugin, monkeypatch, tmp_path):
    baseline = importlib.import_module("harness_test.baseline")

    def timeout(args, **kwargs):
        assert kwargs["timeout"] == 2
        raise subprocess.TimeoutExpired(args, 2)

    monkeypatch.setattr(subprocess, "run", timeout)
    assert baseline.gardener_check(tmp_path, tmp_path / "config.json", 2) == {
        "status": "skipped_timeout", "mode": "report-only", "timeout_seconds": 2,
    }


def test_multiplex_deploy_stages_yaml_and_never_restarts(tmp_path):
    source, python = os.environ.get("HERMES_SOURCE"), os.environ.get("HERMES_TEST_PYTHON")
    if not source or not python:
        pytest.skip("set HERMES_SOURCE and HERMES_TEST_PYTHON for deploy staging")
    repo = tmp_path / "checkout"
    scripts = repo / "Box" / "scripts"
    scripts.mkdir(parents=True)
    here = Path(__file__).resolve().parents[3]
    shutil.copy2(here / "Box/scripts/deploy-harness-pilot.sh", scripts)
    shutil.copytree(here / "Tools/hermes-bot-harness", repo / "Tools/hermes-bot-harness",
                    ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "Box", "Tools"], check=True)
    tree = subprocess.check_output(["git", "-C", str(repo), "write-tree"], text=True).strip()
    identity = {f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER")
                for key, value in (("NAME", "Test"), ("EMAIL", "test@example.invalid"))}
    commit = subprocess.check_output(["git", "-C", str(repo), "commit-tree", tree, "-m", "Fixture"],
                                     text=True, env={**os.environ, **identity}).strip()
    subprocess.run(["git", "-C", str(repo), "update-ref", "HEAD", commit], check=True)
    root = tmp_path / ".hermes"
    profile = root / "profiles/hermesbot"
    (profile / "plugins").mkdir(parents=True)
    marker = profile / "hooks/hermes-bot-companion/HOOK.yaml"
    marker.parent.mkdir(parents=True)
    marker.touch()
    config = profile / "config.yaml"
    original = ("# pilot settings\nplugins:\n  enabled: [hermes-bot-companion, hermes-bot-push]\n"
                "memory:\n  provider: mem0-goku\n")
    config.write_text(original)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    systemctl = fake_bin / "systemctl"
    systemctl.write_text("""#!/bin/bash
case "$2:${5:-}" in
  is-active:) [[ $4 == hermes-gateway.service ]] ;;
  show:ExecMainStartTimestampMonotonic) echo "$TEST_START" ;;
  show:MainPID) echo "$TEST_GATEWAY_PID" ;;
  *) echo "$*" >&2; exit 88 ;;
esac
""")
    systemctl.chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "HERMES_HOME": str(root),
           "PATH": f"{fake_bin}:{os.environ['PATH']}", "TEST_START": "100"}
    with subprocess.Popen(["/bin/sleep", "60"], env=env) as gateway:
        try:
            env["TEST_GATEWAY_PID"] = str(gateway.pid)
            revision = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
            (root / "gateway_state.json").write_text(json.dumps(
                {"pid": gateway.pid, "served_profiles": ["default", "hermesbot"], "code_sha": revision}))
            args = ["bash", str(scripts / "deploy-harness-pilot.sh"), "hermes-gateway.service",
                    source, python, str(profile)]
            result = subprocess.run(args, env=env, text=True, capture_output=True, timeout=30)
            assert result.returncode == 0, result.stdout + result.stderr
            assert "No unit was restarted." in result.stdout
            backup, = profile.glob(".harness.bak-*")
            assert (backup / "config.yaml").read_text() == original
            assert "hermes-bot-harness" in config.read_text()
            assert (profile / "plugins/hermes-bot-harness/plugin.yaml").is_file()
            assert not (root / "config.yaml").exists()
            verify = subprocess.run([*args, "--verify", str(backup)], env={**env, "TEST_START": "101"},
                                    text=True, capture_output=True, timeout=30)
            assert verify.returncode == 0, verify.stdout + verify.stderr
            assert "Deployed hashes match." in verify.stdout
        finally:
            gateway.terminate()


def test_gardener_check_parses_the_real_report(plugin, monkeypatch, tmp_path):
    baseline = importlib.import_module("harness_test.baseline")
    entry = Path(baseline.__file__).resolve().parents[1] / "mem0-goku" / "mem0_gardener.py"
    spec = importlib.util.spec_from_file_location("harness_test.gardener", entry)
    gardener = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "httpx", SimpleNamespace())
    spec.loader.exec_module(gardener)
    row = {"id": "synthetic", "memory": "synthetic memory", "agent_id": "hermesbot"}
    report = gardener.render([row], [], [(row, 45)], 30, datetime(2026, 1, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0, report))
    assert baseline.gardener_check(tmp_path, tmp_path / "config.json") == {
        "status": "completed_partial_view", "mode": "report-only",
        "counts": {"Distinct memories seen": 1, "Duplicate candidates": 0, "Stale candidates": 1},
    }


def test_agent_loads_pilot_and_invokes_shadow_hook(tmp_path):
    source, python = os.environ.get("HERMES_SOURCE"), os.environ.get("HERMES_TEST_PYTHON")
    if not source or not python:
        pytest.skip("set HERMES_SOURCE and HERMES_TEST_PYTHON for the Agent loader check")
    home = tmp_path / "profiles" / "hermesbot"
    installed = home / "plugins" / "hermes-bot-harness"
    installed.parent.mkdir(parents=True)
    source_plugin = Path(__file__).resolve().parents[1]
    shutil.copytree(source_plugin, installed, ignore=shutil.ignore_patterns("tests", "eval", "__pycache__"))
    (tmp_path / "config.yaml").write_text("{}\n")
    (home / "config.yaml").write_text("plugins:\n  enabled: [hermes-bot-harness]\n")
    code = """
import sqlite3
from hermes_cli.plugins import PluginManager
from hermes_constants import get_hermes_home, reset_hermes_home_override, set_hermes_home_override
launch = get_hermes_home()
home = launch / "profiles" / "hermesbot"
with sqlite3.connect(home / "state.db") as db:
    db.execute("CREATE TABLE state_meta (key TEXT PRIMARY KEY, value TEXT)")
    db.execute("INSERT INTO state_meta VALUES (?, ?)", ("goal:smoke", '{"goal":"Verify the pilot","status":"active"}'))
manager = PluginManager(str(home))
token = set_hermes_home_override(home)
try:
    manager.discover_and_load()
    matches = [p for p in manager.list_plugins() if p["name"] == "hermes-bot-harness"]
    assert len(matches) == 1 and matches[0]["hooks"] == 6, matches
    result = manager.invoke_hook("pre_llm_call", session_id="smoke")
    assert "Verify the pilot" in result[0]["context"], result
finally:
    manager.unload()
    reset_hermes_home_override(token)
"""
    result = subprocess.run(
        [python, "-B", "-c", code], capture_output=True, text=True, timeout=45,
        env={**os.environ, "HOME": str(tmp_path), "HERMES_HOME": str(tmp_path),
             "HERMES_RUNTIME_DIR": str(tmp_path / "tools"), "PYTHONPATH": source},
    )
    assert result.returncode == 0, result.stderr
