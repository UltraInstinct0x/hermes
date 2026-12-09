"""The Tasks feed's runs route (dashboard/plugin_api.py) against a temporary Hermes root: the ledger, the run
sessions' admissions and jobs.json built here in the shapes Hermes eb729a56 writes. Never a real ~/.hermes."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 9, 18, 0, tzinfo=timezone(timedelta(hours=3)))


def _load():
    spec = importlib.util.spec_from_file_location("hermes_bot_harness_runs_api", ROOT / "dashboard" / "plugin_api.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


api = _load()

# cron/executions.py `_initialize_schema` at eb729a56 (the columns the route reads, and the ones it must not).
LEDGER_SQL = """CREATE TABLE executions (
    id TEXT PRIMARY KEY, job_id TEXT NOT NULL, source TEXT NOT NULL, process_id TEXT NOT NULL, pid INTEGER NOT NULL,
    process_started_at INTEGER, status TEXT NOT NULL, handoff_pending INTEGER NOT NULL DEFAULT 0,
    handoff_started_at REAL, claimed_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, error TEXT,
    delivery_outcome TEXT, scheduled_instant TEXT, progress_at TEXT)"""
# persistence/sqlite/_schema_ddl.py at eb729a56, trimmed to what the route reads.
ADMISSIONS_SQL = """CREATE TABLE session_admissions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, admission_id TEXT NOT NULL UNIQUE, request_id TEXT NOT NULL,
    principal_id TEXT NOT NULL, target_session_id TEXT NOT NULL, lineage_json TEXT NOT NULL DEFAULT '{}',
    payload_json TEXT NOT NULL DEFAULT '{}', payload_digest TEXT NOT NULL DEFAULT '', intent TEXT NOT NULL DEFAULT 'queue',
    status TEXT NOT NULL DEFAULT 'terminal', outcome TEXT)"""


def iso(minutes_ago: float, tz=NOW.tzinfo) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).astimezone(tz).isoformat()


def add_run(db: sqlite3.Connection, exec_id: str, job: str, minutes_ago: float, status="completed", outcome=None,
            error=None, tz=NOW.tzinfo):
    db.execute("INSERT INTO executions (id, job_id, source, process_id, pid, status, claimed_at, started_at, finished_at,"
               " error, delivery_outcome) VALUES (?, ?, 'builtin', 'p', 1, ?, ?, ?, ?, ?, ?)",
               (exec_id, job, status, iso(minutes_ago, tz), iso(minutes_ago - 0.05, tz),
                None if status in ("claimed", "running") else iso(minutes_ago - 1, tz), error, outcome))


def admit(db: sqlite3.Connection, job: str, exec_id: str, session: str, principal="cron-owner"):
    db.execute("INSERT INTO session_admissions (admission_id, request_id, principal_id, target_session_id)"
               " VALUES (?, ?, ?, ?)", (f"adm-{exec_id}-{session}", f"cron:{job}:{exec_id}", principal, session))


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A Hermes root with the `researcher` profile: every delivery outcome, a run still going, one run whose
    session predates the unified runtime, and jobs set from a chat, the dashboard and the CLI."""
    root = tmp_path / "hermes"
    home = root / "profiles" / "researcher"
    (home / "cron").mkdir(parents=True)
    (root / "cron").mkdir(parents=True)
    monkeypatch.setattr(api, "_root", lambda: root)
    ledger = sqlite3.connect(home / "cron" / "executions.db")
    ledger.execute(LEDGER_SQL)
    add_run(ledger, "e_sent", "digest", 30, outcome="delivered")
    add_run(ledger, "e_quiet", "digest", 90, outcome="suppressed")
    add_run(ledger, "e_bounced", "digest", 150, outcome="failed")
    add_run(ledger, "e_acked", "disks", 200, status="failed", outcome="suppressed_acked",
            error="ssh nas.local: password for owner@nas rejected")
    add_run(ledger, "e_queued", "flight", 20, outcome="queued")
    add_run(ledger, "e_nowhere", "notes", 40, outcome="not_configured")
    add_run(ledger, "e_live", "digest", 2, status="running")
    # Stamped in another zone: compared as instants, not text.
    add_run(ledger, "e_utc", "digest", 10, outcome="delivered", tz=timezone.utc)
    add_run(ledger, "e_old", "digest", 4 * 24 * 60, outcome="delivered")
    ledger.commit()
    ledger.close()
    state = sqlite3.connect(home / "state.db")
    state.execute(ADMISSIONS_SQL)
    for job, exec_id in (("digest", "e_sent"), ("digest", "e_quiet"), ("digest", "e_live"), ("flight", "e_queued")):
        admit(state, job, exec_id, f"local-{exec_id}")
    # A later admission of the same run (a retry into another session) doesn't replace the first.
    admit(state, "digest", "e_sent", "local-e_sent-retry")
    # Another principal's admission with a cron-looking request id is not a run's session.
    admit(state, "disks", "e_acked", "local-not-a-run", principal="owner")
    state.commit()
    state.close()
    (home / "cron" / "jobs.json").write_text(json.dumps({"jobs": [
        {"id": "digest", "name": "Daily digest", "prompt": "secret prompt", "deliver": "bot-chat", "origin": None},
        {"id": "flight", "name": "Check the flight", "prompt": "Check XX1234", "deliver": "origin",
         "origin": {"platform": "telegram", "chat_id": "123456789", "chat_name": "Goku", "thread_id": None}},
        {"id": "notes", "name": "Notes", "prompt": "x", "deliver": "local", "origin": None},
        {"id": "disks", "name": "Disks", "prompt": "x", "deliver": ["telegram", "discord"]},
        {"id": "blank", "name": "No lane", "prompt": "x", "deliver": ""},
        {"name": "no id"},
    ], "updated_at": iso(0)}))
    return SimpleNamespace(root=root, home=home, now=NOW.timestamp())


