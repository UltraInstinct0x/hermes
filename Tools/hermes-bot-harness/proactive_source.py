"""Profile-local sources for the S35 native cron jobs."""
from __future__ import annotations

import importlib
import json
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from receipts import TTL, Receipt, Receipts, opaque

REPO = r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*"
SUBJECT = re.compile(rf"^subject_ref: gh:({REPO})#([1-9][0-9]*)$", re.MULTILINE)
SOURCE = "github"
ATTENTION = {"review_requested", "ci_activity", "mention", "assign"}
NOTIFICATIONS_PER_PAGE = 100
MAX_NOTIFICATION_PAGES = 10


def receipt_store(home):
    from hermes_constants import get_default_hermes_root

    return Receipts(get_default_hermes_root(home=home) / "plugin-data" / "hermes-bot-harness"
                    / home.name / "receipts.sqlite3")


def github(path):
    result = subprocess.run(["gh", "api", "--hostname", "github.com", path], capture_output=True,
                            text=True, timeout=20, check=True)
    return json.loads(result.stdout)


def notifications(repo, cursor, fetch):
    path = f"repos/{repo}/notifications?all=true&per_page={NOTIFICATIONS_PER_PAGE}"
    if cursor:
        path += "&since=" + cursor.replace(":", "%3A")
    rows = []
    for number in range(1, MAX_NOTIFICATION_PAGES + 1):
        page = fetch(f"{path}&page={number}")
        if not isinstance(page, list):
            raise ValueError("expected a GitHub notifications array")
        rows.extend(page)
        if not cursor or len(page) < NOTIFICATIONS_PER_PAGE:
            return rows, False
    return rows, True


def reconcile(home, config, now, fetch=github):
    try:
        reconcile_cards(config, fetch)
    finally:
        reconcile_notifications(receipt_store(home), config["repos"], now, fetch)


def reconcile_notifications(store, repos, now, fetch):
    for repo in repos:
        account = opaque(repo.lower())
        with closing(store.open()) as db:
            cursor = db.execute("SELECT MAX(cursor) FROM receipts WHERE source=? AND account=? AND expires_at>?",
                                ("github_cursor", account, now)).fetchone()[0]
        rows, truncated = notifications(repo, cursor, fetch)
        high_water = cursor or datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for row in sorted(rows, key=lambda row: row["updated_at"]):
            updated, reason = row["updated_at"], row["reason"]
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", updated):
                raise ValueError("unexpected GitHub timestamp")
            created = datetime.fromisoformat(updated.replace("Z", "+00:00")).timestamp()
            importance = 3 if cursor and created > now - TTL and row["subject"]["type"] == "PullRequest" and reason in ATTENTION else 0
            store.add(Receipt(SOURCE, account, updated, opaque(SOURCE, account, str(row["id"]), updated),
                              "github:" + (reason if reason in ATTENTION else "other"), importance, now, now + TTL))
        if truncated:
            store.add(Receipt("github_scan", account, cursor, opaque("github_scan", account, str(now)),
                              "github:notifications_truncated", 0, now, now + TTL))
        elif rows:
            high_water = max(high_water, max(row["updated_at"] for row in rows))
        store.add(Receipt("github_cursor", account, high_water, opaque("github_cursor", account, str(now)),
                          "github:cursor", 0, now, now + TTL))


def reconcile_cards(config, fetch):
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect

    board = config["board"]
    path = kb.kanban_db_path(board=board)
    if not path.is_file():
        return
    allowed = {repo.lower() for repo in config["repos"]}
    with closing(connect(path, board=board)) as db:
        tasks = kb.list_tasks(db, assignee="hermesbot", status="blocked")
        for task in tasks:
            body = task.body or ""
            refs = SUBJECT.findall(body)
            if (task.block_kind != "needs_input" or "type: needs_input" not in body.splitlines()
                    or len(refs) != 1 or refs[0][0].lower() not in allowed):
                continue
            repo, number = refs[0]
            try:
                pull = fetch(f"repos/{repo}/pulls/{number}")
            except subprocess.CalledProcessError as exc:
                if re.search(r"^gh: .* \(HTTP 404\)$", (exc.stderr or "").strip(), re.MULTILINE):
                    continue
                raise
            if pull.get("merged") is not True:
                continue
            note = f"External dependency resolved: https://github.com/{repo}/pull/{number} was merged."
            current = kb.get_task(db, task.id)
            if not current or (current.status, current.block_kind, current.assignee, current.body) != (
                    "blocked", "needs_input", "hermesbot", task.body):
                continue
            if not any(comment.author == "s35-github" and comment.body == note for comment in kb.list_comments(db, task.id)):
                kb.add_comment(db, task.id, "s35-github", note)
            kb.unblock_task(db, task.id)


