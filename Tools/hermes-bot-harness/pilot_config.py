"""Parse the pilot config, or prepare a copy for the deployment script."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path


class ConfigError(ValueError):
    pass


def read_config(path: Path, agent: Path) -> dict:
    document = path.read_text(encoding="utf-8")
    try:
        config = json.loads(document)
    except json.JSONDecodeError:
        sys.path.insert(0, str(agent.resolve()))
        try:
            from hermes_yaml import safe_load
        except ImportError:
            raise ConfigError("YAML config requires the Agent checkout's hermes_yaml and its ruamel.yaml runtime; "
                              "use the Agent service interpreter or a JSON config.") from None
        finally:
            sys.path.pop(0)
        try:
            config = safe_load(document)
        except Exception:
            raise ConfigError(f"Cannot parse {path.name} with the Agent YAML parser.") from None
    if not isinstance(config, dict):
        raise ConfigError(f"{path.name} must contain a mapping.")
    return config


def stage_config(agent: Path, source: Path, target: Path) -> None:
    config = read_config(source, agent)
    plugins = config.setdefault("plugins", {})
    enabled = plugins.get("enabled")
    if not isinstance(enabled, list):
        raise ConfigError("Explicitly configure the pilot's plugins.enabled list before staging.")
    disabled = plugins.get("disabled")
    if isinstance(disabled, list) and "hermes-bot-harness" in disabled:
        raise ConfigError("Remove hermes-bot-harness from the pilot's plugins.disabled before staging.")
    if "hermes-bot-harness" not in enabled:
        enabled = [*enabled, "hermes-bot-harness"]
    updates = {"plugins.enabled": enabled,
               "plugins.entries.hermes-bot-harness.settings.profiles": ["hermesbot"]}
    try:
        json.loads(source.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        is_json = False
    else:
        is_json = True
    if is_json:
        settings = plugins.setdefault("entries", {}).setdefault("hermes-bot-harness", {}).setdefault("settings", {})
        plugins["enabled"] = enabled
        settings["profiles"] = ["hermesbot"]
        target.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        return
    shutil.copyfile(source, target)
    sys.path.insert(0, str(agent.resolve()))
    try:
        from hermes_cli.config_backend import write_config_keys

        write_config_keys(target, updates)
    except (Exception, SystemExit):
        raise ConfigError("Unable to stage the YAML config with the Agent runtime. No live config was changed.") from None
    finally:
        sys.path.pop(0)
    read_config(target, agent)


if __name__ == "__main__":
    try:
        stage_config(*map(Path, sys.argv[1:]))
    except (ConfigError, OSError, TypeError, AttributeError) as exc:
        sys.exit(f"Cannot stage pilot config: {exc}")
