"""Operator CLI: `hermes -p <profile> companion <action>`.

status | why | report | bind | unbind | pause | resume | configure | wake | appraise | issue | issues | test-line

The only way to bind, enable or widen check-ins. No Telegram, no session keys: it binds the
profile's own canonical Bot Chat. Prints one JSON document (`why` prints one sentence); exit 0 on
success.

`issue` is the writer interface for open issues, meant for scripts, routines, the vault or a CRM
(anything that can run a command on the box):

  hermes -p hermesbot companion issue --id invoice-1042 --title "Invoice 1042 unpaid" --detail "Due Friday"
  hermes -p hermesbot companion issue --id invoice-1042 --detail "Paid on 2026-10-14" --resolve
"""
from __future__ import annotations

import json

ACTIONS = ["status", "why", "report", "bind", "unbind", "pause", "resume", "configure", "wake", "appraise",
           "issue", "issues", "test-line"]


def setup(parser) -> None:
    parser.add_argument("action", nargs="?", default="status", choices=ACTIONS)
    parser.add_argument("--settings", help='JSON for configure, e.g. {"level": "less", "timezone": "Europe/Istanbul"}')
    parser.add_argument("--timezone", help="The user's IANA timezone (configure shortcut)")
    parser.add_argument("--days", type=float, default=7.0, help="report: how many days of decisions.log")
    parser.add_argument("--id", dest="issue_id", help="issue: stable id, e.g. invoice-1042 or vault:taxes")
    parser.add_argument("--title", help="issue: one line the owner recognises")
    parser.add_argument("--detail", help="issue: what is known now (the verified result)")
    parser.add_argument("--source", help="issue: who writes it, e.g. cron, vault, crm")
    parser.add_argument("--resolve", action="store_true", help="issue: the question is answered")
    parser.add_argument("--reopen", action="store_true", help="issue: open it again")
    announce = parser.add_mutually_exclusive_group()
    announce.add_argument("--announce", dest="announce", action="store_const", const=True,
                          help="issue: tell the owner about this change (default for updates and resolves)")
    announce.add_argument("--quiet", dest="announce", action="store_const", const=False,
                          help="issue: record without telling (default when opening)")


def _issue(runtime, args) -> dict:
    if not args.issue_id:
        raise ValueError("issue needs --id")
    fields = {"title": args.title, "detail": args.detail, "source": args.source,
              "announce": args.announce}
    current = {i["id"]: i for i in runtime.list_issues()}.get(args.issue_id)
    if args.resolve:
        fields["status"] = "resolved"
    elif args.reopen or current is None or current["status"] == "open":
        fields["status"] = "open"
    else:
        fields["status"] = current["status"]
    return runtime.write_issue(args.issue_id, writer="cli", **fields)


def execute(runtime, args) -> int:
    try:
        action = args.action
        if action == "bind":
            runtime.bind()
        elif action == "unbind":
            runtime.unbind()
        elif action == "pause":
            runtime.update_policy({"enabled": False})
        elif action == "resume":
            if not runtime.store.load()[2].bound:
                raise ValueError("bind the Bot Chat first: hermes companion bind")
            runtime.update_policy({"enabled": True})
        elif action == "wake":
            runtime.request_wake()
        elif action == "why":
            print(runtime.explain())
            return 0
        elif action == "test-line":  # free: no model call, no turn
            print(json.dumps({"ok": True, **runtime.test_line()}, sort_keys=True))
            return 0
        elif action == "report":
            print(json.dumps({"ok": True, **runtime.report(getattr(args, "days", 7.0))}, sort_keys=True, indent=2))
            return 0
        elif action == "issue":
            print(json.dumps({"ok": True, **_issue(runtime, args)}, sort_keys=True))
            return 0
        elif action == "issues":
            print(json.dumps({"ok": True, "issues": runtime.list_issues()}, sort_keys=True, indent=2,
                             ensure_ascii=False))
            return 0
        elif action == "appraise":  # review-only dry run: never wakes the agent
            print(json.dumps({"ok": True, **runtime.dry_run_appraisal()}, sort_keys=True, indent=2))
            return 0
        elif action == "configure":
            changes = json.loads(args.settings) if args.settings else {}
            if args.timezone:
                changes["timezone"] = args.timezone
            if not isinstance(changes, dict) or not changes:
                raise ValueError("configure needs --settings or --timezone")
            if "enabled" in changes:
                raise ValueError("use pause / resume to change enabled")
            runtime.update_policy(changes)
        snapshot = runtime.snapshot()
        print(json.dumps({"ok": True, **snapshot}, sort_keys=True, indent=2))
        return 0
    except (ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: operator action failed"}))
        return 1
