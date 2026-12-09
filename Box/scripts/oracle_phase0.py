"""Stage the S35 Oracle profile alignment without restarting any services."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory


PROFILES = ("default", "hermesbot", "health", "appdev")
PUSH = "hermes-bot-push"
FABRIC = "hermes-bot-fabric"
HQ = "hermes-hq-push"
RETIRED = ("human-input-notify", "proactive-primary")
PUSH_FILES = ("__init__.py", "core.py", "plugin.yaml")
SOURCE = Path(__file__).resolve().parents[2] / "Tools" / PUSH


class AlignmentError(ValueError):
    pass


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def local_path(path, kind, optional=False):
    if path.is_symlink() or (path.exists() and not getattr(path, kind)()):
        raise AlignmentError(f"Unexpected file type or symlink: {path}")
    if not optional and not path.exists():
        raise AlignmentError(f"Missing {path}")
    return path


def retired_path(path):
    """A retired plugin or hook: a directory, or a symlink to one (moved to the backup as the link itself)."""
    return path if path.is_symlink() else local_path(path, "is_dir", optional=True)


def present(path):
    return path.is_symlink() or path.exists()


def profile_homes(root):
    """The four push profiles first, then every other profile directory with a config (hermesvoice, scout, ...)."""
    homes = [(name, root if name == "default" else local_path(root / "profiles" / name, "is_dir"))
             for name in PROFILES]
    for home in sorted((root / "profiles").iterdir()):
        if home.name not in PROFILES and not home.is_symlink() and (home / "config.yaml").is_file():
            homes.append((home.name, home))
    return homes


def mapping_at(config, *keys):
    for key in keys:
        config = config.get(key, {})
        if not isinstance(config, dict):
            raise AlignmentError(f"Expected a mapping at {key}")
    return config


def plugin_list(plugins, key):
    values = plugins.get(key, [])
    if not isinstance(values, list) or any(not isinstance(item, str) for item in values):
        raise AlignmentError(f"Expected a string list at plugins.{key}")
    return values


def config_updates(config, profile, fabric_installed, retired_present, wants_push=True):
    plugins = mapping_at(config, "plugins")
    enabled, disabled = (plugin_list(plugins, key) for key in ("enabled", "disabled"))
    blocked = set(RETIRED) | {HQ}
    explicit_off = (blocked & (set(enabled) | retired_present)) | ({HQ} if profile == "default" else set())
    new_enabled = [name for name in enabled if name not in blocked]
    if wants_push and PUSH not in new_enabled:
        new_enabled.append(PUSH)
    new_disabled = ([name for name in disabled if not (wants_push and name == PUSH)]
                    + sorted(explicit_off - set(disabled)))
    updates = {}
    if new_enabled != enabled:
        updates["plugins.enabled"] = new_enabled
    if new_disabled != disabled:
        updates["plugins.disabled"] = new_disabled
    if fabric_installed or FABRIC in enabled or FABRIC in mapping_at(plugins, "entries"):
        settings = mapping_at(plugins, "entries", FABRIC, "settings")
        if settings.get("mem0") is not False:
            updates[f"plugins.entries.{FABRIC}.settings.mem0"] = False
    return updates


def set_keys(config, updates):
    result = deepcopy(config)
    for key, value in updates.items():
        *parents, leaf = key.split(".")
        parent = result
        for item in parents:
            parent = parent.setdefault(item, {})
        parent[leaf] = value
    return result


def stage_config(path, target, original, updates, read_config, write_keys):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)
    write_keys(target, updates)
    if read_config(target) != set_keys(original, updates):
        raise AlignmentError(f"Staged config changed unrelated values: {path}")


def plan(root, stage, read_config, write_keys, push_hashes):
    changes = {}
    for profile, home in profile_homes(root):
        # The four push profiles get the plugin installed and enabled. Any other profile is only cleaned
        # up, and its copy of the plugin is refreshed if it already has one.
        required = profile in PROFILES
        plugins = local_path(home / "plugins", "is_dir", optional=not required)
        hooks = local_path(home / "hooks", "is_dir", optional=True)
        retired = [retired_path(parent / name) for parent in (plugins, hooks) for name in RETIRED]
        for path in retired:
            if present(path):
                changes[path] = None
        push = local_path(plugins / PUSH, "is_dir", optional=True)
        wants_push = required or push.exists()
        files = [local_path(push / name, "is_file", optional=True) for name in PUSH_FILES]
        observed = {p.name: digest(p) for p in files if p.exists()}
        if not wants_push:
            observed = push_hashes
        if observed != push_hashes:
            changes[push] = SOURCE
        config_path = local_path(home / "config.yaml", "is_file")
        config = read_config(config_path)
        updates = config_updates(config, profile, (plugins / FABRIC).is_dir(),
                                 {p.name for p in retired if present(p)}, required)
        if updates:
            target = stage / config_path.relative_to(root).with_suffix(".staged")
            stage_config(config_path, target, config, updates, read_config, write_keys)
            changes[config_path] = target
        state = "not installed, left out" if not wants_push else "replace" if observed != push_hashes else "hashes match"
        print(f"{profile}: push {state}; "
              f"retired directories: {sum(present(p) for p in retired)}; "
              f"config updates: {', '.join(updates) or 'none'}")
    return changes


def promote(root, backup, stage, changes, push_hashes):
    replacements = {}
    for path, source in changes.items():
        if source == SOURCE:
            target = stage / path.relative_to(root)
            target.mkdir(parents=True)
            for name in PUSH_FILES:
                shutil.copy2(SOURCE / name, target / name)
            if {name: digest(target / name) for name in PUSH_FILES} != push_hashes:
                raise AlignmentError(f"Staged push hashes changed: {path}")
            replacements[path] = target
        else:
            replacements[path] = source

    backup.mkdir(mode=0o700)
    print(f"Backup: {backup}", flush=True)
    moved = []
    try:
        for path, source in replacements.items():
            saved = None
            if present(path):  # a push profile without the plugin has nothing to back up
                saved = backup / path.relative_to(root)
                saved.parent.mkdir(parents=True, exist_ok=True)
                path.rename(saved)
            moved.append((path, saved))
            if source is not None:
                source.rename(path)
    except BaseException:
        for path, saved in reversed(moved):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            elif present(path):
                path.unlink()
            if saved is not None:
                saved.rename(path)
        raise


def config_io(agent):
    if agent is not None:
        sys.path.insert(0, str(agent.resolve()))
        from hermes_yaml import safe_load
        from hermes_cli.config_backend import write_config_keys
        return lambda path: safe_load(path.read_bytes()), write_config_keys

    def read_json(path):
        return json.loads(path.read_bytes())

    def write_json(path, updates):
        path.write_text(json.dumps(set_keys(read_json(path), updates), indent=2) + "\n")

    return read_json, write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes-home", required=True, type=Path)
    parser.add_argument("--agent", type=Path, help="Running Agent checkout (required for YAML; omit for JSON fixtures)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Print changes without writing to HERMES_HOME (default)")
    mode.add_argument("--apply", action="store_true", help="Apply changes without restarting the gateway")
    mode.add_argument("--check", action="store_true", help="Exit nonzero if on-disk alignment is incomplete")
    args = parser.parse_args()
    root = args.hermes_home.absolute()
    if root != root.resolve():
        parser.error("HERMES_HOME must be a real path without symlinks")
    if args.agent is None and root == Path("/home/ubuntu/.hermes"):
        parser.error("Oracle requires --agent and the gateway service Python")

    try:
        local_path(root / "profiles", "is_dir")
        read_config, write_keys = config_io(args.agent)
        hashes = {name: digest(SOURCE / name) for name in PUSH_FILES}
        for name, sha in hashes.items():
            print(f"{PUSH}/{name}: {sha}")
        with TemporaryDirectory(prefix=".s35-stage-", dir=root if args.apply else None) as tmp:
            stage = Path(tmp)
            changes = plan(root, stage, read_config, write_keys, hashes)
            if args.apply and changes:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
                promote(root, root / f".s35-phase0.bak-{stamp}", stage, changes, hashes)
                return int(bool(plan(root, stage, read_config, write_keys, hashes)))
        if changes:
            print("Alignment needed. No Hermes files changed.")
            return int(args.check)
        print("All profiles aligned on disk. No Hermes files changed.")
        return 0
    except AlignmentError as exc:
        print(f"Phase 0 stopped: {exc}", file=sys.stderr)
        return 1
    except (Exception, SystemExit) as exc:
        # YAML parser diagnostics may contain profile config values.
        print(f"Phase 0 stopped: {type(exc).__name__}. Check local paths and the Agent config parser.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
