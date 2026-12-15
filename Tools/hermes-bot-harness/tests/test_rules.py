"""S35 Phase 3 harness rules: unanswered clarify, completion evidence, outward actions."""
import importlib
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HARNESS = Path(__file__).resolve().parents[1]


@pytest.fixture
def rules(monkeypatch):
    spec = importlib.util.spec_from_file_location("harness_rules", HARNESS / "rules.py")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def make(rules, modes=None, externals=None):
    hits = []
    config = {"rules": modes or {}}
    if externals is not None:
        config["external_actions"] = externals
    engine = rules.Rules.from_settings(lambda key, default=None: config.get(key, default),
                                       lambda rule, provenance, *ids: hits.append(provenance))
    return engine, hits


def clarify_result(outcome):
    return json.dumps({"responses": [{"question": "Blue or green?", "choices_offered": ["Blue", "Green"],
                                      "status": "unanswered", "user_response": None}], "outcome": outcome})


ENFORCE = {"clarify_unanswered": "enforce", "completion_evidence": "enforce", "external_action": "enforce"}


def test_every_rule_defaults_to_shadow_and_changes_nothing(rules):
    engine, hits = make(rules)
    assert engine.modes == {rule: "shadow" for rule in rules.RULES}
    assert engine.transform_result("clarify", clarify_result("timed_out"), "s", "t1", "c1") is None
    assert engine.before_tool("clarify", {}, "s", "t1", "c2") is None
    assert engine.before_tool("kanban_complete", {"summary": "done"}, "s", "t1", "c3") is None
    assert engine.before_tool("mcp__twenty__execute_tool", {"toolName": "send_email"}, "s", "t1", "c4") is None
    assert hits == ["clarify_unanswered:shadow:timed_out", "clarify_unanswered:shadow:reask",
                    "completion_evidence:shadow:no_evidence", "external_action:shadow:twenty-send-email"]


def test_off_records_nothing(rules):
    engine, hits = make(rules, {rule: "off" for rule in rules.RULES})
    assert engine.transform_result("clarify", clarify_result("undelivered"), "s", "t", "c") is None
    assert engine.before_tool("clarify", {}, "s", "t", "c") is None
    assert engine.before_tool("kanban_complete", {}, "s", "t", "c") is None
    assert engine.before_tool("mcp__twenty__execute_tool", {"toolName": "send_email"}, "s", "t", "c") is None
    assert hits == []


def test_clarify_is_never_banned_up_front(rules):
    engine, hits = make(rules, ENFORCE)
    for turn in ("t1", "t2", ""):
        assert engine.before_tool("clarify", {"questions": [{"question": "?"}]}, "s", turn, "c") is None
    assert hits == []


@pytest.mark.parametrize("outcome", ["undelivered", "timed_out"])
def test_unanswered_clarify_offers_the_four_paths_and_refuses_a_reask_in_that_turn(rules, outcome):
    engine, hits = make(rules, ENFORCE)
    changed = json.loads(engine.transform_result("clarify", clarify_result(outcome), "sess-1", "t1", "c1"))
    assert changed["outcome"] == outcome and changed["responses"][0]["status"] == "unanswered"
    guidance = changed["next_step"]
    for path in ("decide it yourself", "delegate it", "needs_input", "continue with other work",
                 "asked_by_session: sess-1", "kind=needs_input"):
        assert path in guidance
    blocked = engine.before_tool("clarify", {}, "sess-1", "t1", "c2")
    assert blocked["action"] == "block" and "Do not wait" in blocked["message"]
    assert engine.before_tool("clarify", {}, "sess-1", "t2", "c3") is None      # next turn may ask again
    assert engine.before_tool("clarify", {}, "sess-2", "t1", "c4") is None      # other sessions untouched
    assert hits == [f"clarify_unanswered:enforce:{outcome}", "clarify_unanswered:enforce:reask"]


@pytest.mark.parametrize("result", [clarify_result("submitted"), clarify_result("cancelled"),
                                    '{"error": "Clarify tool is not available"}', "not json", None])
def test_answered_cancelled_or_odd_clarify_results_are_left_alone(rules, result):
    engine, hits = make(rules, ENFORCE)
    assert engine.transform_result("clarify", result, "s", "t", "c") is None
    assert engine.before_tool("clarify", {}, "s", "t", "c2") is None
    assert hits == []


