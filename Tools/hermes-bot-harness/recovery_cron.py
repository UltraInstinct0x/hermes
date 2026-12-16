"""Install or remove the native PR 2b Recovery supervisor cron job for hermesbot."""
from __future__ import annotations

import argparse
import fcntl
import inspect
import json
import re
import shutil
import sys
from pathlib import Path

DIRECTORY = "recovery-supervisor"
JOB = "Recovery supervisor"
FILES = ("recovery.py", "supervisor.py", "work_routing.py")


def definition(interpreter: str | None = None) -> dict:
    return {
        "name": JOB, "schedule": "1m", "catch_up": False, "interpreter": interpreter or sys.executable,
        "prompt": "", "no_agent": True, "script": f"{DIRECTORY}/run.py",
        "deliver": "local", "failure_deliver": "origin",
    }


def _wrapper(agent: Path) -> str:
    return (
        "import sys\n"
        "from pathlib import Path\n"
        "here = Path(__file__).resolve().parent\n"
        f"sys.path.insert(0, {str(agent)!r})\n"
        "sys.path.insert(0, str(here))\n"
        "from supervisor import cron_main\n"
        "raise SystemExit(cron_main())\n"
    )


def manage(home: Path, agent: Path, *, remove: bool = False, interpreter: str | None = None) -> None:
    from cron import jobs
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    home, agent = Path(home).resolve(), Path(agent).resolve()
    scripts = home / "scripts"
    directory = scripts / DIRECTORY
    if scripts.is_symlink() or directory.is_symlink():
        raise ValueError("recovery supervisor scripts cannot be installed through symlinks")
    scripts.mkdir(mode=0o700, exist_ok=True)
    with (scripts / ".recovery-supervisor.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        token = set_hermes_home_override(home)
        try:
            entries = jobs.list_jobs(include_disabled=True)
            wanted_script = f"{DIRECTORY}/run.py"
            existing = None
            for job in entries:
                if job.get("script") == wanted_script:
                    if existing is not None:
                        raise ValueError("Ambiguous recovery supervisor cron job")
                    existing = job
            if remove:
                if existing is not None:
                    jobs.remove_job(existing["id"])
                if directory.exists():
                    shutil.rmtree(directory)
                return
            directory.mkdir(mode=0o700, exist_ok=True)
            here = Path(__file__).resolve().parent
            files = {name: (here / name).read_bytes() for name in FILES}
            files["run.py"] = _wrapper(agent).encode()
            for name, content in files.items():
                path = directory / name
                if path.is_symlink():
                    raise ValueError(f"Unexpected symlink in recovery supervisor scripts: {name}")
                if not path.exists() or path.read_bytes() != content:
                    staging = path.with_suffix(path.suffix + ".new")
                    with staging.open("xb") as handle:
                        handle.write(content)
                    staging.replace(path)
            desired = definition(interpreter)
            if existing is None:
                jobs.create_job(**desired)
            else:
                updates = {}
                for key, value in desired.items():
                    if key == "name":
                        continue
                    current = existing.get(key)
                    normalized = jobs.parse_schedule(value) if key == "schedule" else value
                    if current != normalized:
                        updates[key] = value
                if updates.get("prompt") == "" and not existing.get("prompt"):
                    updates.pop("prompt")
                if updates:
                    jobs.update_job(existing["id"], updates)
        finally:
            reset_hermes_home_override(token)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "remove"))
    parser.add_argument("--agent", type=Path, required=True)
    parser.add_argument("--profile-home", type=Path, required=True)
    parser.add_argument("--interpreter", default=sys.executable)
    args = parser.parse_args()
    home, agent = args.profile_home.resolve(), args.agent.resolve()
    if home.parts[-2:] != ("profiles", "hermesbot") or not (home / "config.yaml").is_file():
        parser.error("choose an existing hermesbot profile home")
    if not (agent / "hermes_cli" / "kanban_db.py").is_file():
        parser.error("--agent must point at a Hermes Agent checkout")
    sys.path.insert(0, str(agent))
    manage(home, agent, remove=args.action == "remove", interpreter=args.interpreter)
    print(f"Recovery supervisor {args.action} complete for {home}; no gateway restart.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
