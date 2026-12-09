"""Offline S35 checks, executed only by baseline's isolated subprocess."""
from __future__ import annotations

import json
import logging
import os
import socket
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def kanban():
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect
    from hermes_cli.kanban_db_dispatch import dispatch_once

    with closing(connect()) as conn:
        card = kb.create_task(conn, title="Probe resumption", body="Continue using the owner's decision.",
                              assignee="hermesbot")
        assert kb.block_task(conn, card, kind="needs_input", reason="Await decision")
        spawned = {}

        def spawn(task, workspace, **kwargs):
            spawned[task.id] = kb.build_worker_context(conn, task.id)
            return os.getpid()

        dispatch_once(conn, spawn_fn=spawn, reconcile_orphans=False)
        assert not spawned
        kb.add_comment(conn, card, "owner", "Choose the blue option")
        assert kb.unblock_task(conn, card)
        dispatch_once(conn, spawn_fn=spawn, reconcile_orphans=False)
        assert "Choose the blue option" in spawned[card]


def cron(home):
    from cron import jobs, scheduler
    from gateway.session_cron import bind_execution

    scripts = home / "scripts"
    scripts.mkdir()
    for name, body in {"silent.py": "", "monitor.py": "print('stable attention')\n",
                       "gate.py": "print('{\"wakeAgent\":false}')\n"}.items():
        (scripts / name).write_text(body)
    reconciler = jobs.create_job(name="probe reconciler", prompt="", schedule="5m",
                                 script="silent.py", no_agent=True, interpreter=sys.executable)
    wake = jobs.create_job(name="probe monitor", prompt="Probe only", schedule="5m",
                           monitor_script="monitor.py", script="gate.py", interpreter=sys.executable)
    assert {j["id"] for j in jobs.list_jobs()} == {reconciler["id"], wake["id"]}
    with patch.dict(sys.modules, {"run_agent": None}):
        succeeded, doc, response, error = scheduler.run_job(reconciler)
        assert succeeded and not error and "empty output" in doc and scheduler._is_cron_silence_response(response)
        bind_execution(SimpleNamespace(persistence=None), "probe-session", wake["id"], "probe-execution")
        try:
            succeeded, doc, response, error = scheduler.run_job(wake, execution_id="probe-execution")
            assert succeeded and not error and "wakeAgent=false" in doc and scheduler._is_cron_silence_response(response)
            succeeded, doc, response, error = scheduler.run_job(
                jobs.get_job(wake["id"]), execution_id="probe-execution")
            assert succeeded and not error and "no_change" in doc and scheduler._is_cron_silence_response(response)
        finally:
            bind_execution(None, "", "", "")
    assert jobs.remove_job(reconciler["id"]) and jobs.remove_job(wake["id"]) and not jobs.list_jobs()


def hooks(home):
    from agent.turn_context import _collect_pre_llm_call_context
    from agent.turn_finalizer import apply_llm_output_transform
    from hermes_cli.plugins import get_plugin_manager
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    plugin = home / "plugins/s35-probe"
    plugin.mkdir(parents=True)
    (plugin / "plugin.yaml").write_text(
        'name: s35-probe\nversion: "1.0.0"\ndescription: Offline capability probe\n'
        'provides_hooks: [pre_llm_call, pre_tool_call, transform_llm_output]\n')
    (plugin / "__init__.py").write_text("""
def register(ctx):
    ctx.register_hook('pre_llm_call', lambda **kw: {'context': 's35-context'})
    ctx.register_hook('pre_tool_call', lambda **kw: {'action': 'block', 'message': 's35-veto'}
                      if kw['tool_name'] == 's35_probe_tool' else None)
    ctx.register_hook('transform_llm_output', lambda **kw: 's35-rewrite', hold_stream=True)
""")
    (home / "config.yaml").write_text("plugins:\n  enabled: [s35-probe]\n")
    manager = get_plugin_manager()
    manager.discover_and_load(force=True)
    try:
        from model_tools import handle_function_call

        veto = handle_function_call("s35_probe_tool", {}, session_id="probe", tool_call_id="probe")
        assert "s35-veto" in veto, "pre_tool_call veto did not reach dispatch"
        agent = SimpleNamespace(session_id="probe", model="not-a-real-model", platform="cli")
        context = _collect_pre_llm_call_context(agent, effective_task_id="probe", turn_id="probe",
                                                original_user_message="prompt", messages=[],
                                                conversation_history=None)
        assert "s35-context" in context
        agent._hold_stream = manager.holds_stream()
        agent._held_transforms = manager.held_transforms()
        assert agent._hold_stream and agent._held_transforms
        assert apply_llm_output_transform(agent, "original", turn_id="probe", logger=logging.getLogger())[0] == "s35-rewrite"
        token = set_hermes_home_override(home.parent.parent)
        try:
            assert "s35-veto" not in handle_function_call("s35_probe_tool", {}, session_id="probe")
            assert not get_plugin_manager().holds_stream()
        finally:
            reset_hermes_home_override(token)
    finally:
        manager.unload()


def offline(*args, **kwargs):
    raise AssertionError("S35 probe attempted a network connection")


def main():
    home = Path(os.environ["HERMES_HOME"])
    profile = home / "profiles/hermesbot"
    profile.mkdir(parents=True)
    (home / "config.yaml").write_text("{}")
    (profile / "config.yaml").write_text("{}")
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    result = {}
    with patch.object(socket.socket, "connect", offline), patch.object(socket, "getaddrinfo", offline):
        token = set_hermes_home_override(profile)
        try:
            for name, check in (("hook_veto_context_held_transform", lambda: hooks(profile)),
                                ("kanban_unblock_continuation", kanban),
                                ("cron_silent_and_monitor_unchanged", lambda: cron(profile))):
                try:
                    check()
                    result[name] = {"status": "passed"}
                except Exception as exc:
                    import traceback
                    traceback.print_exc()
                    result[name] = {"status": "broken", "error": f"{type(exc).__name__}: {exc}"}
        finally:
            reset_hermes_home_override(token)
    for name, reason in {
        "kanban_worker_end_to_end": "Worker spawn boundary tested offline; real worker continuation quality is unverified.",
        "provider_request_and_stream": "Offline context collector and finalizer exercised; live provider request/stream not run.",
        "clarify_timeout_prose_stop": "Gateway probe: run probe_s35_gateway.py (disposable gateway, opt-in).",
        "approval_always_rule_key": "Gateway probe: run probe_s35_gateway.py (disposable gateway, opt-in).",
        "restart_open_prompt": "Gateway probe: run probe_s35_gateway.py; baseline never restarts a gateway.",
        "oracle_cron_delivery_and_deploy_hashes": "Needs the live deployed box and delivery observation.",
    }.items():
        result[name] = {"status": "not_run", "reason": reason}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
