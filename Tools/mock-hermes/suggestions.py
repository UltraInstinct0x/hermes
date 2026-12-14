"""Neo's optional `/neo-suggestions` plugin, backed by the mock gateway's jobs."""

import json
import uuid
from threading import Lock

CATALOG = (
    ("daily-briefing", "Daily briefing", "Start the morning with your calendar, weather, and urgent items.", "0 8 * * *"),
    ("important-mail-monitor", "Important-mail monitor", "Check your inbox and only surface mail that needs attention.", "every 30m"),
    ("weekly-review", "Weekly review", "Recap what got done, what's still open, and what's coming up.", "0 18 * * 0"),
    ("standup-reminder", "Workday start reminder", "Start the workday with your agenda and top priorities.", "0 9 * * 1-5"),
)
CREATED_AT = "2026-10-12T09:00:00+02:00"


def install(backend, gateway):
    methods = backend["METHODS"]
    original_dispatch = methods["command.dispatch"]
    lock = Lock()
    rows = {}

    def add(key, title, description, schedule, source):
        rows.setdefault(key, {"id": key, "title": title, "description": description, "schedule": schedule,
                              "source": source, "dedup_key": f"{source}:{key}", "status": "pending",
                              "created_at": CREATED_AT})

    add("notes-digest", "Meeting notes digest", "Summarize the day's meeting notes and action items.",
        "0 17 * * 1-5", "blueprint")

    def run(arg):
        parts = arg.split(maxsplit=1)
        try:
            args = json.loads(parts[1]) if len(parts) == 2 else {}
        except (ValueError, RecursionError):
            args = None
        if not parts or not isinstance(args, dict):
            return {"ok": False, "error": "invalid_arguments"}
        command = parts[0]
        if command == "list":
            seed = args.get("seed", True)
            if not isinstance(seed, bool):
                return {"ok": False, "error": "invalid_arguments"}
            if seed:
                for entry in CATALOG:
                    add(*entry, source="catalog")
            return {"ok": True, "suggestions": [item for item in rows.values() if item["status"] == "pending"]}
        if command not in ("accept", "dismiss"):
            return {"ok": False, "error": "unknown_command"}
        ref = args.get("id")
        if not isinstance(ref, str) or not ref.strip():
            return {"ok": False, "error": "invalid_arguments"}
        row = rows.get(ref)
        if not row or (command == "accept" and row["status"] != "pending"):
            return {"ok": False, "error": "not_found"}
        if command == "dismiss":
            row["status"] = "dismissed"
            return {"ok": True, "dismissed": True}
        job_id = uuid.uuid4().hex[:12]
        schedule = row["schedule"]
        job = {"id": job_id, "name": row["title"], "prompt": row["description"], "schedule_display": schedule,
               "schedule": {"kind": "interval" if schedule.startswith("every ") else "cron", "display": schedule},
               "state": "scheduled", "enabled": True, "repeat": {"times": None, "completed": 0},
               "created_at": CREATED_AT, "next_run_at": "2026-10-13T09:00:00+02:00", "deliver": "local"}
        gateway.JOBS[job_id] = job
        row["status"] = "accepted"
        return {"ok": True, "job": job}

    def dispatch(params):
        if (params.get("name") or "").lstrip("/") != "neo-suggestions":
            return original_dispatch(params)
        with lock:
            output = json.dumps(run(params.get("arg") or ""))
        return {"type": "exec" if backend["CONFIG"].get("session_authority") else "plugin", "output": output}

    methods["command.dispatch"] = dispatch