def test_unanswered_turns_are_bounded(rules, monkeypatch):
    monkeypatch.setattr(rules, "MAX_TURNS", 2)
    engine, _ = make(rules, ENFORCE)
    for turn in ("a", "b", "c"):
        engine.transform_result("clarify", clarify_result("timed_out"), "s", turn, "c")
    assert list(engine.unanswered) == [("s", "b"), ("s", "c")]


@pytest.mark.parametrize(("args", "ok"), [
    ({"summary": "Done."}, False),
    ({"summary": "Done.", "metadata": {"changed_files": ["a.py"]}}, False),
    ({"summary": "Done.", "metadata": {"verification": "  "}}, False),
    ({"summary": "Done.", "metadata": {"tests_run": 0}}, False),
    ({"summary": "Done.", "metadata": {"tests_run": "0"}}, False),
    ({"summary": "Done.", "metadata": {"tests_run": True}}, False),
    ({"summary": "Done.", "metadata": {"verification": "pytest -q: 42 passed"}}, True),
    ({"summary": "Done.", "metadata": {"verification": "not verified: no device"}}, True),
    ({"summary": "Done.", "metadata": {"tests_run": 12}}, True),
    ({"summary": "Done.", "metadata": {"published_pr": "owner/repo#3"}}, True),
    ({"summary": "Opened https://github.com/o/r/pull/3"}, True),
    ({"result": "see http://127.0.0.1:8000/report"}, True),
    ({"summary": "Chart attached.", "artifacts": ["/tmp/chart.png"]}, True),
    ({"summary": "Done.", "artifacts": [""]}, False),
])
def test_completion_needs_evidence(rules, args, ok):
    engine, hits = make(rules, ENFORCE)
    directive = engine.before_tool("kanban_complete", args, "s", "t", "c")
    if ok:
        assert directive is None and hits == []
    else:
        assert directive["action"] == "block"
        assert "metadata.verification" in directive["message"] and "kanban_block" in directive["message"]
        assert hits == ["completion_evidence:enforce:no_evidence"]


def test_outward_actions_escalate_with_a_stable_rule_key(rules):
    engine, hits = make(rules, ENFORCE)
    engine.redact = lambda text: text.replace("SECRET", "***")  # stands in for the Agent's redactor
    send = {"toolName": "send_email", "arguments": {
        "recipients": {"to": "ana@example.test", "cc": "", "bcc": "ops@example.test"},
        "subject": "Quote\nfor March SECRET", "body": {"type": "doc", "content": [{"text": "private body"}]}}}
    directive = engine.before_tool("mcp__twenty__execute_tool", send, "s", "t", "c")
    # The approval prompt shows only this message, so it names who receives what; never the body.
    assert directive == {"action": "approve", "rule_key": "s35-external:twenty-send-email",
                         "message": "Outward action that cannot be undone (twenty-send-email): "
                                    "to: ana@example.test; bcc: ops@example.test; subject: Quote for March ***."}
    assert "private" not in json.dumps(directive)
    long = {"toolName": "send_email", "arguments": {"recipients": {"to": "x" * 500}}}
    assert len(engine.before_tool("mcp__twenty__execute_tool", long, "s", "t", "c")["message"]) < 260
    assert engine.before_tool("mcp__twenty__execute_tool", {"toolName": "send_email"}, "s", "t", "c")["message"] \
        == "Outward action that cannot be undone (twenty-send-email)."
    assert engine.before_tool("mcp__twenty__execute_tool", {"toolName": "draft_email"}, "s", "t", "c") is None
    assert engine.before_tool("send_email", {}, "s", "t", "c") is None
    assert hits == ["external_action:enforce:twenty-send-email"] * 3


def test_outward_action_list_is_configurable_and_validated(rules):
    engine, _ = make(rules, ENFORCE, externals=[
        {"tool": "call_owner", "rule_key": "call-owner"},
        {"tool": "bad tool name", "rule_key": "x"},
        {"tool": "ok_tool", "rule_key": "Not Valid"},
        "junk",
    ])
    assert [external.tool for external in engine.externals] == ["call_owner"]
    assert engine.before_tool("call_owner", {}, "s", "t", "c")["rule_key"] == "s35-external:call-owner"
    assert engine.before_tool("mcp__twenty__execute_tool", {"toolName": "send_email"}, "s", "t", "c") is None
    assert make(rules, ENFORCE, externals=[])[0].externals == ()


