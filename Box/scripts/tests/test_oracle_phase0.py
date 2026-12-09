import json
from pathlib import Path
import subprocess
import sys


SCRIPT = Path(__file__).resolve().parents[1] / "oracle_phase0.py"
SOURCE = SCRIPT.parents[2] / "Tools" / "hermes-bot-push"
PROFILES = ("default", "hermesbot", "health", "appdev")


def make_home(root):
    homes = [root, *(root / "profiles" / name for name in PROFILES[1:])]
    for home in homes:
        push = home / "plugins/hermes-bot-push"
        push.mkdir(parents=True)
        (push / "core.py").write_text("# Oct 23\n")
        (home / "config.yaml").write_text(json.dumps({
            "other": "untouched",
            "plugins": {
                "enabled": ["hermes-hq-push", "human-input-notify", "proactive-primary", "hermes-bot-fabric", "keep"],
                "disabled": ["hermes-bot-push", "also-keep"],
                "entries": {"hermes-bot-fabric": {
                    "config": {"mem0": True}, "settings": {"mem0": "false", "mem0_infer": True},
                }},
            },
        }))
        (home / "plugins/human-input-notify").mkdir()
        (home / "hooks/proactive-primary").mkdir(parents=True)
    return homes


def run(root, *flags):
    return subprocess.run([sys.executable, "-B", str(SCRIPT), "--hermes-home", str(root), *flags],
                          capture_output=True, text=True)


def test_stage_and_verify_all_four_profiles(tmp_path):
    root = tmp_path / ".hermes"
    homes = make_home(root)
    assert run(root).returncode == 0
    assert run(root, "--check").returncode == 1
    assert (root / "plugins/hermes-bot-push/core.py").read_text() == "# Oct 23\n"
    assert not list(root.glob(".s35-phase0.bak-*"))

    first = run(root, "--apply")
    assert first.returncode == 0, first.stderr
    backup, = root.glob(".s35-phase0.bak-*")
    for home in homes:
        plugins = home / "plugins"
        push = plugins / "hermes-bot-push"
        for name in ("__init__.py", "core.py", "plugin.yaml"):
            assert (push / name).read_bytes() == (SOURCE / name).read_bytes()
        assert not (plugins / "human-input-notify").exists()
        assert not (home / "hooks/proactive-primary").exists()
        saved = backup / home.relative_to(root)
        assert (saved / "plugins/hermes-bot-push/core.py").read_text() == "# Oct 23\n"
        assert (saved / "plugins/human-input-notify").is_dir()
        assert (saved / "hooks/proactive-primary").is_dir()
        cfg = json.loads((home / "config.yaml").read_text())
        assert cfg["other"] == "untouched"
        assert cfg["plugins"]["enabled"] == ["hermes-bot-fabric", "keep", "hermes-bot-push"]
        assert set(cfg["plugins"]["disabled"]) == {
            "also-keep", "hermes-hq-push", "human-input-notify", "proactive-primary",
        }
        assert cfg["plugins"]["entries"]["hermes-bot-fabric"] == {
            "config": {"mem0": True}, "settings": {"mem0": False, "mem0_infer": True},
        }

    config_times = [(home / "config.yaml").stat().st_mtime_ns for home in homes]
    second = run(root, "--apply")
    assert second.returncode == 0, second.stderr
    assert "All profiles aligned on disk" in second.stdout
    assert list(root.glob(".s35-phase0.bak-*")) == [backup]
    assert [(home / "config.yaml").stat().st_mtime_ns for home in homes] == config_times
    assert run(root, "--check").returncode == 0


def test_preflight_blocks_all_changes_if_a_profile_is_invalid(tmp_path):
    root = tmp_path / ".hermes"
    *_, last = make_home(root)
    (last / "config.yaml").write_text('{"plugins":{"enabled":"invalid"}}')
    result = run(root, "--apply")
    assert result.returncode == 1
    assert not list(root.glob(".s35-phase0.bak-*"))
    assert (root / "plugins/hermes-bot-push/core.py").read_text() == "# Oct 23\n"


def test_live_roster_missing_push_symlinked_retired_and_extra_profiles(tmp_path):
    """Oracle as found on 2026-12-08: default without the plugin, a symlinked retired plugin, two extra profiles."""
    root = tmp_path / ".hermes"
    make_home(root)
    import shutil
    shutil.rmtree(root / "plugins/hermes-bot-push")
    target = root / "proactive-primary"
    target.mkdir()
    (root / "plugins/proactive-primary").symlink_to(target)
    scout, voice = root / "profiles/scout", root / "profiles/hermesvoice"
    (scout / "plugins/hermes-bot-push").mkdir(parents=True)
    (scout / "plugins/hermes-bot-push/core.py").write_text("# old\n")
    (scout / "plugins/hermes-bot-fabric").mkdir()
    (scout / "config.yaml").write_text(json.dumps({"plugins": {"enabled": ["hermes-bot-push", "hermes-bot-fabric"]}}))
    voice.mkdir()
    (voice / "config.yaml").write_text(json.dumps({"plugins": {"enabled": ["keep"], "disabled": ["hermes-bot-push"]}}))
    (root / "profiles/no-config").mkdir()

    result = run(root, "--apply")
    assert result.returncode == 0, result.stderr
    backup, = root.glob(".s35-phase0.bak-*")
    for home in (root, scout):
        assert (home / "plugins/hermes-bot-push/core.py").read_bytes() == (SOURCE / "core.py").read_bytes()
    assert not (backup / "plugins/hermes-bot-push").exists()
    assert (backup / "plugins/proactive-primary").is_symlink()
    assert not (root / "plugins/proactive-primary").is_symlink() and target.is_dir()
    scout_cfg = json.loads((scout / "config.yaml").read_text())
    assert scout_cfg["plugins"]["entries"]["hermes-bot-fabric"]["settings"]["mem0"] is False
    assert json.loads((voice / "config.yaml").read_text()) == {
        "plugins": {"enabled": ["keep"], "disabled": ["hermes-bot-push"]}}
    assert not (voice / "plugins").exists()
    assert run(root, "--check").returncode == 0


def test_refreshes_existing_push_for_extra_profile_without_enabling_it(tmp_path):
    root = tmp_path / ".hermes"
    make_home(root)
    extra = root / "profiles/hermesvoice"
    push = extra / "plugins/hermes-bot-push"
    push.mkdir(parents=True)
    (push / "core.py").write_text("# old\n")
    config = extra / "config.yaml"
    original = {"plugins": {"enabled": ["keep"], "disabled": ["hermes-bot-push"]}}
    config.write_text(json.dumps(original))

    result = run(root, "--apply")
    assert result.returncode == 0, result.stderr
    for name in ("__init__.py", "core.py", "plugin.yaml"):
        assert (push / name).read_bytes() == (SOURCE / name).read_bytes()
    assert json.loads(config.read_text()) == original
    assert run(root, "--check").returncode == 0
