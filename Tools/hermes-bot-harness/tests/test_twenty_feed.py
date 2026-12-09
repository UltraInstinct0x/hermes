"""S35 Phase 2: the Twenty mail and calendar feed, against an in-memory fake Twenty."""
import importlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))  # pytest runs with --import-mode=importlib
from twenty_fake import FakeTwenty, stamp, uid  # noqa: E402

HARNESS = Path(__file__).resolve().parents[1]
NOW = 1796731320.0  # 2026-12-08T12:02:00Z
URL = "http://127.0.0.1:3020"


@pytest.fixture
def source(monkeypatch):
    monkeypatch.syspath_prepend(str(HARNESS))
    return importlib.import_module("twenty_source")


@pytest.fixture
def acct(source):
    return source.source_account(URL)


@pytest.fixture
def store(source, tmp_path):
    return importlib.import_module("receipts").Receipts(tmp_path / "receipts.sqlite3")


def receipts(store, *sources):
    with sqlite3.connect(store.path) as db:
        return db.execute("SELECT source, provenance, importance FROM receipts WHERE source IN (%s) ORDER BY id"
                          % ",".join("?" * len(sources)), sources).fetchall()


def test_first_run_is_silent_and_reads_no_history(source, store, acct):
    twenty = FakeTwenty()
    twenty.mail(1, uid(1), "INCOMING", NOW - 600)
    source.scan_mail(store, twenty, NOW, acct)
    assert twenty.requests == [] and receipts(store, "email") == []
    assert receipts(store, "twenty_cursor") == [("twenty_cursor", "twenty:cursor", 0)]


def test_reply_in_an_owner_thread_wakes_and_other_mail_does_not(source, store, acct):
    twenty = FakeTwenty()
    source.scan_mail(store, twenty, NOW - 300, acct)
    twenty.mail(1, uid(1), "OUTGOING", NOW - 86400)        # the owner wrote in thread 1 yesterday
    twenty.mail(2, uid(1), "INCOMING", NOW - 60)           # reply in thread 1
    twenty.mail(3, uid(2), "INCOMING", NOW - 50)           # unrelated mail
    twenty.mail(4, uid(1), "INCOMING", NOW - 40, received=NOW - 30 * 86400)  # late import of an old reply
    source.scan_mail(store, twenty, NOW, acct)
    assert receipts(store, "email") == [("email", "email:owner_thread", 3), ("email", "email:other", 0),
                                        ("email", "email:owner_thread", 0)]
    source.scan_mail(store, twenty, NOW + 300, acct)  # same rows again: deduplicated, cursor advanced
    assert len(receipts(store, "email")) == 3
    assert any(stamp(NOW - 40) in urllib.parse.unquote(path) for path in twenty.requests[-6:])
    assert set(row[1] for row in receipts(store, "email", "calendar")) <= set(source.REASONS)


def test_page_cap_flags_truncation_and_keeps_order(source, store, monkeypatch, acct):
    monkeypatch.setattr(source, "MAX_PAGES", 2)
    twenty = FakeTwenty(page=2)
    source.scan_mail(store, twenty, NOW - 300, acct)
    for n in range(6):
        twenty.mail(n, uid(9), "INCOMING", NOW - 200 + n)
    source.scan_mail(store, twenty, NOW, acct)
    assert len(receipts(store, "email")) == 4
    assert receipts(store, "twenty_scan") == [("twenty_scan", "twenty:mail_truncated", 0)]
    source.scan_mail(store, twenty, NOW + 1, acct)
    assert len(receipts(store, "email")) == 6


def test_calendar_invites_need_a_response(source, store, acct):
    twenty = FakeTwenty()
    events, parts = twenty.tables["calendarEvents"], twenty.tables["calendarEventParticipants"]
    events += [{"id": uid(1), "startsAt": stamp(NOW + 3600), "isCanceled": False},
               {"id": uid(2), "startsAt": stamp(NOW + 7200), "isCanceled": True},
               {"id": uid(3), "startsAt": stamp(NOW - 3600), "isCanceled": False}]
    parts += [{"id": uid(10 + n), "calendarEventId": uid(n), "responseStatus": "NEEDS_ACTION",
               "workspaceMemberId": uid(99)} for n in (1, 2, 3)]
    parts.append({"id": uid(20), "calendarEventId": uid(1), "responseStatus": "NEEDS_ACTION",
                  "workspaceMemberId": None})
    source.scan_calendar(store, twenty, NOW, acct)       # baseline: recorded, silent
    events.append({"id": uid(4), "startsAt": stamp(NOW + 86400), "isCanceled": False})
    parts.append({"id": uid(14), "calendarEventId": uid(4), "responseStatus": "NEEDS_ACTION",
                  "workspaceMemberId": uid(99)})
    source.scan_calendar(store, twenty, NOW + 60, acct)
    events[0]["startsAt"] = stamp(NOW + 5400)      # rescheduled: raised again
    source.scan_calendar(store, twenty, NOW + 120, acct)
    assert receipts(store, "calendar") == [("calendar", "calendar:needs_response", 0),
                                           ("calendar", "calendar:needs_response", 3),
                                           ("calendar", "calendar:needs_response", 3)]