def wake_accounts(settings):
    """(source, account) pairs whose receipts may wake: allowlisted repos, and Twenty when enabled."""
    accounts = {(SOURCE, opaque(repo)) for repo in settings["repos"]}
    if settings.get("twenty"):
        from twenty_source import source_account

        account = source_account(settings["twenty"]["url"])
        accounts |= {("email", account), ("calendar", account)}
    return accounts


def feed_signals(path, accounts, now):
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        return [(key, created, provenance) for key, created, provenance, source, account in db.execute(
            "SELECT dedupe_key, created_at, provenance, source, account FROM receipts "
            "WHERE source IN (?,?,?) AND importance>=3 AND expires_at>? AND created_at<=?",
            (SOURCE, "email", "calendar", now, now)) if (source, account) in accounts]


def attention(home, now, *, claim=False):
    core = importlib.import_module("hermes-bot-companion.core")
    activity = importlib.import_module("hermes-bot-companion.activity").read_activity(home)[0]
    store = importlib.import_module("hermes-bot-companion.store").Store(home / "companion/proactivity")
    sources = importlib.import_module("hermes-bot-companion.sources")
    github_receipts = receipt_store(home).path
    settings = json.loads((home / "scripts/s35-proactive/settings.json").read_text())
    signals = [(key, created, "authorized_chat") for key, created in sources.harness_signals(
        home, activity.last_human_ts, now)]
    signals.extend(feed_signals(github_receipts, wake_accounts(settings), now))
    def evaluate(policy, state, *, valid=True):
        if not valid:
            return policy, []
        core.expire_events(state, policy, now)
        eligible = [(key, created, kind) for key, created, kind in signals
                    if created + policy.event_ttl_seconds > now
                    and (kind != "authorized_chat" or created > state.bound_at)]
        kinds = {core.event_id("context_changed", key): kind for key, _, kind in eligible}
        # Old pending events cannot authorize a new cron wake.
        state.events = {eid: event for eid, event in state.events.items()
                        if eid in kinds or event["status"] != "pending"}
        for key, created, _ in sorted(eligible, key=lambda item: (item[1], item[0])):
            core.admit_event(state, policy, "context_changed", key, created)
        decision = core.decide(policy, replace(state, force_next=False, issues={}), activity, now)
        ready = sorted((eid, kinds[eid]) for eid in decision.event_ids if eid in kinds)
        if claim and ready:
            wake_id = opaque(*(eid for eid, _ in ready))
            core.begin_wake(state, decision, now, "cron-monitor", wake_id)
            core.finish_wake(state, wake_id, "silent")
        return policy, ready

    if not claim:
        policy, valid, state = store.load()
        return evaluate(policy, state, valid=valid)[1]
    return store.update(evaluate, require_valid=True)


def main(mode, script):
    from hermes_constants import get_hermes_home

    home = Path(script).resolve().parents[2]
    if home.parts[-2:] != ("profiles", "hermesbot") or get_hermes_home().resolve() != home:
        raise ValueError("wrong S35 profile")
    now = time.time()
    if mode == "github":
        config = json.loads(Path(script).with_name("settings.json").read_text())
        reconcile(home, config, now)
    elif mode == "twenty":
        from twenty_source import reconcile as reconcile_twenty

        config = json.loads(Path(script).with_name("settings.json").read_text())
        reconcile_twenty(receipt_store(home), config, now)
    else:
        rows = attention(home, now, claim=mode == "claim")
        if mode == "claim":
            payload = {"wakeAgent": bool(rows)}
            if rows:
                payload["claimed"] = rows
        else:
            payload = rows
        print(json.dumps(payload, separators=(",", ":")))


def run(mode, script):
    try:
        main(mode, script)
    except (Exception, SystemExit) as exc:
        if mode == "claim":
            print('{"wakeAgent":false}')
        else:
            sys.exit(f"S35 {mode} source failed ({type(exc).__name__})")