def answer(box, bot="researcher", since=None, limit=None):
    return api.runs(bot, since, limit, now=box.now)


def test_each_run_carries_its_outcome_and_session(box):
    body = answer(box, since=box.now - 86400)
    by_id = {row["execution_id"]: row for row in body["runs"]}
    assert set(by_id) == {"e_sent", "e_quiet", "e_bounced", "e_acked", "e_queued", "e_nowhere", "e_live", "e_utc"}
    assert {k: by_id[k]["delivery_outcome"] for k in by_id} == {
        "e_sent": "delivered", "e_quiet": "suppressed", "e_bounced": "failed", "e_acked": "suppressed_acked",
        "e_queued": "queued", "e_nowhere": "not_configured", "e_live": None, "e_utc": "delivered"}
    assert by_id["e_sent"]["session_id"] == "local-e_sent"
    assert by_id["e_live"] == {"execution_id": "e_live", "job_id": "digest", "status": "running",
                               "delivery_outcome": None, "started_at": pytest.approx(box.now - 2 * 60 + 3),
                               "finished_at": None, "session_id": "local-e_live"}
    assert by_id["e_acked"]["status"] == "failed" and by_id["e_acked"]["session_id"] is None
    assert by_id["e_bounced"]["session_id"] is None
    assert by_id["e_sent"]["finished_at"] == pytest.approx(box.now - 29 * 60)
    assert body["bot"] == "researcher" and body["ok"] is True


def test_newest_first_by_instant_whatever_the_offset(box):
    order = [row["execution_id"] for row in answer(box, since=box.now - 86400)["runs"]]
    assert order[:4] == ["e_live", "e_utc", "e_queued", "e_sent"]


def test_jobs_say_who_set_them_and_whether_anything_is_sent(box):
    jobs = {job["job_id"]: job for job in answer(box)["jobs"]}
    assert jobs == {
        "digest": {"job_id": "digest", "set_by_bot": False, "local_only": False},
        "flight": {"job_id": "flight", "set_by_bot": True, "local_only": False},
        "notes": {"job_id": "notes", "set_by_bot": False, "local_only": True},
        "disks": {"job_id": "disks", "set_by_bot": False, "local_only": False},
        "blank": {"job_id": "blank", "set_by_bot": False, "local_only": True},
    }


