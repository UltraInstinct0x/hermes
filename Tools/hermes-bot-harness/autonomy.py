"""Content-free pilot correlation and read-only Kanban evidence."""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

try:  # plugin package import vs standalone CLI import
    from .receipts import TTL, Receipt, opaque
except ImportError:  # pragma: no cover - direct script execution
    from receipts import TTL, Receipt, opaque  # type: ignore

LABEL = re.compile(r"[A-Za-z0-9_.:/-]{1,120}")
IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]{1,120}")
BOARD = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
TICK_PATH = Path("plugin-data/hermes-bot-harness/dispatcher/receipts.sqlite3")
GOAL_STOPS = {
    "Goal-mode judge ruled the goal unachievable:": "judge-blocked",
    "Goal-mode worker's output looked complete but it never called kanban_complete": "not-finalized",
    "Goal-mode worker exhausted its turn budget": "budget-exhausted",
}


def register_dispatch_ticks(ctx, home, buffer):
    monitored_board = ctx.get_config("kanban_board", "default")
    if not isinstance(monitored_board, str) or not BOARD.fullmatch(monitored_board):
        return
    writer = buffer(home / TICK_PATH)

    def tick(*, board: str, profile_name: str, dry_run: bool, outcome: str, **kwargs):
        if board != monitored_board or profile_name != "default" or dry_run or outcome not in {"ok", "idle"}:
            return
        now = time.time()
        cursor = str(time.time_ns())
        writer.submit(Receipt("dispatcher-tick", board, cursor, opaque(board, cursor), outcome, 0, now, now + TTL))

    ctx.register_hook("on_kanban_dispatch_tick", tick)
    ctx.on_unload(writer.close)
    writer.thread.start()
    return writer


def worker_run(board, database, env):
    task, run = env.get("HERMES_KANBAN_TASK", ""), env.get("HERMES_KANBAN_RUN_ID", "")
    if (not LABEL.fullmatch(task) or not run.isascii() or not run.isdecimal()
            or env.get("HERMES_KANBAN_BOARD") != board or not env.get("HERMES_KANBAN_DB")
            or Path(env["HERMES_KANBAN_DB"]).resolve() != database.resolve()):
        return None
    return opaque(board, task, run)


def _reviewed_inventory(inventory, profile, tools):
    inventory = inventory if isinstance(inventory, dict) else {}
    result = {}
    for field in ("project", "mem0_route"):
        value = inventory.get(field)
        if isinstance(value, str) and value:
            result[field] = opaque(value)
    for field, allowed in (
        ("skills", None), ("plugins", ("enabled", "disabled", "unavailable")),
        ("neo_surfaces", ("available", "unavailable", "unverified")),
        ("supersaiyan_tools", ("read", "write")),
    ):
        values = inventory.get(field)
        if isinstance(values, dict):
            result[field] = {
                key: value for key, value in values.items()
                if isinstance(key, str) and IDENTIFIER.fullmatch(key)
                and isinstance(value, str) and IDENTIFIER.fullmatch(value)
                and (allowed is None or value in allowed)
                and (field != "supersaiyan_tools" or key in tools)
            }
    sources = inventory.get("read_only_sources")
    if isinstance(sources, dict):
        result["read_only_sources"] = {}
        for kind in ("ledger", "board", "open_decisions", "vault"):
            entry = sources.get(kind)
            if not isinstance(entry, dict):
                continue
            status = entry.get("status")
            if status not in ("available", "unavailable", "unverified"):
                continue
            source = {"status": status, "profile": profile}
            if status == "available":
                for field in ("id", "revision"):
                    value = entry.get(field)
                    if isinstance(value, str) and value:
                        source[field] = opaque(value)
                if type(entry.get("checked_at")) in (float, int):
                    source["checked_at"] = entry["checked_at"]
                if entry.get("freshness") in ("fresh", "stale", "unknown"):
                    source["freshness"] = entry["freshness"]
            result["read_only_sources"][kind] = source
    return result


