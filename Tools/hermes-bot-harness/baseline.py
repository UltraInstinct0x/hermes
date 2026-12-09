"""Read-only compatibility checks for the Hermes Bot harness pilot."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

PILOT_HOOKS = {
    "pre_llm_call", "pre_tool_call", "post_tool_call", "post_compaction",
    "post_gateway_admission", "transform_llm_output", "transform_tool_result",
}
PROMPT_HOOKS = {"on_session_prompt", "on_session_prompt_settled"}
REVIEWED_AGENT = "eb729a56998617a26d9ca2c885f48a36719924dd"
PUSH_ROLES = {
    "hermes-app-push": "configured_notice_senders",
    "hermes-bot-push": "configured_request_feed_providers",
}


def _module(root: Path, path: str) -> ast.Module:
    return ast.parse((root / path).read_text(encoding="utf-8"), filename=path)


def s35_static(agent: Path) -> dict:
    contracts = {
        "cron/jobs.py": {"create_job": {"script", "no_agent", "monitor_script", "enabled_toolsets",
                                        "interpreter", "catch_up", "failure_deliver"},
                         "update_job": {"job_id", "updates"}, "remove_job": {"job_id"},
                         "list_jobs": {"include_disabled"}},
        "cron/monitor.py": {"check_monitor": {"job"}},
        "cron/scheduler.py": {"_prepare_job_prompt": {"job"}, "_apply_monitor_gate": {"job"}},
        "cron/scheduler_provider.py": {"_profile_cron_scope": {"home"}},
        "hermes_cli/kanban_db.py": {"block_task": {"conn", "task_id", "kind"},
                                    "unblock_task": {"conn", "task_id"},
                                    "build_worker_context": {"conn", "task_id"}},
        "hermes_cli/kanban_db_dispatch.py": {"dispatch_once": {"conn", "spawn_fn"}},
        "agent/turn_context.py": {"_collect_pre_llm_call_context": {"agent", "messages"}},
        "approval/gate.py": {"request_tool_approval": {"tool_name", "reason", "rule_key"}},
        "agent/turn_finalizer.py": {"apply_llm_output_transform": {"agent", "final_response", "turn_id"}},
        "hermes_cli/kanban_db_connect.py": {"connect": {"db_path", "board"}},
    }
    result = {}
    for path, functions in contracts.items():
        try:
            module = _module(agent, path)
        except FileNotFoundError:
            module = ast.Module(body=[])
        found = {node.name: node for node in module.body if isinstance(node, ast.FunctionDef)}
        for name, required in functions.items():
            node = found.get(name)
            args = [arg.arg for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)] if node else []
            result[f"{path}:{name}"] = {"args": args, "status": "present" if node and required <= set(args) else "broken"}
    return result


def s35_behavior(agent: Path, python: str) -> dict:
    with tempfile.TemporaryDirectory(prefix="hermes-s35-probe-") as temporary:
        env = {"HOME": temporary, "HERMES_HOME": temporary, "HERMES_RUNTIME_DIR": temporary + "/tools",
               "PATH": os.defpath, "PYTHONPATH": str(agent.resolve()), "HERMES_DISABLE_LAZY_INSTALLS": "1"}
        try:
            run = subprocess.run([python, "-B", str(Path(__file__).resolve().with_name("probe_s35.py"))],
                                 cwd=temporary, env=env, text=True, capture_output=True, timeout=90)
        except subprocess.TimeoutExpired:
            return {"runner": {"status": "broken", "reason": "offline probes timed out"}}
        if run.returncode:
            return {"runner": {"status": "broken", "exit_code": run.returncode}}
        return json.loads(run.stdout.splitlines()[-1])


def pilot_dispatch(agent: Path) -> dict:
    tool_dispatch = "tools/calls.py" if (agent / "tools/calls.py").is_file() else "model_tools.py"
    contracts = {
        "pre_llm_call": ("agent/turn_context.py", {"session_id"}),
        "pre_tool_call": ("hermes_cli/plugins.py", {"tool_name", "args", "session_id", "turn_id", "tool_call_id"}),
        "transform_tool_result": (tool_dispatch, {"tool_name", "args", "result"}),
        "post_tool_call": (tool_dispatch, {"tool_name", "session_id", "tool_call_id", "status", "duration_ms"}),
        "post_compaction": ("agent/compaction_events.py",
                            {"session_id", "old_session_id", "kind", "reason",
                             "before_tokens", "after_tokens", "messages_removed"}),
        "post_gateway_admission": ("gateway/run_inbound_consumer.py", {"source", "platform", "message_id"}),
    }
    result = {}
    for hook, (path, required) in contracts.items():
        module = _module(agent, path)
        aliases = {node.targets[0].id for node in module.body
                   if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                   and isinstance(node.value, ast.Constant) and node.value.value == hook}
        calls = []
        for node in ast.walk(module):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            arg = node.args[0]
            if ("invoke" in name and "hook" in name and
                    (getattr(arg, "value", None) == hook or getattr(arg, "id", None) in aliases)):
                calls.append(node)
        for call in calls:
            kwargs = {kw.arg for kw in call.keywords}
            for kw in call.keywords:
                expression = kw.value
                if (kw.arg is None and isinstance(expression, ast.Call)
                        and getattr(expression.func, "attr", "") == "hook_kwargs"
                        and isinstance(expression.func.value, ast.Call)
                        and getattr(expression.func.value.func, "id", "") in {"CallIds", "_CallIds"}):
                    class_name = expression.func.value.func.id
                    context = _module(agent, "tools/context.py") if class_name == "CallIds" else module
                    ids = next(node for node in context.body if isinstance(node, ast.ClassDef)
                               and node.name == class_name)
                    method = next(node for node in ids.body if isinstance(node, ast.FunctionDef)
                                  and node.name == "hook_kwargs")
                    kwargs.update(key.value for node in ast.walk(method) if isinstance(node, ast.Dict)
                                  for key in node.keys if isinstance(key, ast.Constant))
                    if any(isinstance(node, ast.Call) and getattr(node.func, "id", "") == "asdict"
                           and len(node.args) == 1 and getattr(node.args[0], "id", "") == "self"
                           for node in ast.walk(method)):
                        kwargs.update(node.target.id for node in ids.body if isinstance(node, ast.AnnAssign)
                                      and isinstance(node.target, ast.Name))
            if required <= kwargs:
                result[hook] = f"{path}:{call.lineno}"
                break
        else:
            result[hook] = None
    return result


def fingerprint(agent: Path) -> dict:
    plugin = _module(agent, "hermes_cli/plugins.py")
    hooks = next(
        ast.literal_eval(node.value)
        for node in plugin.body
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "VALID_HOOKS"
    )
    ctx = _module(agent, "hermes_cli/plugins_context.py")
    context_methods = {node.name for node in ast.walk(ctx) if isinstance(node, ast.FunctionDef)}
    rpc = any(
        isinstance(node, ast.ImportFrom) and node.module == "hermes_cli.plugin_rpc"
        and any(name.name == "register_rpc" for name in node.names)
        for node in ast.walk(ctx)
    )
    hold_stream = any(
        isinstance(node, ast.FunctionDef) and node.name == "register_hook"
        and any(arg.arg == "hold_stream" for arg in node.args.kwonlyargs)
        for node in ast.walk(ctx)
    )
    finalizer = _module(agent, "agent/turn_finalizer.py")
    held_failure = any(
        isinstance(node, ast.Name) and node.id == "HELD_TRANSFORM_FAILED_REPLY"
        for node in ast.walk(finalizer)
    )
    sites = {name: [] for name in PROMPT_HOOKS}
    if PROMPT_HOOKS & hooks:
        for directory in ("agent", "gateway", "hermes_cli", "tools", "tui_gateway"):
            for path in (agent / directory).rglob("*.py"):
                raw = path.read_text(encoding="utf-8")
                if not any(name in raw for name in sites):
                    continue
                module = ast.parse(raw)
                aliases = {
                    node.targets[0].id: node.value.value for node in module.body
                    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                    and isinstance(node.value, ast.Constant) and node.value.value in PROMPT_HOOKS
                }
                for node in ast.walk(module):
                    if not isinstance(node, ast.Call) or not node.args:
                        continue
                    first = node.args[0]
                    name = first.value if isinstance(first, ast.Constant) else aliases.get(getattr(first, "id", None))
                    call = getattr(node.func, "id", getattr(node.func, "attr", ""))
                    if isinstance(name, str) and name in sites and (("invoke" in call and "hook" in call)
                                          or (path.name == "session_prompt_hooks.py" and call == "_enqueue")):
                        sites[name].append(f"{path.relative_to(agent)}:{node.lineno}")
    cfg_api = _module(agent, "hermes_cli/config_backend.py")
    constants = _module(agent, "hermes_constants.py")
    scope = ({"profile_name", "get_config", "register_hook", "on_unload"} <= context_methods
             and {"get_hermes_home", "set_hermes_home_override", "reset_hermes_home_override"}
             <= {node.name for node in constants.body if isinstance(node, ast.FunctionDef)})
    return {
        "plugin_api_sha256": hashlib.sha256((agent / "hermes_cli/data/plugin_api.json").read_bytes()).hexdigest(),
        "missing_pilot_hooks": sorted(PILOT_HOOKS - hooks),
        "pilot_dispatch": pilot_dispatch(agent),
        "prompt_hooks_declared": sorted(PROMPT_HOOKS & hooks),
        "prompt_hook_static_dispatch_sites": {name: sorted(paths) for name, paths in sorted(sites.items())},
        "prompt_hooks_fired_live": None,
        "plugin_rpc_registered": rpc,
        "held_transform": hold_stream and held_failure,
        "profile_scope": scope,
        "stage_config_keys": any(isinstance(node, ast.FunctionDef) and node.name == "write_config_keys"
                                 for node in cfg_api.body),
    }


def _mapping(value):
    return value if isinstance(value, dict) else {}


def inventory(config: dict, profile_home: Path) -> dict:
    plugins = _mapping(config.get("plugins"))
    disabled = set(plugins.get("disabled") or [])
    enabled = set(plugins.get("enabled") or []) - disabled
    fabric = _mapping(_mapping(plugins.get("entries")).get("hermes-bot-fabric"))
    settings = {**_mapping(fabric.get("config")), **_mapping(fabric.get("settings"))}
    memory = []
    if _mapping(config.get("memory")).get("provider") == "mem0-goku" and "mem0-goku" not in disabled:
        memory.append("mem0-goku")
    if ("hermes-bot-fabric" in enabled and settings.get("mem0") is not False
            and not (type(settings.get("max_per_day")) is int and settings["max_per_day"] == 0)):
        memory.append("hermes-bot-fabric")
    push = sorted(enabled & PUSH_ROLES.keys())
    push_by_role = {"configured_notice_senders": [], "configured_request_feed_providers": []}
    for plugin in push:
        push_by_role[PUSH_ROLES[plugin]].append(plugin)
    proactive = sorted(enabled & {"proactive-primary", "hermes-bot-companion"})
    startup = [name for name in ("proactive-primary", "hermes-bot-companion")
               if (profile_home / "hooks" / name / "HOOK.yaml").is_file()]
    try:
        jobs = json.loads((profile_home / "cron/jobs.json").read_text()).get("jobs", [])
        native = any(job.get("enabled") and job.get("monitor_script") == "s35-proactive/monitor.py"
                     and job.get("script") == "s35-proactive/claim.py" for job in jobs)
    except (OSError, ValueError, AttributeError, TypeError):
        native = False
    if native and "hermes-bot-companion" not in startup:
        proactive = sorted((set(proactive) - {"hermes-bot-companion"}) | {"s35-native-cron"})
    elif native:
        proactive = sorted(set(proactive) | {"s35-native-cron"})
    return {"configured_push_senders": push, **push_by_role, "configured_memory_facts_writers": memory,
            "configured_proactive_dispatchers": proactive, "startup_hooks_present": startup}


def schema_fingerprint(profile_home: Path, config: dict) -> dict:
    harness = _mapping(_mapping(_mapping(config.get("plugins")).get("entries")).get("hermes-bot-harness"))
    settings = {**_mapping(harness.get("config")), **_mapping(harness.get("settings"))}
    board = settings.get("kanban_board", "default")
    root = profile_home.parent.parent if profile_home.parent.name == "profiles" else profile_home
    expected = {
        "state": (profile_home / "state.db", {"state_meta": ("key", "value")}),
    }
    if isinstance(board, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", board):
        board_db = root / "kanban.db" if board == "default" else root / "kanban" / "boards" / board / "kanban.db"
        expected["kanban"] = (board_db, {"tasks": ("id", "status", "title", "assignee", "priority", "created_at")})
    result = {}
    for label, (path, tables) in expected.items():
        if not path.is_file():
            result[label] = {"status": "not_present"}
            continue
        try:
            with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
                schema = {table: [row[1] for row in db.execute(f"PRAGMA table_info({table})")] for table in tables}
        except sqlite3.Error:
            result[label] = {"status": "unreadable"}
            continue
        missing = {table: sorted(set(required) - set(schema[table])) for table, required in tables.items()}
        result[label] = {"status": "incompatible" if any(missing.values()) else "compatible",
                         "sha256": hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest(),
                         "missing_columns": missing}
    return result


def report(agent: Path, pin: str | None, profile_home: Path, config: dict) -> dict:
    revision = subprocess.check_output(
        ["git", "-C", str(agent), "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL,
    ).strip()
    dirty = bool(subprocess.check_output(
        ["git", "--no-optional-locks", "-C", str(agent), "status", "--porcelain", "--untracked-files=no"], text=True,
    ).strip())
    api = fingerprint(agent)
    static = s35_static(agent)
    schema = schema_fingerprint(profile_home, config)
    state = inventory(config, profile_home)
    failures = []
    if dirty:
        failures.append("agent checkout has modified tracked files")
    if pin and revision != pin:
        failures.append("agent checkout does not match the optional expected revision")
    if api["missing_pilot_hooks"] or not api["plugin_rpc_registered"] or not api["held_transform"]:
        failures.append("required pilot hooks, RPC, or held transform are unavailable")
    if missing := [hook for hook, site in api["pilot_dispatch"].items() if not site]:
        failures.append("required dispatch or payload unavailable for: " + ", ".join(missing))
    if not api["profile_scope"] or not api["stage_config_keys"]:
        failures.append("required profile scope or staged config APIs are unavailable")
    failures.extend(f"S35 static contract broken: {name}" for name, check in static.items()
                    if check["status"] == "broken")
    for name, check in schema.items():
        if check["status"] in ("incompatible", "unreadable"):
            failures.append(f"{name} SQLite schema is {check['status']}; inspect schema details")
    if len(state["configured_notice_senders"]) > 1:
        failures.append("expected at most one configured notice sender; keep only one plugin that posts notices")
    if len(state["configured_request_feed_providers"]) > 1:
        failures.append("expected at most one configured request feed provider; keep only one plugin that feeds "
                        "human_requests events to the BFF")
    if len(state["configured_memory_facts_writers"]) != 1:
        failures.append("expected exactly one configured memory facts writer; if keeping mem0-goku, disable "
                        "hermes-bot-fabric or set plugins.entries.hermes-bot-fabric.settings.mem0 to false")
    if len(state["configured_proactive_dispatchers"]) != 1:
        failures.append("expected exactly one configured proactive dispatcher")
    expected_hooks = [name for name in state["configured_proactive_dispatchers"] if name != "s35-native-cron"]
    if state["startup_hooks_present"] != expected_hooks:
        failures.append("proactive startup markers do not match the configured dispatcher")
    return {"expected_agent_revision": pin, "reviewed_agent_revision": REVIEWED_AGENT, "agent_revision": revision,
            "agent_dirty": dirty, "api": api, "schema": schema, "s35_layer_1": static, **state,
            "notes": ["Source/config checks only; live delivery, event firing and process ownership unverified."],
            "violations": failures}


def gardener_check(profile_home: Path, config_path: Path | None, timeout: float = 60,
                   python: str = sys.executable) -> dict:
    entry = Path(__file__).resolve().parent.parent / "mem0-goku" / "mem0_gardener.py"
    if not entry.is_file():
        entry = profile_home / "plugins" / "mem0-goku" / "mem0_gardener.py"
    if not entry.is_file():
        return {"status": "unavailable", "mode": "report-only"}
    if config_path is None:
        return {"status": "available_not_run", "mode": "report-only"}
    try:
        result = subprocess.run([python, "-B", str(entry), "--config", str(config_path)],
                                capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return {"status": "skipped_timeout", "mode": "report-only", "timeout_seconds": timeout}
    counts = {}
    for label, pattern in (
        ("Distinct memories seen", r"^Distinct memories seen: (\d+) \("),
        ("Duplicate candidates", r"^## Duplicate candidates \((\d+)\)$"),
        ("Stale candidates", r"^## Stale candidates \(not updated for \d+\+ days, (\d+)\)$"),
    ):
        match = re.search(pattern, result.stdout, re.MULTILINE)
        if match:
            counts[label] = int(match[1])
    ok = result.returncode == 0 and len(counts) == 3
    return {"status": "completed_partial_view" if ok else "failed", "mode": "report-only", "counts": counts}


def main() -> int:
    from pilot_config import ConfigError, read_config

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", type=Path, required=True)
    parser.add_argument("--pin", help="Optionally require this full revision in addition to capability checks.")
    parser.add_argument("--profile-home", type=Path, required=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--behavioral", action="store_true", help="Run the offline S35 behavioral probes in a throwaway home.")
    parser.add_argument("--gardener-config", type=Path, help="Opt-in read-only Mem0 report; emit only counts.")
    parser.add_argument("--gardener-timeout", type=int, default=60, metavar="SECONDS")
    parser.add_argument("--gardener-python", default=sys.executable, help="Python with httpx for the opt-in report.")
    args = parser.parse_args()
    if args.gardener_timeout <= 0:
        parser.error("--gardener-timeout must be positive")
    try:
        config = read_config(args.profile_home / "config.yaml", args.agent)
        result = report(args.agent, args.pin, args.profile_home, config)
        result["s35_layer_2"] = s35_behavior(args.agent, sys.executable) if args.behavioral else {
            "runner": {"status": "not_run", "reason": "opt in with --behavioral"}}
        result["violations"].extend(f"S35 behavioral probe failed: {name}"
                                    for name, check in result["s35_layer_2"].items()
                                    if check["status"] == "broken")
        result["gardener"] = gardener_check(args.profile_home, args.gardener_config,
                                             args.gardener_timeout, args.gardener_python)
        if args.gardener_config and result["gardener"]["status"] in ("unavailable", "failed"):
            result["violations"].append("report-only Gardener check unavailable or failed")
        if result["gardener"]["status"] == "skipped_timeout":
            result["notes"].append("Optional report-only Gardener timed out; no counts collected.")
    except ConfigError as exc:
        result = {"violations": [str(exc)]}
    except Exception as exc:
        result = {"violations": [f"could not inspect baseline ({type(exc).__name__})"]}
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        for name, value in result.items():
            print(f"{name}: {json.dumps(value, sort_keys=True)}")
    return bool(result["violations"])


if __name__ == "__main__":
    sys.exit(main())
