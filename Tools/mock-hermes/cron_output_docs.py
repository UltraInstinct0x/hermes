"""Hermes Neo: what Tasks reads beyond the runs route (docs/neo-tasks.md §2, §4a), shaped like the pinned Hermes
Agent `eb729a56`.

- `GET /api/cron/jobs/{id}?profile=<name>`: the job with `_annotate_cron_job`'s fields (`profile`, `profile_name`,
  `hermes_home`, `is_default_profile`, `scheduler_heartbeat_age_s`), as `hermes_cli/web_routers/cron.py` answers it.
  A profile hint that doesn't hold the job still finds it (`_job_owner_profile`); 404 "Job not found" otherwise,
  404 "Profile '<name>' does not exist." for an unknown profile, 400 for a name that isn't a profile id.
- `GET /api/fs/read-text?path=&profile=` for a script-only routine's output docs, the files search.py's runs rows
  name (`<home>/cron/output/<job>/<%Y-%m-%d_%H-%M-%S>.md`, `cron/jobs.py` `save_job_output`), with the route's own
  rules (`hermes_cli/web_routers/files.py` `fs_read_text`, `_fs_regular_file`): 400 "Path is required" or
  "Invalid path" (a NUL), the profile checked as above, 403 "Path is outside the managed read boundary" on a
  locked deployment (switch below), 403 "Access to sensitive files is not allowed", 404 "File not found",
  400 "Path points to a directory", 413 "File too large" past 64 MB, and the first 512 KB with `truncated`.
  Paths resolve `..` first, as `Path.resolve` does. Any other path goes to the Inspector's handler.
- A Discord conversation in Research Buddy's profile this morning (`source: discord`, as a gateway platform
  session is stored), so Tasks can be checked to leave chats out.

Switch: POST /api/mock/cron-output-docs {"locked": bool} (a deployment whose files root is locked elsewhere, as
`HERMES_DASHBOARD_FILES_ROOT` makes one); GET it for the doc paths read, in order.
"""

import posixpath
import re
import threading
import time

LOCK = threading.Lock()
STATE = {"locked": False}
READS = []
B = {}
PROFILE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
SOURCE_MAX_BYTES = 64 * 1024 * 1024  # _FS_TEXT_SOURCE_MAX_BYTES
PREVIEW_MAX_BYTES = 512 * 1024       # _FS_TEXT_PREVIEW_MAX_BYTES
SENSITIVE_NAMES = {".env", ".envrc", "auth.json", "auth.lock", "credentials", "config.yaml", "vault.key"}
SENSITIVE_DIRS = ("mcp-tokens", "pairing", "vault")


def install(backend_globals):
    global B
    B = backend_globals
    previous = B["HTTP_ROUTES"].get(("GET", "/api/fs/read-text"))
    B["HTTP_ROUTES"][("GET", "/api/fs/read-text")] = lambda q, b: read_text(q, b, previous)
    B["PATTERN_ROUTES"].append(("GET", re.compile(r"/api/cron/jobs/([^/]+)"), cron_job))
    B["HTTP_ROUTES"][("POST", "/api/mock/cron-output-docs")] = switch
    B["HTTP_ROUTES"][("GET", "/api/mock/cron-output-docs")] = lambda q, b: (200, {"reads": list(READS), **STATE})
    seed_discord_chat()


def seed_discord_chat():
    now, add_session, add_message = B["NOW"], B["add_session"], B["add_message"]
    chat = add_session("researcher", "#papers · weekend reading", source="discord", started=now - 40 * 60)
    add_message(chat, "user", "Anything worth reading this weekend?", now - 40 * 60)
    add_message(chat, "assistant", "Two: the speculative decoding preprint and the 4-bit KV cache paper.", now - 40 * 60 + 12)
    B["STORED"][chat]["ended_at"] = now - 40 * 60 + 12


def q(query, name):
    return (query.get(name) or [""])[0]


