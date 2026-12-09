import importlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(("cursor", "page_sizes"), [
    ("12:00", (100, 1)),
    ("12:00", (100, 0)),
    ("12:00", (1,)),
    ("12:00", (0,)),
    (None, (100,)),
])
def test_github_notifications_fetch_each_page(monkeypatch, cursor, page_sizes):
    monkeypatch.syspath_prepend(str(HARNESS))
    source = importlib.import_module("proactive_source")
    pages = [[{"id": number * 100 + idx} for idx in range(size)]
             for number, size in enumerate(page_sizes)]
    calls = []

    def run(argv, **kwargs):
        page = pages[len(calls)]
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(page) + "\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert source.notifications("owner/repo", cursor, source.github) == (
        [row for page in pages for row in page], False)
    path = "repos/owner/repo/notifications?all=true&per_page=100"
    if cursor:
        path += "&since=12%3A00"
    assert calls == [["gh", "api", "--hostname", "github.com", f"{path}&page={page}"]
                     for page in range(1, len(pages) + 1)]


def test_github_notifications_flag_partial_results_at_page_limit(monkeypatch):
    monkeypatch.syspath_prepend(str(HARNESS))
    source = importlib.import_module("proactive_source")
    monkeypatch.setattr(source, "MAX_NOTIFICATION_PAGES", 2)
    pages = []

    def fetch(path):
        pages.append(path)
        return [{"id": idx} for idx in range(100)]

    rows, truncated = source.notifications("owner/repo", "12:00", fetch)
    assert truncated and len(rows) == 200
    assert len(pages) == 2


def test_github_pull_response_is_not_paginated(monkeypatch):
    monkeypatch.syspath_prepend(str(HARNESS))
    github = importlib.import_module("proactive_source").github
    path = "repos/owner/repo/pulls/12"

    def run(argv, **kwargs):
        assert argv == ["gh", "api", "--hostname", "github.com", path]
        return subprocess.CompletedProcess(argv, 0, stdout='{"merged":true}')

    monkeypatch.setattr(subprocess, "run", run)
    assert github(path) == {"merged": True}


@pytest.fixture
def agent():
    source, python = os.environ.get("HERMES_SOURCE"), os.environ.get("HERMES_TEST_PYTHON")
    if not source or not python:
        pytest.skip("set HERMES_SOURCE and HERMES_TEST_PYTHON for S35 Agent checks")
    return source, python


def test_offline_baseline(agent, tmp_path):
    source, python = agent
    (tmp_path / "config.yaml").write_text("{}")
    result = subprocess.run([python, "-B", str(HARNESS / "baseline.py"), "--agent", source,
                             "--profile-home", str(tmp_path), "--behavioral", "--json"],
                            capture_output=True, text=True, timeout=120)
    report = json.loads(result.stdout)
    assert all(check["status"] == "present" for check in report["s35_layer_1"].values())
    probes = report["s35_layer_2"]
    for name in ("kanban_unblock_continuation", "cron_silent_and_monitor_unchanged",
                 "hook_veto_context_held_transform"):
        assert probes[name]["status"] == "passed", probes
    assert probes["restart_open_prompt"]["status"] == "not_run"