def test_nothing_private_leaves(box):
    text = json.dumps(answer(box, since=box.now - 86400))
    for private in ("secret prompt", "XX1234", "123456789", "Goku", "nas.local", "password", "telegram", "bot-chat",
                    "local-not-a-run", "local-e_sent-retry"):
        assert private not in text
    run_keys = {key for row in answer(box)["runs"] for key in row}
    assert run_keys == {"execution_id", "job_id", "session_id", "status", "delivery_outcome", "started_at", "finished_at"}


def test_the_window_and_the_limit_are_bounded(box):
    assert "e_old" not in {row["execution_id"] for row in answer(box)["runs"]}, "two days by default"
    # Asking for a month gets a week at most.
    body = answer(box, since=0)
    assert body["since"] == pytest.approx(box.now - api.SINCE_MAX_S)
    assert "e_old" in {row["execution_id"] for row in body["runs"]}
    assert len(answer(box, limit=3)["runs"]) == 3
    assert answer(box, limit=10_000)["limit"] == api.RUNS_LIMIT_MAX
    assert answer(box, limit=0)["limit"] == api.RUNS_LIMIT_DEFAULT
    assert answer(box, limit=-5)["limit"] == 1


def test_jobs_are_bounded_and_the_runs_jobs_come_first(box, monkeypatch):
    monkeypatch.setattr(api, "JOBS_MAX", 2)
    assert [job["job_id"] for job in answer(box, since=box.now - 25 * 60)["jobs"]] == ["digest", "flight"]
    assert [job["job_id"] for job in api.read_jobs(box.home, ["notes", "gone"])] == ["notes", "digest"]


def test_reads_never_write(box):
    files = sorted(p for p in box.home.rglob("*") if p.is_file())
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    answer(box)
    after = sorted(p for p in box.home.rglob("*") if p.is_file())
    assert after == files, "no journal, WAL or new file"
    assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in after} == before


def test_the_connection_refuses_writes(box):
    conn = api._open_ro(box.home / "cron" / "executions.db")
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM executions")
    finally:
        conn.close()


def test_the_default_profile_is_the_root(box):
    ledger = sqlite3.connect(box.root / "cron" / "executions.db")
    ledger.execute(LEDGER_SQL)
    add_run(ledger, "e_root", "morning", 5, outcome="delivered")
    ledger.commit()
    ledger.close()
    for bot in (None, "", "default", "Default"):
        body = answer(box, bot=bot)
        assert body["bot"] == "default"
        assert [row["execution_id"] for row in body["runs"]] == ["e_root"]
        assert body["jobs"] == []


def test_names_are_checked_like_hermes(box):
    for bad in ("../researcher", "a/b", "-x", "x" * 65, "re searcher", "hermes/../researcher"):
        with pytest.raises(api.RunsError) as caught:
            answer(box, bot=bad)
        assert caught.value.status == 400
    with pytest.raises(api.RunsError) as caught:
        answer(box, bot="nobody")
    assert (caught.value.status, str(caught.value)) == (404, "Profile 'nobody' does not exist.")
    assert answer(box, bot=" Researcher ")["bot"] == "researcher"


def test_a_profile_that_never_ran_a_routine_has_no_runs(box):
    (box.root / "profiles" / "fresh").mkdir()
    assert answer(box, bot="fresh") | {"since": 0} == {"ok": True, "bot": "fresh", "since": 0,
                                                        "limit": api.RUNS_LIMIT_DEFAULT, "runs": [], "jobs": []}


def test_older_stores_read_as_unknown_not_as_errors(box):
    (box.home / "state.db").unlink()
    ledger = sqlite3.connect(box.home / "cron" / "executions.db")
    ledger.execute("ALTER TABLE executions DROP COLUMN delivery_outcome")
    ledger.commit()
    ledger.close()
    rows = answer(box)["runs"]
    assert rows and all(row["delivery_outcome"] is None and row["session_id"] is None for row in rows)
    sqlite3.connect(box.home / "state.db").close()  # an empty store, no admissions table yet
    assert answer(box)["runs"]
    (box.home / "cron" / "executions.db").unlink()
    sqlite3.connect(box.home / "cron" / "executions.db").close()
    assert answer(box)["runs"] == []


