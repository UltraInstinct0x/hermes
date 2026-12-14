"""The JSON command used by Neo's Routines screen."""

import json
import logging
from threading import Lock

log = logging.getLogger(__name__)
_lock = Lock()
_fields = ("id", "title", "description", "source", "dedup_key", "status", "created_at")


def _failure(error):
    return {"ok": False, "error": error}


def _run(command, arguments):
    if command == "list":
        seed = arguments.get("seed", True)
        if not isinstance(seed, bool):
            return _failure("invalid_arguments")
        from cron import suggestion_catalog, suggestions

        if seed:
            suggestion_catalog.seed_catalog_suggestions()
        return {"ok": True, "suggestions": [
            {**{field: row[field] for field in _fields}, "schedule": row["job_spec"].get("schedule", "")}
            for row in suggestions.list_pending()
        ]}

    if command not in ("accept", "dismiss"):
        return _failure("unknown_command")
    ref = arguments.get("id")
    if not isinstance(ref, str) or not ref.strip():
        return _failure("invalid_arguments")
    from cron import suggestions

    if command == "accept":
        if "origin" in arguments:
            origin = arguments["origin"]
            if not isinstance(origin, dict):
                return _failure("invalid_arguments")
            job = suggestions.accept_suggestion(ref, origin=origin)
        else:
            job = suggestions.accept_suggestion(ref)
            if job is not None and job.get("deliver") == "origin" and not job.get("origin"):
                from cron.jobs import update_job

                job = update_job(job["id"], {"deliver": "local"})
        return {"ok": True, "job": job} if job is not None else _failure("not_found")
    return {"ok": True, "dismissed": True} if suggestions.dismiss_suggestion(ref) else _failure("not_found")


def handle_command(raw_args: str) -> str:
    try:
        parts = raw_args.split(maxsplit=1)
        arguments = json.loads(parts[1]) if len(parts) == 2 else {}
    except (AttributeError, TypeError, ValueError, RecursionError):
        return json.dumps(_failure("invalid_arguments"))
    if not parts or not isinstance(arguments, dict):
        return json.dumps(_failure("invalid_arguments"))
    try:
        with _lock:
            return json.dumps(_run(parts[0], arguments))
    except Exception as error:
        log.warning("Routines suggestions command failed: %s", type(error).__name__)
        return json.dumps(_failure("unavailable" if isinstance(error, ImportError) else "internal_error"))