def test_credential_file_is_owner_only_and_read_by_name(source, tmp_path):
    path = tmp_path / "common.env"
    path.write_text('OTHER=x\nexport TWENTY_TOKEN="sekret-value"\n')
    path.chmod(0o644)
    with pytest.raises(PermissionError):
        source.read_credential(path, "TWENTY_TOKEN")
    path.chmod(0o600)
    assert source.read_credential(path, "TWENTY_TOKEN") == "sekret-value"
    with pytest.raises(LookupError):
        source.read_credential(path, "MISSING")
    with pytest.raises(ValueError):
        source.read_credential(path, "lower-case")


@pytest.mark.parametrize(("url", "ok"), [
    ("http://127.0.0.1:3020", True), ("https://crm.example.test", True), ("http://crm.example.test", False),
    ("https://user:pw@crm.example.test", False), ("https://crm.example.test/?a=1", False), ("file:///x", False),
])
def test_url_must_not_send_the_key_in_clear(source, url, ok):
    assert source.valid_url(url) is ok


def test_client_does_not_follow_redirects_with_the_key(source):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        fetch = source.client(f"http://127.0.0.1:{server.server_port}", "test-key")
        with pytest.raises(urllib.error.HTTPError):
            fetch("messages?fields=id&depth=0")
    finally:
        server.shutdown()
    assert [path for path, _ in seen] == ["/rest/messages?fields=id&depth=0"]


@pytest.fixture
def agent():
    source, python = os.environ.get("HERMES_SOURCE"), os.environ.get("HERMES_TEST_PYTHON")
    if not source or not python:
        pytest.skip("set HERMES_SOURCE and HERMES_TEST_PYTHON for S35 Agent checks")
    return source, python


