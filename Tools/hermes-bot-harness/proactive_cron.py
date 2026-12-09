"""Install or remove the native S35 cron jobs for hermesbot."""
from __future__ import annotations

import argparse
import fcntl
import inspect
import json
import re
import shutil
import sys
from pathlib import Path

from proactive_source import REPO

DIRECTORY = "s35-proactive"
GITHUB = "S35 GitHub reconciler"
TWENTY = "S35 Twenty reconciler"
WAKE = "S35 proactive wake"
PROMPT = ("Script Output's claimed list contains opaque receipt IDs and trusted reason codes. "
          "Report only the claimed reasons, not the monitor snapshot or diff, in one short note, "
          "without inventing details or taking action. "
          "If there is nothing useful to report, reply [SILENT].")


def definitions(twenty=False):
    base = {"schedule": "5m", "catch_up": False, "interpreter": sys.executable}
    jobs = {
        GITHUB: {**base, "prompt": "", "no_agent": True, "script": f"{DIRECTORY}/github.py",
                 "deliver": "local", "failure_deliver": "origin"},
        WAKE: {**base, "prompt": PROMPT, "no_agent": False, "script": f"{DIRECTORY}/claim.py",
               "monitor_script": f"{DIRECTORY}/monitor.py", "deliver": "inbox",
               "enabled_toolsets": [], "failure_deliver": "local"},
    }
    if twenty:
        jobs[TWENTY] = {**base, "prompt": "", "no_agent": True, "script": f"{DIRECTORY}/twenty.py",
                        "deliver": "local", "failure_deliver": "origin"}
    return jobs


def manage(home, agent, repos, board, remove=False, twenty=None):
    from cron import jobs
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    scripts = home / "scripts"
    directory = scripts / DIRECTORY
    if scripts.is_symlink() or directory.is_symlink():
        raise ValueError("S35 scripts cannot be installed through symlinks")
    scripts.mkdir(mode=0o700, exist_ok=True)
    with (scripts / ".s35-proactive.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        token = set_hermes_home_override(home)
        try:
            entries = jobs.list_jobs(include_disabled=True)
            desired = definitions(twenty=bool(twenty))
            if not (agent / "cron/inbox.py").is_file():
                desired[WAKE]["deliver"] = "local"
            if "wrap_response" in inspect.signature(jobs.create_job).parameters:
                desired[WAKE]["wrap_response"] = False
            names_by_script = {fields["script"]: name for name, fields in definitions(twenty=True).items()}
            existing = {}
            for job in entries:
                name = names_by_script.get(job.get("script"))
                if name is None:
                    if job.get("name") in names_by_script.values():
                        raise ValueError(f"Ambiguous S35 cron job: {job['name']}")
                    continue
                if name in existing:
                    raise ValueError(f"Ambiguous S35 cron job: {name}")
                existing[name] = job
            # A job this install no longer wants (Twenty turned off) is removed, not left running.
            for name in [name for name in existing if remove or name not in desired]:
                jobs.remove_job(existing.pop(name)["id"])
            if remove:
                if directory.exists():
                    shutil.rmtree(directory)
                return
            directory.mkdir(mode=0o700, exist_ok=True)
            here = Path(__file__).resolve().parent
            files = {name: (here / name).read_bytes()
                     for name in ("proactive_source.py", "receipts.py", "twenty_source.py")}
            for mode in ("github", "monitor", "claim", "twenty"):
                files[f"{mode}.py"] = (
                    "import sys\n"
                    "from pathlib import Path\n"
                    f"sys.path.insert(0, {str(agent)!r})\n"
                    "sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'plugins'))\n"
                    "from proactive_source import run\n"
                    f"run({mode!r}, __file__)\n"
                ).encode()
            settings = {"repos": repos, "board": board}
            if twenty:
                settings["twenty"] = twenty
            files["settings.json"] = json.dumps(settings, sort_keys=True).encode()
            for name, content in files.items():
                path = directory / name
                if path.is_symlink():
                    raise ValueError(f"Unexpected symlink in S35 scripts: {name}")
                if not path.exists() or path.read_bytes() != content:
                    staging = path.with_suffix(path.suffix + ".new")
                    with staging.open("xb") as handle:
                        handle.write(content)
                    staging.replace(path)
            for name, fields in desired.items():
                previous = existing.get(name)
                if previous is None:
                    jobs.create_job(name=name, **fields)
                    continue
                updates = {key: value for key, value in fields.items()
                           if previous.get(key) != (jobs.parse_schedule(value) if key == "schedule" else value)}
                # Native records can normalize a script-only empty prompt to None.
                if updates.get("prompt") == "" and not previous.get("prompt"):
                    updates.pop("prompt")
                if updates:
                    jobs.update_job(previous["id"], updates)
        finally:
            reset_hermes_home_override(token)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "remove"))
    parser.add_argument("--agent", type=Path, required=True)
    parser.add_argument("--profile-home", type=Path, required=True)
    parser.add_argument("--repo", action="append", default=[])
    parser.add_argument("--board", default="default")
    parser.add_argument("--twenty-url", help="Twenty base URL: https, or http on loopback")
    parser.add_argument("--twenty-credential-file", type=Path,
                        help="owner-only env file holding the Twenty API key (read by key name)")
    parser.add_argument("--twenty-credential-key", help="variable name of the API key in that file")
    args = parser.parse_args()
    home, agent = args.profile_home.resolve(), args.agent.resolve()
    if home.parts[-2:] != ("profiles", "hermesbot") or not (home / "config.yaml").is_file():
        parser.error("choose an existing hermesbot profile home")
    if any(not re.fullmatch(REPO, repo) for repo in args.repo):
        parser.error("--repo must be an owner/repository on github.com")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", args.board):
        parser.error("--board must be a Kanban board slug")
    if args.action == "install" and not args.repo:
        parser.error("explicitly allow at least one --repo")
    twenty = None
    flags = (args.twenty_url, args.twenty_credential_file, args.twenty_credential_key)
    if any(flags) and args.action == "install":
        from twenty_source import KEY, read_credential, valid_url

        if not all(flags):
            parser.error("--twenty-url, --twenty-credential-file and --twenty-credential-key go together")
        if not valid_url(args.twenty_url):
            parser.error("--twenty-url must be https, or http on loopback, without credentials or a query")
        if not KEY.fullmatch(args.twenty_credential_key):
            parser.error("--twenty-credential-key must be an environment variable name")
        credential = args.twenty_credential_file.expanduser().resolve()
        try:
            read_credential(credential, args.twenty_credential_key)
        except (OSError, LookupError, ValueError) as exc:
            parser.error(f"Twenty credential check failed ({type(exc).__name__}); the value was not printed")
        twenty = {"url": args.twenty_url.rstrip("/"), "credential_file": str(credential),
                  "credential_key": args.twenty_credential_key}
    sys.path.insert(0, str(agent))
    manage(home, agent, sorted(set(repo.lower() for repo in args.repo)), args.board, args.action == "remove",
           twenty)
    print(f"S35 {args.action} complete for {home}; no gateway restart.")


if __name__ == "__main__":
    main()
