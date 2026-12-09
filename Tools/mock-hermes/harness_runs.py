"""Hermes Neo: the box's `hermes-bot-harness` runs route, what each routine run did with its result (Tasks feed v2,
docs/neo-tasks.md §3). Shaped like its dashboard API (hermes-bot-app `box/hermes-bot-harness/dashboard/plugin_api.py`,
mounted at /api/plugins/hermes-bot-harness/):

  GET runs?bot=<profile>&since=<epoch>&limit=<n> -> {ok, bot, since, limit, runs: [...], jobs: [...]}

  - runs[]: execution_id, job_id, session_id, status, delivery_outcome, started_at, finished_at; newest first.
    `since` defaults to two days ago and goes back seven days at most; `limit` is 1 to 200, default 50.
  - jobs[]: job_id, set_by_bot (the job carries an `origin`), local_only (its deliver lane is `local`), for every
    routine the profile lists.
  - Refusals: 400 "'<name>' is not a valid profile name." , 404 "Profile '<name>' does not exist.", 422 for a
    `since` or `limit` that isn't a number (FastAPI's shape). Without the plugin, FastAPI's 404 "Not Found".

The runs are the Bots' seeded routine runs (search.py), read through their own runs routes, so the two agree. Each
seeded run is paired with an outcome below by its routine and what it said, covering every outcome Hermes books.
Seeded runs are `cron_<job>_<time>` sessions; the route names them as it names a unified-runtime run's session,
except the digest's run yesterday, left without one as a run from before the unified runtime is, so the app
pairs it by time. The Lisbon check (`job_flight`) is the follow-up Research Buddy set for itself.

Switch: POST /api/mock/harness-runs {"installed": bool}; GET it for the Bots asked, in order.
"""

import hashlib
import re
import threading
import time

PREFIX = "/api/plugins/hermes-bot-harness/"
LOCK = threading.Lock()
STATE = {"installed": True}
CALLS = []
B = {}
PROFILE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

# (job id, the start of what the run said or its error, delivery outcome, ledger status, session known)
OUTCOMES = [
    ("job_digest", "Three new papers", "delivered", "completed", True),
    ("job_digest", "Two new papers", "failed", "completed", False),
    ("job_digest", "[SILENT]", "suppressed", "completed", True),
    ("job_watch", "MLX 0.31", "queued", "completed", True),
    ("job_disks", "tank 71%", "delivered", "completed", True),
    # The failure notice was held back: the owner acknowledged that the NAS is down.
    ("job_disks", "The NAS didn't answer", "suppressed_acked", "failed", True),
    ("job_reading", "The reading list folder", "not_configured", "failed", True),
    ("job_porto", "TP1950", "delivered", "completed", True),
]
SET_BY_BOT = {"job_flight"}


def number(query, key):
    raw = (query.get(key) or [None])[0]
    if raw in (None, ""):
        return None, None
    try:
        return float(raw), None
    except ValueError:
        kind = "int_parsing" if key == "limit" else "float_parsing"
        return None, (422, {"detail": [{"type": kind, "loc": ["query", key], "input": raw,
                                        "msg": f"Input should be a valid {'integer' if key == 'limit' else 'number'}"}]})


def said(sid, run):
    messages = B["STORED"].get(sid, {}).get("messages", [])
    reply = next((m.get("content") or "" for m in reversed(messages) if m.get("role") == "assistant"), "")
    return reply or run.get("error") or ""


def executions(profile):
    """The profile's routine runs as ledger rows: its listed routines' runs, then its removed routines' sessions."""
    rows = []
    jobs = B["CRON"].get(profile, {})
    seen = set()
    for job_id in jobs:
        route = B["HTTP_ROUTES"].get(("GET", f"/api/cron/jobs/{job_id}/runs"))
        _, body = route({"limit": ["100"]}, {}) if route else (200, {"runs": []})
        for run in body.get("runs", []):
            if run.get("profile") not in (None, profile):
                continue
            seen.add(run["id"])
            rows.append((job_id, run["id"], run))
    for sid, stored in B["STORED"].items():
        match = re.fullmatch(r"cron_(.+)_\d{8}_\d{6}", sid)
        if stored.get("profile") == profile and match and sid not in seen and match.group(1) not in jobs:
            rows.append((match.group(1), sid, {"started_at": stored.get("started_at"), "ended_at": stored.get("ended_at")}))
    answers = []
    for job_id, sid, run in rows:
        text = said(sid, run)
        pick = next((o for o in OUTCOMES if o[0] == job_id and text.startswith(o[1])), None)
        if pick is None or run.get("started_at") is None:
            continue
        _, _, outcome, status, known = pick
        # The ledger claims a moment before the run's session starts.
        answers.append({"execution_id": hashlib.sha1(sid.encode()).hexdigest()[:32], "job_id": job_id,
                        "session_id": sid if known else None, "status": status, "delivery_outcome": outcome,
                        "started_at": run["started_at"] - 2, "finished_at": run.get("ended_at")})
    return sorted(answers, key=lambda row: row["started_at"], reverse=True)


def runs(query, body):
    with LOCK:
        installed = STATE["installed"]
    if not installed:
        return 404, {"detail": "Not Found"}
    name = ((query.get("bot") or [""])[0] or "default").strip()
    name = "default" if name.casefold() == "default" else name.lower()
    with LOCK:
        CALLS.append(name)
    if name != "default" and not PROFILE_ID.match(name):
        return 400, {"detail": f"{name!r} is not a valid profile name."}
    since, refused = number(query, "since")
    if refused:
        return refused
    limit, refused = number(query, "limit")
    if refused:
        return refused
    if name not in B["PROFILES"]:
        return 404, {"detail": f"Profile '{name}' does not exist."}
    now = time.time()
    since = now - 2 * 86400 if since is None else max(since, now - 7 * 86400)
    limit = max(1, min(int(limit or 50), 200))
    rows = [row for row in executions(name) if row["started_at"] >= since][:limit]
    jobs = [{"job_id": job_id, "set_by_bot": job_id in SET_BY_BOT,
             "local_only": (job.get("deliver") or "local") == "local"}
            for job_id, job in B["CRON"].get(name, {}).items()]
    return 200, {"ok": True, "bot": name, "since": since, "limit": limit, "runs": rows, "jobs": jobs}


def mock_switch(query, body):
    with LOCK:
        if "installed" in (body or {}):
            STATE["installed"] = bool(body["installed"])
        return 200, {"ok": True, **STATE}


def mock_log(query, body):
    with LOCK:
        return 200, {"calls": list(CALLS), **STATE}


def install(backend_globals):
    global B
    B = backend_globals
    B["HTTP_ROUTES"][("GET", PREFIX + "runs")] = runs
    B["HTTP_ROUTES"][("POST", "/api/mock/harness-runs")] = mock_switch
    B["HTTP_ROUTES"][("GET", "/api/mock/harness-runs")] = mock_log