def test_twenty_cards_settle_on_external_activity(agent, tmp_path):
    source, python = agent
    home = tmp_path / ".hermes/profiles/hermesbot"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("{}")
    code = """
import time
from contextlib import closing
from hermes_cli import kanban_db as kb
from hermes_cli.kanban_db_connect import connect
from twenty_fake import FakeTwenty, stamp, uid
import twenty_source as source

now = time.time()
twenty = FakeTwenty()
twenty.mail(1, uid(1), "INCOMING", now - 7200)
twenty.tables["calendarEvents"] += [
    {"id": uid(5), "startsAt": stamp(now + 3600), "isCanceled": False},
    {"id": uid(6), "startsAt": stamp(now + 3600), "isCanceled": False},
    {"id": uid(7), "startsAt": stamp(now + 3600), "isCanceled": True}]
twenty.tables["calendarEventParticipants"] += [
    {"id": uid(15), "calendarEventId": uid(5), "responseStatus": "ACCEPTED", "workspaceMemberId": uid(99)},
    {"id": uid(16), "calendarEventId": uid(6), "responseStatus": "NEEDS_ACTION", "workspaceMemberId": uid(99)}]

def card(ref, title, assignee="hermesbot", kind="needs_input"):
    task = kb.create_task(db, title=title, assignee=assignee, body="type: needs_input\\nsubject_ref: " + ref)
    assert kb.block_task(db, task, kind=kind)
    return task

with closing(connect()) as db:
    thread = card("twenty:thread:" + uid(1), "waiting for a reply")
    quiet = card("twenty:thread:" + uid(2), "no activity yet")
    answered = card("twenty:event:" + uid(5), "accept invite?")
    pending = card("twenty:event:" + uid(6), "still pending")
    canceled = card("twenty:event:" + uid(7), "canceled")
    missing = card("twenty:event:" + uid(8), "deleted event")
    other = card("twenty:thread:" + uid(1), "other bot", assignee="other")
    capability = card("twenty:thread:" + uid(1), "not a question", kind="capability")
    source.reconcile_cards("default", twenty, now)
    assert kb.get_task(db, thread).status == "blocked"   # the reply predates the block
    twenty.mail(4, uid(2), "INCOMING", now + 4, received=now - 7200)   # late import of an old reply
    twenty.mail(2, uid(1), "INCOMING", now + 5)
    twenty.mail(3, uid(1), "OUTGOING", now + 6)
    source.reconcile_cards("default", twenty, now + 10)
    source.reconcile_cards("default", twenty, now + 20)
    status = {name: kb.get_task(db, task).status for name, task in locals().items()
              if name in ("thread", "quiet", "answered", "pending", "canceled", "missing", "other", "capability")}
    assert status == {"thread": "ready", "quiet": "blocked", "answered": "ready", "pending": "blocked",
                      "canceled": "ready", "missing": "blocked", "other": "blocked", "capability": "blocked"}, status
    notes = [c.body for c in kb.list_comments(db, thread)]
    assert notes == ["External update on the referenced Twenty email thread: a reply arrived and the owner replied."]
    assert [c.body for c in kb.list_comments(db, answered)] == [
        "External update: the owner answered the referenced calendar invite (accepted)."]
"""
    env = {"HOME": str(tmp_path), "HERMES_HOME": str(home), "PATH": os.defpath,
           "PYTHONPATH": os.pathsep.join((source, str(HARNESS), str(HARNESS / "tests")))}
    result = subprocess.run([python, "-B", "-c", code], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_install_twenty_job_is_opt_in_and_removable(agent, tmp_path):
    source, python = agent
    home = tmp_path / ".hermes"
    profile = home / "profiles/hermesbot"
    profile.mkdir(parents=True)
    (home / "config.yaml").write_text("{}")
    (profile / "config.yaml").write_text("{}")
    credential = tmp_path / "common.env"
    credential.write_text("TWENTY_TOKEN=test-value\n")
    credential.chmod(0o600)
    env = {"HOME": str(tmp_path), "HERMES_HOME": str(home), "PATH": os.defpath}
    cmd = [python, "-B", str(HARNESS / "proactive_cron.py")]
    base = ["--agent", source, "--profile-home", str(profile), "--repo", "owner/repo"]
    twenty = ["--twenty-url", "http://127.0.0.1:3020", "--twenty-credential-file", str(credential),
              "--twenty-credential-key", "TWENTY_TOKEN"]

    def run(action, *more, ok=True):
        result = subprocess.run([*cmd, action, *base, *more], env=env, capture_output=True, text=True, timeout=30)
        assert (result.returncode == 0) is ok, result.stdout + result.stderr
        assert "test-value" not in result.stdout + result.stderr
        return result

    def jobs():
        return {job["script"]: job for job in json.loads((profile / "cron/jobs.json").read_text())["jobs"]}

    run("install", *twenty[:2], ok=False)
    run("install", "--twenty-url", "http://crm.example.test", *twenty[2:], ok=False)
    credential.chmod(0o644)
    assert "PermissionError" in run("install", *twenty, ok=False).stderr
    credential.chmod(0o600)
    run("install", *twenty)
    installed = jobs()
    assert set(installed) == {"s35-proactive/github.py", "s35-proactive/claim.py", "s35-proactive/twenty.py"}
    assert installed["s35-proactive/twenty.py"]["no_agent"] is True
    settings = json.loads((profile / "scripts/s35-proactive/settings.json").read_text())
    assert settings["twenty"] == {"url": "http://127.0.0.1:3020", "credential_file": str(credential.resolve()),
                                  "credential_key": "TWENTY_TOKEN"}
    assert "test-value" not in (profile / "scripts/s35-proactive/settings.json").read_text()
    run("install", *twenty)
    assert jobs() == installed
    run("install")
    assert set(jobs()) == {"s35-proactive/github.py", "s35-proactive/claim.py"}
    assert "twenty" not in json.loads((profile / "scripts/s35-proactive/settings.json").read_text())
    run("install", *twenty)
    subprocess.run([*cmd, "remove", "--agent", source, "--profile-home", str(profile)], env=env, check=True,
                   capture_output=True, timeout=30)
    assert jobs() == {}


def test_twenty_receipts_wake_only_when_enabled(source, store, monkeypatch):
    proactive = importlib.import_module("proactive_source")
    receipt = importlib.import_module("receipts").Receipt
    account = source.source_account(URL)
    store.add(receipt("email", account, "c", "mail", "email:owner_thread", 3, NOW - 5, NOW + 99))
    store.add(receipt("email", account, "c", "quiet", "email:other", 0, NOW - 5, NOW + 99))
    store.add(receipt("email", source.source_account("https://other.example.test"), "c", "old-instance",
                      "email:owner_thread", 3, NOW - 5, NOW + 99))
    store.add(receipt("calendar", "another-account", "c", "foreign", "calendar:needs_response", 3, NOW - 5, NOW + 99))
    store.add(receipt("github", importlib.import_module("receipts").opaque("owner/repo"), "c", "pr",
                      "github:mention", 3, NOW - 5, NOW + 99))
    off = proactive.wake_accounts({"repos": ["owner/repo"]})
    on = proactive.wake_accounts({"repos": ["owner/repo"], "twenty": {"url": URL + "/"}})
    assert [row[0] for row in proactive.feed_signals(store.path, off, NOW)] == ["pr"]
    assert [row[0] for row in proactive.feed_signals(store.path, on, NOW)] == ["mail", "pr"]


def test_cursor_rows_are_written_only_when_they_move_or_age(source, store, acct):
    twenty = FakeTwenty()
    for minute in range(12):  # an hour of quiet 5-minute runs
        source.scan_mail(store, twenty, NOW + minute * 300, acct)
        source.scan_calendar(store, twenty, NOW + minute * 300, acct)
    assert len(receipts(store, "twenty_cursor")) == 2
    twenty.mail(1, uid(1), "INCOMING", NOW + 3700)
    source.scan_mail(store, twenty, NOW + 3800, acct)
    assert len(receipts(store, "twenty_cursor")) == 3
    source.scan_mail(store, twenty, NOW + 3800 + source.REFRESH + 1, acct)
    source.scan_calendar(store, twenty, NOW + 3800 + source.REFRESH + 1, acct)
    assert len(receipts(store, "twenty_cursor")) == 5


def test_answered_or_canceled_invites_stop_being_wake_candidates(source, store, acct):
    twenty = FakeTwenty()
    events, parts = twenty.tables["calendarEvents"], twenty.tables["calendarEventParticipants"]
    source.scan_calendar(store, twenty, NOW, acct)   # baseline
    events += [{"id": uid(n), "startsAt": stamp(NOW + 3600 * n), "isCanceled": False} for n in (1, 2, 3)]
    parts += [{"id": uid(10 + n), "calendarEventId": uid(n), "responseStatus": "NEEDS_ACTION",
               "workspaceMemberId": uid(99)} for n in (1, 2, 3)]
    source.scan_calendar(store, twenty, NOW + 60, acct)
    parts[0]["responseStatus"] = "ACCEPTED"
    events[1]["isCanceled"] = True
    source.scan_calendar(store, twenty, NOW + 120, acct)
    assert [row[2] for row in receipts(store, "calendar")] == [3]
    source.scan_calendar(store, twenty, NOW + 180, acct)   # answered invites do not come back
    assert [row[2] for row in receipts(store, "calendar")] == [3]


def test_an_invite_moved_away_and_back_can_wake_again(source, store, acct):
    twenty = FakeTwenty()
    events, parts = twenty.tables["calendarEvents"], twenty.tables["calendarEventParticipants"]
    source.scan_calendar(store, twenty, NOW, acct)
    events.append({"id": uid(1), "startsAt": stamp(NOW + 7200), "isCanceled": False})
    parts.append({"id": uid(11), "calendarEventId": uid(1), "responseStatus": "NEEDS_ACTION",
                  "workspaceMemberId": uid(99)})
    candidates = lambda: store_rows(store)  # noqa: E731
    source.scan_calendar(store, twenty, NOW + 60, acct)
    first = candidates()
    events[0]["startsAt"] = stamp(NOW + 10800)              # 1 p.m. becomes 2 p.m.
    source.scan_calendar(store, twenty, NOW + 120, acct)
    events[0]["startsAt"] = stamp(NOW + 7200)               # and back to 1 p.m.
    source.scan_calendar(store, twenty, NOW + 180, acct)
    assert candidates() == [(first[0][0], 3)]


def store_rows(store):
    with sqlite3.connect(store.path) as db:
        return db.execute("SELECT cursor, importance FROM receipts WHERE source='calendar' ORDER BY id").fetchall()


def test_incomplete_calendar_scan_retires_nothing(source, store, acct, monkeypatch):
    twenty = FakeTwenty(page=1)
    events, parts = twenty.tables["calendarEvents"], twenty.tables["calendarEventParticipants"]
    source.scan_calendar(store, twenty, NOW, acct)
    events += [{"id": uid(n), "startsAt": stamp(NOW + 3600 * n), "isCanceled": False} for n in (1, 2)]
    parts += [{"id": uid(10 + n), "calendarEventId": uid(n), "responseStatus": "NEEDS_ACTION",
               "workspaceMemberId": uid(99)} for n in (1, 2)]
    source.scan_calendar(store, twenty, NOW + 60, acct)
    monkeypatch.setattr(source, "MAX_PAGES", 1)    # the next scan sees only the first invite
    source.scan_calendar(store, twenty, NOW + 120, acct)
    assert [row[2] for row in receipts(store, "calendar")] == [3, 3]


def test_another_twenty_instance_starts_a_fresh_silent_baseline(source, store, acct):
    twenty = FakeTwenty()
    source.scan_mail(store, twenty, NOW - 300, acct)
    other = source.source_account("https://other.example.test")
    assert other != acct and source.source_account(URL + "/") == acct
    twenty.mail(1, uid(1), "INCOMING", NOW - 60)
    source.scan_mail(store, twenty, NOW, other)    # first sight of the new instance: no history read
    assert receipts(store, "email") == []