def test_install_and_remove_only_named_profile_jobs(agent, tmp_path):
    source, python = agent
    home = tmp_path / ".hermes"
    profile = home / "profiles/hermesbot"
    profile.mkdir(parents=True)
    (home / "config.yaml").write_text("{}")
    (profile / "config.yaml").write_text("{}")
    env = {"HOME": str(tmp_path), "HERMES_HOME": str(home), "PATH": os.defpath}
    cmd = [python, "-B", str(HARNESS / "proactive_cron.py")]
    args = ["--agent", source, "--profile-home", str(profile)]

    def run(action, *more):
        result = subprocess.run([*cmd, action, *args, *more], env=env, capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stdout + result.stderr

    run("install", "--repo", "owner/repo")
    path = profile / "cron/jobs.json"
    initial = path.read_bytes()
    jobs = json.loads(initial)["jobs"]
    assert len(jobs) == 2 and not (home / "cron/jobs.json").exists()
    assert any(job["no_agent"] and job["script"] == "s35-proactive/github.py" for job in jobs)
    assert any(job["monitor_script"] == "s35-proactive/monitor.py" and job["enabled_toolsets"] == [] for job in jobs)
    shutil.copytree(HARNESS.parent / "hermes-bot-companion", profile / "plugins/hermes-bot-companion",
                    ignore=shutil.ignore_patterns("tests", "__pycache__"))
    def fire(mode):
        script = profile / f"scripts/s35-proactive/{mode}.py"
        fired = subprocess.run([python, "-B", str(script)], env={**env, "HERMES_HOME": str(profile)},
                               capture_output=True, text=True, timeout=20)
        assert fired.returncode == 0, fired.stderr
        return json.loads(fired.stdout)

    assert fire("monitor") == []
    assert fire("claim") == {"wakeAgent": False}

    subprocess.run([python, "-B", "-c", """
import importlib
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from receipts import Receipt, opaque
from proactive_source import receipt_store

home = Path.home() / ".hermes/profiles/hermesbot"
store = importlib.import_module("hermes-bot-companion.store").Store(home / "companion/proactivity")
sources = importlib.import_module("hermes-bot-companion.sources")
now = time.time()
def enable(policy, state):
    from dataclasses import replace
    state.bound = True
    state.bound_at = now - 120
    hour = datetime.now(timezone.utc).hour
    return replace(policy, enabled=True, base_minutes=1, active_start=(hour - 1) % 24,
                   active_end=(hour + 2) % 24, debounce_seconds=0), None
store.update(enable)
route = ["telegram", "chat", "owner"]
(home / "config.yaml").write_text(json.dumps({"plugins": {"entries": {
    "hermes-bot-harness": {"settings": {"wake_chats": [route]}}
}}}))
with sqlite3.connect(home / "state.db") as db:
    db.executescript('''
        CREATE TABLE sessions (id, end_reason, title);
        CREATE TABLE messages (id, role, content, tool_calls, timestamp, session_id, active);
        INSERT INTO sessions VALUES ('chat', NULL, 'Bot Chat');
    ''')
    db.execute("INSERT INTO messages VALUES (1, 'assistant', 'ready', NULL, ?, 'chat', 1)", (now - 86400,))
receipt_store(home).add(Receipt("github", opaque("owner/repo"), "cursor", opaque("receipt"),
                                "github:review_requested", 3, now - 1, now + 86400))
chat_key = opaque("pre-binding chat")
chat_time = now - 180
receipt_store(home).add(Receipt("chat", "chat", "cursor", chat_key,
                                "gateway-admitted:telegram:" + opaque(*route),
                                3, chat_time, now + 86400))
assert sources.harness_signals(home, 0, now) == [(chat_key, chat_time)]
"""], check=True, env={**env, "PYTHONPATH": os.pathsep.join(
        (source, str(profile / "plugins"), str(profile / "scripts/s35-proactive")))}, timeout=20)
    first = fire("monitor")
    assert len(first) == 1 and first[0][1] == "github:review_requested"
    assert fire("monitor") == first
    subprocess.run([python, "-B", "-c", """
import time
from pathlib import Path
from receipts import Receipt, opaque
from proactive_source import receipt_store

now = time.time()
receipt_store(Path.home() / ".hermes/profiles/hermesbot").add(
    Receipt("github", opaque("owner/repo"), "late", opaque("late"),
            "github:mention", 3, now, now + 86400))
"""], check=True, env={**env, "PYTHONPATH": os.pathsep.join(
        (source, str(profile / "scripts/s35-proactive")))}, timeout=20)
    claim = fire("claim")
    assert claim["wakeAgent"] is True
    assert len(claim["claimed"]) == 2 and first[0] in claim["claimed"]
    assert {row[1] for row in claim["claimed"]} == {"github:review_requested", "github:mention"}
    assert fire("monitor") == []
    assert fire("claim") == {"wakeAgent": False}
    run("install", "--repo", "owner/repo")
    assert path.read_bytes() == initial
    subprocess.run([python, "-B", "-c", """
from cron import jobs

for job in jobs.list_jobs():
    jobs.update_job(job["id"], {"name": "Renamed " + job["name"]})
"""], check=True, env={**env, "HERMES_HOME": str(profile), "PYTHONPATH": source}, timeout=20)
    renamed = path.read_bytes()
    assert {job["id"] for job in json.loads(renamed)["jobs"]} == {job["id"] for job in jobs}
    assert all(job["name"].startswith("Renamed ") for job in json.loads(renamed)["jobs"])
    run("install", "--repo", "owner/repo")
    assert path.read_bytes() == renamed
    run("remove")
    run("remove")
    assert json.loads(path.read_bytes())["jobs"] == []
    assert not (profile / "scripts/s35-proactive").exists()


def test_github_cursor_and_scoped_kanban_reconciliation(agent, tmp_path):
    source, python = agent
    home = tmp_path / ".hermes/profiles/hermesbot"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("{}")
    code = """
import subprocess
from contextlib import closing
from pathlib import Path
from hermes_constants import get_hermes_home
from hermes_cli import kanban_db as kb
from hermes_cli.kanban_db_connect import connect
from proactive_source import reconcile, receipt_store

home = get_hermes_home()
conf = {'repos': ['owner/repo'], 'board': 'default'}
seen = []
def fetch(path):
    seen.append(path)
    if path.endswith('/pulls/11'):
        raise subprocess.CalledProcessError(1, ['gh'], stderr='gh: Not Found (HTTP 404)')
    if '/pulls/' in path:
        return {'merged': True}
    index = 2 if '&since=' in path else 1
    return [{'id': index, 'reason': 'review_requested', 'subject': {'type': 'PullRequest'},
             'updated_at': f'2026-12-08T12:0{index}:00Z'}]

with closing(connect()) as db:
    body = 'type: needs_input\\nsubject_ref: gh:owner/repo#12'
    missing = kb.create_task(db, title='missing', assignee='hermesbot',
                             body=body.replace('#12', '#11'), priority=1)
    pilot = kb.create_task(db, title='pilot', assignee='hermesbot', body=body)
    other = kb.create_task(db, title='other', assignee='other', body=body)
    for card in (missing, pilot, other):
        assert kb.block_task(db, card, kind='needs_input')
    reconcile(home, conf, 1796731320, fetch)
    reconcile(home, conf, 1796731380, fetch)
    reconcile(home, conf, 1796731380, fetch)
    assert kb.get_task(db, pilot).status == 'ready'
    assert kb.get_task(db, missing).status == 'blocked'
    assert not kb.list_comments(db, missing)
    assert kb.get_task(db, other).status == 'blocked'
    assert len(kb.list_comments(db, pilot)) == 1
    assert seen.count('repos/owner/repo/pulls/12') == 1
    assert seen.index('repos/owner/repo/pulls/11') < seen.index('repos/owner/repo/pulls/12')

with closing(receipt_store(home).open()) as db:
    assert db.execute("SELECT importance FROM receipts WHERE source='github' ORDER BY id").fetchall() == [(0,), (3,)]
"""
    env = {"HOME": str(tmp_path), "HERMES_HOME": str(home), "PATH": os.defpath,
           "PYTHONPATH": os.pathsep.join((source, str(HARNESS)))}
    result = subprocess.run([python, "-B", "-c", code], env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("scan", ["truncated", "failing"])
def test_kanban_reconciles_even_when_notification_scan_is_incomplete(agent, tmp_path, scan):
    source, python = agent
    home = tmp_path / ".hermes/profiles/hermesbot"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("{}")
    code = """
import subprocess
import sys
from contextlib import closing
from hermes_constants import get_hermes_home
from hermes_cli import kanban_db as kb
from hermes_cli.kanban_db_connect import connect
import proactive_source as source

home = get_hermes_home()
config = {"repos": ["owner/repo"], "board": "default"}
source.MAX_NOTIFICATION_PAGES = 2
source.NOTIFICATIONS_PER_PAGE = 1
reconcile_at = 1796731320
source.reconcile(home, config, reconcile_at, lambda path: [])

def fetch(path):
    if path.endswith("/pulls/12"):
        return {"merged": True}
    if sys.argv[1] == "failing":
        raise subprocess.CalledProcessError(1, ["gh"])
    page = path[-1]
    return [{"id": page, "reason": "review_requested", "subject": {"type": "PullRequest"},
             "updated_at": f"2026-12-08T12:03:0{page}Z"}]

with closing(connect()) as db:
    body = "type: needs_input\\nsubject_ref: gh:owner/repo#12"
    card = kb.create_task(db, title="PR dependency", assignee="hermesbot", body=body)
    assert kb.block_task(db, card, kind="needs_input")
    try:
        source.reconcile(home, config, reconcile_at + 120, fetch)
    except subprocess.CalledProcessError:
        assert sys.argv[1] == "failing"
    else:
        assert sys.argv[1] == "truncated"
    assert kb.get_task(db, card).status == "ready"
    assert len(kb.list_comments(db, card)) == 1

with closing(source.receipt_store(home).open()) as db:
    assert len(db.execute("SELECT DISTINCT cursor FROM receipts WHERE source='github_cursor'").fetchall()) == 1
    if sys.argv[1] == "truncated":
        assert db.execute("SELECT importance FROM receipts WHERE source='github'").fetchall() == [(3,), (3,)]
        assert db.execute("SELECT provenance FROM receipts WHERE source='github_scan'").fetchall() == [
            ("github:notifications_truncated",)]
        assert db.execute("SELECT MAX(created_at) FROM receipts WHERE source='github_cursor'").fetchone() == (
            reconcile_at + 120,)
"""
    env = {"HOME": str(tmp_path), "HERMES_HOME": str(home), "PATH": os.defpath,
           "PYTHONPATH": os.pathsep.join((source, str(HARNESS)))}
    result = subprocess.run([python, "-B", "-c", code, scan], env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
