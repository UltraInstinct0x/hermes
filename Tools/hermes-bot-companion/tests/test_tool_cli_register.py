"""The model-facing tool, the operator CLI, and registration."""
from __future__ import annotations

import argparse
import json

import pytest

from support import FakeCtx, HOUR, NOON, TZ, load_plugin, sub


@pytest.fixture
def runtime(tmp_path):
    core, rt = sub("core"), sub("runtime")
    chat = core.Activity(last_activity_ts=NOON - 3 * HOUR, last_human_ts=NOON - 3 * HOUR)
    home = tmp_path / "profiles" / "hermesbot"
    home.mkdir(parents=True)
    runtime = rt.Runtime(None, home, clock=lambda: NOON, activity_reader=lambda h: (chat, []),
                         source_reader=lambda h: {"digests": {}, "memory": [], "schedule": []})
    runtime.update_policy({"timezone": TZ})
    return runtime


def call(runtime, **args):
    return json.loads(sub("tool").handle(runtime, args))


# ---- the tool ----------------------------------------------------------------------------


def test_tool_can_make_checkins_quieter(runtime):
    out = call(runtime, action="set", level="less")
    assert out["ok"] and out["settings"]["base_minutes"] == 240 and out["level"] == "less"
    out = call(runtime, action="set", paused_until="off")
    assert out["ok"] and out["paused"] is True
    assert runtime.store.load()[0].paused_until == "off"


def test_tool_refuses_anything_that_reaches_further_and_hands_over_the_command(runtime):
    runtime.update_policy({"base_minutes": 240})
    out = call(runtime, action="set", level="more")
    assert out["ok"] is False and "quieter" in out["error"]
    assert out["ask_user_to_run"] == "hermes -p hermesbot companion configure --settings '{\"level\": \"more\"}'"
    assert runtime.store.load()[0].base_minutes == 240        # nothing changed


@pytest.mark.parametrize("args", [
    {"max_daily_wakes": 9}, {"active_start": 5}, {"timezone": "Asia/Tokyo"}, {"base_minutes": 30},
])
def test_tool_refusals_leave_the_policy_untouched(runtime, args):
    before = runtime.store.load()[0]
    out = call(runtime, action="set", **args)
    assert out["ok"] is False and runtime.store.load()[0] == before


def test_tool_cannot_enable_bind_or_touch_operator_settings(runtime):
    for forbidden in ({"enabled": True}, {"debounce_seconds": 0}, {"appraise": False},
                      {"event_ttl_seconds": 1}, {"bound": True}):
        out = call(runtime, action="set", **forbidden)
        assert out["ok"] is False and "operator-only" in out["error"]
    assert runtime.store.load()[0].enabled is False
    assert call(runtime, action="bind")["ok"] is False
    assert call(runtime, action="resume")["ok"] is False


def test_tool_floor_is_fifteen_minutes_and_input_is_validated(runtime):
    assert call(runtime, action="set", base_minutes=10)["ok"] is False
    assert call(runtime, action="set", paused_until="tomorrow")["ok"] is False
    assert call(runtime, action="set")["ok"] is False
    assert json.loads(sub("tool").handle(runtime, "not a dict"))["ok"] is False


def test_tool_status_shows_settings_not_the_ledger_or_paths(runtime):
    out = call(runtime, action="status")
    assert out["ok"] and out["timezone_known"] is True
    text = json.dumps(out)
    for secret in ("events", "digests", str(runtime.home), "last_wake", "arming", "delivery"):
        assert secret not in text


def test_tool_schema_has_no_way_to_widen_or_enable():
    schema = sub("tool").SCHEMA
    props = set(schema["parameters"]["properties"])
    assert props == {"action", "level", "base_minutes", "max_daily_wakes", "active_start",
                     "active_end", "timezone", "paused_until"}
    assert schema["parameters"]["properties"]["action"]["enum"] == ["status", "set"]
    assert "only make check-ins quieter" in schema["description"]


# ---- the CLI -----------------------------------------------------------------------------


def run_cli(runtime, capsys, *argv):
    cli = sub("cli")
    parser = argparse.ArgumentParser()
    cli.setup(parser)
    code = cli.execute(runtime, parser.parse_args(list(argv)))
    return code, json.loads(capsys.readouterr().out)