def test_plugin_hooks_apply_rules_and_keep_content_out_of_receipts(monkeypatch, tmp_path):
    path = HARNESS / "__init__.py"
    spec = importlib.util.spec_from_file_location("harness_rules_plugin", path,
                                                  submodule_search_locations=[str(HARNESS)])
    plugin = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, plugin)
    spec.loader.exec_module(plugin)
    home = tmp_path / "profiles" / "hermesbot"
    home.mkdir(parents=True)
    monkeypatch.setitem(sys.modules, "hermes_constants", SimpleNamespace(
        get_hermes_home=lambda: home, get_default_hermes_root=lambda **kw: tmp_path))
    hooks, unload = {}, []
    settings = {"rules": ENFORCE}
    ctx = SimpleNamespace(profile_name="hermesbot", get_config=lambda key, default=None: settings.get(key, default),
                          register_hook=hooks.__setitem__, on_unload=unload.append)
    writer = plugin.register(ctx)
    try:
        ids = dict(session_id="session", turn_id="turn")
        assert hooks["pre_tool_call"](tool_name="kanban_complete", args={"summary": "private summary"},
                                      tool_call_id="c1", **ids)["action"] == "block"
        changed = hooks["transform_tool_result"](tool_name="clarify", args={}, result=clarify_result("timed_out"),
                                                 tool_call_id="c2", **ids)
        assert "next_step" in json.loads(changed)
        assert hooks["pre_tool_call"](tool_name="clarify", args={"questions": [{"question": "private q"}]},
                                      tool_call_id="c3", **ids)["action"] == "block"
        assert hooks["pre_tool_call"](tool_name="terminal", args={"command": "private"}, tool_call_id="c4",
                                      **ids) is None
        ctx.profile_name = "another-bot"   # the guard keeps rules on hermesbot only
        assert hooks["pre_tool_call"](tool_name="kanban_complete", args={}, tool_call_id="c5", **ids) is None
        writer.queue.join()
    finally:
        unload[0]()
        writer.thread.join(timeout=1)
    receipts = tmp_path / "plugin-data" / "hermes-bot-harness" / "hermesbot" / "receipts.sqlite3"
    with sqlite3.connect(receipts) as db:
        rows = db.execute("SELECT provenance FROM receipts WHERE source='rule' ORDER BY id").fetchall()
    assert rows == [("completion_evidence:enforce:no_evidence",), ("clarify_unanswered:enforce:timed_out",),
                    ("clarify_unanswered:enforce:reask",)]
    assert b"private" not in receipts.read_bytes()


@pytest.fixture
def agent():
    source, python = os.environ.get("HERMES_SOURCE"), os.environ.get("HERMES_TEST_PYTHON")
    if not source or not python:
        pytest.skip("set HERMES_SOURCE and HERMES_TEST_PYTHON for S35 Agent checks")
    return source, python


