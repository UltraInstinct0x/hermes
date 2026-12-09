"""Operator CLI: `hermes -p <profile> fabric status|run|drain|verify`.

  status                      settings in effect (no secrets), today's call count, spool size
  run <session-id> [--dry-run] [--tag T]
                              distil one session now (the same path a session end or compaction
                              takes). Idempotent: a second run with no new messages does nothing.
                              Prints ids, counts and statuses only, never message or note text.
  drain                       retry the spool now
  verify <slug>               where did a distillation land: vault note names and mem0 hits
"""
from __future__ import annotations

import json

ACTIONS = ["status", "run", "drain", "verify"]


def setup(parser) -> None:
    parser.add_argument("action", nargs="?", default="status", choices=ACTIONS)
    parser.add_argument("target", nargs="?", help="session id (run) or slug (verify)")
    parser.add_argument("--dry-run", action="store_true", help="run: count turns and characters, call nothing")
    parser.add_argument("--tag", default="", help="run: extra tag for the note and the mem0 entry")


def execute(fabric, args) -> int:
    try:
        action = args.action
        if action == "status":
            out = fabric.status()
        elif action == "run":
            if not args.target:
                raise ValueError("run needs a session id")
            out = fabric.distill(args.target, "manual", tag=args.tag, dry=args.dry_run)
        elif action == "drain":
            out = {"attempted": fabric.drain(max_items=50), "status": fabric.status()}
        else:
            if not args.target:
                raise ValueError("verify needs a slug")
            out = fabric.verify(args.target)
        print(json.dumps({"ok": True, **out}, sort_keys=True, indent=2))
        return 0
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: operator action failed"}))
        return 1