def capability_manifest(profile, board, provider, model, request, inventory):
    body = request.get("body") if isinstance(request, dict) else None
    tools = body.get("tools", []) if isinstance(body, dict) else None
    if isinstance(body, dict) and "tools" not in body and "toolConfig" in body:
        config = body["toolConfig"]
        tools = config.get("tools") if isinstance(config, dict) else None
    schemas = {}
    if isinstance(tools, list):
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            tool = tool.get("function", tool.get("toolSpec", tool))
            if not isinstance(tool, dict):
                continue
            name = tool.get("name")
            if isinstance(name, str) and LABEL.fullmatch(name):
                schema = tool.get("parameters", tool.get("input_schema", {}))
                if isinstance(tool.get("inputSchema"), dict):
                    schema = tool["inputSchema"].get("json", {})
                schemas[name] = opaque(json.dumps(schema, sort_keys=True, separators=(",", ":")))
    return json.dumps({
        "profile": profile, "board": board,
        "provider": provider if isinstance(provider, str) and LABEL.fullmatch(provider) else None,
        "model": model if isinstance(model, str) and LABEL.fullmatch(model) else None,
        "tool_schemas": dict(sorted(schemas.items())) if isinstance(tools, list) else None,
        "reviewed_inventory": _reviewed_inventory(inventory, profile, schemas),
    }, sort_keys=True, separators=(",", ":"))


def kanban_evidence(database: Path, board: str, task_id: str, profile: str) -> dict:
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        with db:
            db.execute("BEGIN")
            task = db.execute("SELECT status, block_kind FROM tasks WHERE id=? AND assignee=?",
                              (task_id, profile)).fetchone()
            if task is None:
                raise ValueError("pilot card not found for the selected profile")
            runs = db.execute("SELECT id, status, outcome FROM task_runs WHERE task_id=? AND profile=? ORDER BY id",
                              (task_id, profile)).fetchall()
            events = db.execute(
                "SELECT e.id, e.run_id, e.kind, e.created_at, CASE WHEN e.kind='blocked' AND json_valid(e.payload) "
                "THEN json_extract(e.payload, '$.reason') END FROM task_events e "
                "LEFT JOIN task_runs r ON e.run_id = r.id WHERE e.task_id=? "
                "AND (e.run_id IS NULL OR r.profile=?) ORDER BY e.id", (task_id, profile)).fetchall()
    return {
        "status": task[0], "block_kind": task[1], "card": opaque(board, task_id),
        "runs": [{"run": opaque(board, task_id, str(run)), "status": status, "outcome": outcome}
                 for run, status, outcome in runs],
        "events": [{"event": opaque(board, str(event)), "run": opaque(board, task_id, str(run)) if run else None,
                    "kind": kind, "created_at": created_at,
                    "goal_stop": next((label for prefix, label in GOAL_STOPS.items()
                                       if isinstance(reason, str) and reason.startswith(prefix)), None)}
                   for event, run, kind, created_at, reason in events],
        "claims": sum(kind == "claimed" for _, _, kind, _, _ in events),
        "spawns": sum(kind == "spawned" for _, _, kind, _, _ in events),
    }


def last_dispatch_tick(database: Path, board: str):
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        return db.execute("SELECT MAX(created_at) FROM receipts WHERE source='dispatcher-tick' AND account=?",
                          (board,)).fetchone()[0]


def last_supervisor_run(ledger: Path):
    """Read the supervisor's own last successful tick timestamp from its ledger, never file mtime."""
    try:
        with closing(sqlite3.connect(Path(ledger).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            row = db.execute("SELECT value FROM meta WHERE key='last_successful_run'").fetchone()
        return float(row[0]) if row and row[0] is not None else None
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--board", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--pilot-card")
    mode.add_argument("--dispatch-tick", action="store_true")
    parser.add_argument("--supervisor-ledger", type=Path,
                        help="recovery ledger whose last successful tick joins the dispatch tick export")
    args = parser.parse_args()
    if not BOARD.fullmatch(args.board):
        parser.error("invalid board")
    if args.dispatch_tick:
        data = {"last_dispatch_tick": last_dispatch_tick(args.database, args.board)}
        if args.supervisor_ledger is not None:
            data["last_supervisor_run"] = last_supervisor_run(args.supervisor_ledger)
    else:
        data = kanban_evidence(args.database, args.board, args.pilot_card, "hermesbot")
    print(json.dumps(data, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