def test_directives_reach_the_agent_dispatch_contract(agent, tmp_path):
    """Load the plugin through the Agent's plugin manager and check its parsing of our directives."""
    source, python = agent
    root = tmp_path / ".hermes"
    profile = root / "profiles/hermesbot"
    (profile / "plugins").mkdir(parents=True)
    shutil.copytree(HARNESS, profile / "plugins/hermes-bot-harness",
                    ignore=shutil.ignore_patterns("tests", "__pycache__", "eval"))
    (root / "config.yaml").write_text("{}")
    (profile / "config.yaml").write_text(json.dumps({"toolsets": ["hermes-cli"], "plugins": {
        "enabled": ["hermes-bot-harness"], "entries": {
        "hermes-bot-harness": {"settings": {"profiles": ["hermesbot"], "rules": ENFORCE}}}}}))
    code = """
import json, socket
from types import SimpleNamespace
from contextlib import closing
from hermes_cli.plugins import get_plugin_manager, resolve_pre_tool_block
from agent.inline_tool_executors import apply_transform_tool_result
from model_tools import handle_function_call
from hermes_cli import kanban_db as kb
from hermes_cli.kanban_db_connect import connect

def offline(*a, **k):
    raise AssertionError("network")
socket.socket.connect = offline
manager = get_plugin_manager()
manager.discover_and_load(force=True)
try:
    ids = dict(session_id="s", turn_id="t", tool_call_id="c")
    # Registry dispatch: the evidence rule blocks before the tool runs.
    done = handle_function_call("kanban_complete", {"task_id": "t_missing", "summary": "done"}, **ids)
    assert "metadata.verification" in done, done
    # approve goes through the native gate (pattern plugin_rule:s35-external:...); no human here, so it fails closed.
    token = "ghp_" + "A1b2C3d4" * 5
    send = handle_function_call("mcp__twenty__execute_tool", {"toolName": "send_email", "arguments": {
        "recipients": {"to": "ana@example.test"}, "subject": "key " + token}}, **ids)
    assert "ana@example.test" in send and "subject: key" in send and token not in send, send
    assert "BLOCKED" in send and "twenty-send-email" in send and "requires approval" in send, send
    # The inline helper both the sequential and concurrent executors call for clarify.
    agent = SimpleNamespace(session_id="s", _current_turn_id="t", _current_api_request_id="")
    result = json.dumps({"responses": [], "outcome": "undelivered"})
    changed = apply_transform_tool_result(agent, function_name="clarify", function_args={}, result=result,
                                          effective_task_id="", tool_call_id="c")
    assert json.loads(changed)["next_step"].startswith("Nobody answered"), changed
    assert "assignee=hermesbot" in changed
    assert resolve_pre_tool_block("clarify", {"questions": [{"question": "?"}]}, **ids)
    assert resolve_pre_tool_block("clarify", {"questions": [{"question": "?"}]}, session_id="s", turn_id="t2",
                                  tool_call_id="d") is None
    # The defer path the guidance names, for a session that is not a Kanban worker.
    created = json.loads(handle_function_call("kanban_create", {
        "title": "Blue or green?", "assignee": "hermesbot", "initial_status": "blocked",
        "body": "type: needs_input\\noptions: blue | green\\nasked_by_session: s"}, **ids))
    card = created.get("task_id") or created.get("id")
    assert card, created
    blocked = json.loads(handle_function_call("kanban_block", {"task_id": card, "kind": "needs_input",
                                                               "reason": "Blue or green?"}, **ids))
    assert not blocked.get("error"), blocked
    with closing(connect()) as db:
        task = kb.get_task(db, card)
        assert (task.status, task.block_kind) == ("blocked", "needs_input"), task
finally:
    manager.unload()
print("ok")
"""
    env = {"HOME": str(tmp_path), "HERMES_HOME": str(profile), "PATH": os.defpath, "PYTHONPATH": source,
           "HERMES_RUNTIME_DIR": str(tmp_path / "tools"), "HERMES_DISABLE_LAZY_INSTALLS": "1"}
    result = subprocess.run([python, "-B", "-c", code], env=env, capture_output=True, text=True, timeout=90,
                            cwd=tmp_path)
    assert result.returncode == 0 and result.stdout.strip().endswith("ok"), result.stdout + result.stderr


def test_deploy_script_ships_every_module_the_plugin_imports():
    import ast
    import re

    tree = ast.parse((HARNESS / "__init__.py").read_text())
    imported = {node.module + ".py" for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module}
    script = (HARNESS.parents[1] / "Box/scripts/deploy-harness-pilot.sh").read_text()
    shipped = set(re.search(r"for file in ([^;]+); do", script).group(1).split())
    assert imported and imported <= shipped, imported - shipped


@pytest.mark.parametrize("statuses", [["answered", "unanswered"], ["skipped", "unanswered"]])
def test_a_partly_answered_timeout_is_not_unanswered(rules, statuses):
    engine, hits = make(rules, ENFORCE)
    result = json.dumps({"responses": [{"question": "q", "status": status, "user_response": None}
                                       for status in statuses], "outcome": "timed_out"})
    assert engine.transform_result("clarify", result, "s", "t", "c") is None
    assert engine.before_tool("clarify", {"questions": [{"question": "region?"}]}, "s", "t", "d") is None
    assert hits == []


def test_without_the_agent_redactor_the_subject_stays_out(rules, monkeypatch):
    monkeypatch.setattr(rules, "agent_redactor", lambda: None)  # as outside the Agent
    engine, _ = make(rules, ENFORCE)
    assert engine.redact is None
    send = {"toolName": "send_email", "arguments": {"recipients": {"to": "ana@example.test"}, "subject": "token"}}
    message = engine.before_tool("mcp__twenty__execute_tool", send, "s", "t", "c")["message"]
    assert message == "Outward action that cannot be undone (twenty-send-email): to: ana@example.test."