def test_cli_walks_bind_resume_configure_pause(runtime, capsys):
    code, out = run_cli(runtime, capsys, "resume")
    assert code == 1 and "bind the Bot Chat first" in out["error"]
    code, out = run_cli(runtime, capsys, "bind")
    assert code == 0 and out["bound"] is True and out["enabled"] is False
    code, out = run_cli(runtime, capsys, "resume")
    assert code == 0 and out["enabled"] is True and out["decision"]["reason"] in ("due", "not_due", "quiet_hours")
    code, out = run_cli(runtime, capsys, "configure", "--settings", '{"level": "more", "active_start": 7}')
    assert code == 0 and out["settings"]["base_minutes"] == 60 and out["settings"]["active_start"] == 7
    code, out = run_cli(runtime, capsys, "configure", "--timezone", "Asia/Tokyo")
    assert code == 0 and out["settings"]["timezone"] == "Asia/Tokyo"
    code, out = run_cli(runtime, capsys, "pause")
    assert code == 0 and out["enabled"] is False and out["decision"]["reason"] == "disabled"


def test_cli_rejects_bad_configure_input(runtime, capsys):
    for argv in (("configure",), ("configure", "--settings", "{bad"),
                 ("configure", "--settings", '{"enabled": true}'),
                 ("configure", "--settings", '{"base_minutes": 0}'),
                 ("configure", "--settings", '{"nonsense": 1}'), ("wake",)):
        code, out = run_cli(runtime, capsys, *argv)
        assert code == 1 and out["ok"] is False


def test_cli_status_reports_arming_and_the_blocker_not_a_bare_flag(runtime, capsys):
    code, out = run_cli(runtime, capsys, "status")
    assert code == 0
    assert out["arming"]["armed"] is False and out["arming"]["reason"] == "no_marker"
    assert out["decision"]["reason"] == "disabled" and out["profile"] == "hermesbot"


def test_cli_wake_needs_a_bound_chat_then_requests_one_wake(runtime, capsys):
    run_cli(runtime, capsys, "bind")
    code, out = run_cli(runtime, capsys, "wake")
    assert code == 0 and runtime.store.load()[2].force_next is True


# ---- registration ------------------------------------------------------------------------


def test_register_adds_one_tool_one_cli_command_and_no_ui_surface(tmp_path, ctx):
    pkg = load_plugin()
    pkg.register(ctx, home=tmp_path)
    assert list(ctx.tools) == ["companion_checkin", "companion_issue"]
    assert ctx.tools["companion_issue"]["toolset"] == "companion"
    assert ctx.tools["companion_checkin"]["toolset"] == "companion"
    assert list(ctx.cli) == ["companion"]
    assert len(ctx.unload) == 1
    assert not hasattr(ctx, "slash") and not hasattr(ctx, "commands")


def test_registration_does_not_schedule_legacy_ticks(tmp_path, ctx, monkeypatch):
    pkg = load_plugin()
    monkeypatch.setattr("threading.Thread.start", lambda _: pytest.fail("Unexpected background observer"))
    runtime = pkg.register(ctx, home=tmp_path)
    assert runtime.tick() == {"skipped": "not_armed"}
    ctx.unload[0]()
    assert runtime.closed


def test_registered_handler_resolves_the_turns_profile_home(tmp_path, ctx, monkeypatch):
    pkg = load_plugin()
    registered, turn = tmp_path / "default", tmp_path / "profiles" / "hermesbot"
    registered.mkdir()
    turn.mkdir(parents=True)
    pkg.register(ctx, home=registered)
    handler = ctx.tools["companion_checkin"]["handler"]
    rt = sub("runtime")
    monkeypatch.setattr(rt, "resolve_home", lambda default: turn)
    json.loads(handler({"action": "set", "level": "less"}))
    assert (turn / "companion" / "proactivity" / "companion.json").exists()
    assert not (registered / "companion").exists()


def test_the_plugin_does_not_import_hermes_or_telegram():
    """Hermes symbols are only imported lazily, inside functions, behind try/except."""
    import ast
    from support import PLUGIN_DIR
    for path in PLUGIN_DIR.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in tree.body:   # module level only
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            for name in names:
                assert name.split(".")[0] not in {"tools", "gateway", "hermes_cli", "hermes_constants",
                                                  "hermes_state", "agent", "cron", "telegram"}, (path, name)
    import re
    for path in PLUGIN_DIR.glob("*.py"):
        code = re.sub(r'""".*?"""', "", path.read_text(), flags=re.S)
        assert "telegram" not in code.lower(), path      # no route, no platform handler


def test_cli_appraise_is_a_review_only_dry_run(runtime, capsys):
    runtime.appraiser = lambda request: {"useful": False, "action": "ask"}
    runtime.source_reader = lambda h: {"digests": {}, "memory": [{"source": "m", "text": "x"}], "schedule": []}
    code, out = run_cli(runtime, capsys, "appraise")
    assert code == 0 and out["dry_run"] is True and out["verdict"]["useful"] is False
    assert runtime.store.load()[2].last_wake is None


def test_tool_cannot_set_the_appraisal_task(runtime):
    out = call(runtime, action="set", appraisal_task="approval")
    assert out["ok"] is False and "operator-only" in out["error"]