def home_of(profile):
    return B["PROFILES"][profile]["path"]


def profile_home(raw):
    """`_cron_profile_home`: (name, home) or an error answer."""
    name = (raw or "default").strip().lower() or "default"
    if name != "default" and not PROFILE_ID.match(name):
        return None, (400, {"detail": f"{name!r} is not a valid profile name."})
    if name not in B["PROFILES"]:
        return None, (404, {"detail": f"Profile '{name}' does not exist."})
    return name, None


def gateway_jobs():
    gateway = (B.get("GATEWAY") or [None])[0]
    return getattr(gateway, "JOBS", {}) if gateway else {}


def cron_job(match, query, body):
    job_id = match.group(1)
    hint = q(query, "profile")
    if hint:
        _, refused = profile_home(hint)
        if refused:
            return refused
    owners = [hint.strip().lower()] if hint else []
    owners += [name for name in B["CRON"] if name not in owners]
    for owner in owners:
        job = B["CRON"].get(owner, {}).get(job_id)
        if job:
            return 200, annotated(job, owner)
    job = gateway_jobs().get(job_id)
    if job:  # the gateway's own jobs live in the default profile's store
        return 200, annotated({"id": job_id, **job}, "default")
    return 404, {"detail": "Job not found"}


def annotated(job, profile):
    return {**job, "profile": profile, "profile_name": profile, "hermes_home": home_of(profile),
            "is_default_profile": profile == "default", "scheduler_heartbeat_age_s": 4.0}


def docs_by_path():
    """Every seeded doc by its absolute path under its profile's home; the gateway's under the default one."""
    out = {}
    for (profile, job_id, stem), text in (B.get("SCRIPT_OUTPUT_DOCS") or {}).items():
        out[f"{home_of(profile or 'default')}/cron/output/{job_id}/{stem}.md"] = text
    return out


def sensitive(path):
    parts = [p.lower() for p in path.split("/") if p]
    name = parts[-1] if parts else ""
    return name in SENSITIVE_NAMES or name.startswith(".env.") or any(p in SENSITIVE_DIRS for p in parts)


def read_text(query, body, previous):
    raw = q(query, "path").strip()
    if not raw:
        return 400, {"detail": "Path is required"}
    if "\0" in raw:
        return 400, {"detail": "Invalid path"}
    if q(query, "profile"):
        _, refused = profile_home(q(query, "profile"))
        if refused:
            return refused
    path = posixpath.normpath(raw) if raw.startswith("/") else raw
    docs = docs_by_path()
    folders = {posixpath.dirname(p) for p in docs}
    under_cron = any(path == home + "/cron/output" or path.startswith(home + "/cron/output/")
                     for home in (p["path"] for p in B["PROFILES"].values()))
    if not under_cron:
        return previous(query, body) if previous else (404, {"detail": "File not found"})
    with LOCK:
        READS.append(path)
        locked = STATE["locked"]
    if locked:
        return 403, {"detail": "Path is outside the managed read boundary"}
    if sensitive(path):
        return 403, {"detail": "Access to sensitive files is not allowed"}
    if path in folders or path.endswith("/cron/output"):
        return 400, {"detail": "Path points to a directory"}
    text = docs.get(path)
    if text is None:
        return 404, {"detail": "File not found"}
    data = text.encode()
    if len(data) > SOURCE_MAX_BYTES:
        return 413, {"detail": "File too large"}
    head = data[:PREVIEW_MAX_BYTES]
    return 200, {"binary": b"\0" in head[:4096], "byteSize": len(data), "language": "markdown",
                 "mimeType": "text/markdown", "path": path, "text": head.decode("utf-8", errors="replace"),
                 "truncated": len(data) > PREVIEW_MAX_BYTES}


def switch(query, body):
    body = body or {}
    with LOCK:
        if "locked" in body:
            STATE["locked"] = bool(body["locked"])
        if body.get("clear"):
            READS.clear()
    return 200, dict(STATE)