def test_a_jobs_file_hermes_auto_repaired_to_a_list_still_reads(box):
    (box.home / "cron" / "jobs.json").write_text(json.dumps([{"id": "digest", "origin": {"platform": "discord"}}]))
    assert answer(box)["jobs"] == [{"job_id": "digest", "set_by_bot": True, "local_only": True}]


def test_an_unreadable_store_is_a_503_without_details(box):
    (box.home / "cron" / "executions.db").write_bytes(b"not a database" * 100)
    with pytest.raises(api.RunsError) as caught:
        answer(box)
    assert caught.value.status == 503 and "DatabaseError" in str(caught.value)
    (box.home / "cron" / "executions.db").unlink()
    (box.home / "cron" / "jobs.json").write_text("{not json")
    with pytest.raises(api.RunsError) as caught:
        answer(box)
    assert caught.value.status == 503


def test_the_route_answers_refusals_as_http_errors(box, monkeypatch):
    from fastapi import HTTPException, Response

    response = Response()
    monkeypatch.setattr(api.time, "time", lambda: box.now)
    body = api.get_runs(response, bot="researcher", since=box.now - 3600, limit=2)
    assert len(body["runs"]) == 2 and response.headers["Cache-Control"] == "no-store"
    with pytest.raises(HTTPException) as caught:
        api.get_runs(Response(), bot="nobody")
    assert caught.value.status_code == 404 and caught.value.headers == api.NO_STORE


def test_the_route_is_mounted_where_the_app_calls_it():
    assert json.loads((ROOT / "dashboard" / "manifest.json").read_text())["name"] == "hermes-bot-harness"
    routes = getattr(api.router, "routes", [])
    paths = {getattr(route, "path", None) for route in routes} | {key[1] for key in routes if isinstance(key, tuple)}
    assert "/runs" in paths


def test_enabling_the_plugin_in_the_root_arms_no_hooks(tmp_path, monkeypatch):
    """The routes need the harness in the root's plugins.enabled; its hooks must stay hermesbot's alone."""
    spec = importlib.util.spec_from_file_location("harness_root_check", ROOT / "__init__.py",
                                                  submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    root = tmp_path / "hermes"
    root.mkdir()
    hooks = {}
    for profile, home in (("default", root), ("hermesbot", root), ("researcher", root / "profiles" / "researcher")):
        monkeypatch.setitem(sys.modules, "hermes_constants", SimpleNamespace(
            get_hermes_home=lambda home=home: home, get_default_hermes_root=lambda **kw: root))
        ctx = SimpleNamespace(profile_name=profile, get_config=lambda key, default=None: default,
                              register_hook=hooks.__setitem__, on_unload=lambda fn: None)
        assert module.register(ctx) is None
    assert hooks == {}


def test_over_http_with_fastapi(box, monkeypatch):
    """Query parsing and status codes as `hermes serve` mounts the router (only where FastAPI is installed)."""
    fastapi = pytest.importorskip("fastapi")
    testclient = pytest.importorskip("fastapi.testclient")
    if not hasattr(fastapi, "FastAPI"):
        pytest.skip("the FastAPI stand-in is installed")
    app = fastapi.FastAPI()
    app.include_router(api.router, prefix="/api/plugins/hermes-bot-harness")
    monkeypatch.setattr(api.time, "time", lambda: box.now)
    client = testclient.TestClient(app)
    reply = client.get("/api/plugins/hermes-bot-harness/runs",
                       params={"bot": "researcher", "since": box.now - 3600, "limit": 3})
    assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
    assert [row["execution_id"] for row in reply.json()["runs"]] == ["e_live", "e_utc", "e_queued"]
    reply = client.get("/api/plugins/hermes-bot-harness/runs", params={"bot": "nobody"})
    assert (reply.status_code, reply.json()) == (404, {"detail": "Profile 'nobody' does not exist."})
    assert client.get("/api/plugins/hermes-bot-harness/runs", params={"bot": "../x"}).status_code == 400
    assert client.get("/api/plugins/hermes-bot-harness/runs", params={"limit": "many"}).status_code == 422
