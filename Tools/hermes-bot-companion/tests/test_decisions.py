"""The decisions log: content-free, change-only, capped, and wired into the runtime."""
from __future__ import annotations

import json

from support import HOUR, NOON, sub
from test_runtime import env  # noqa: F401  (fixture)


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_only_allow_listed_scalars_are_written(tmp_path):
    log = sub("decisions").DecisionLog(tmp_path, clock=lambda: NOON)
    log.write("probe", reason="ok", prompt="SECRET PROMPT TEXT", reply="SECRET REPLY",
              detail="x" * 500, changed=["a", "b"], retry_at=None, nested={"k": "v"})
    raw = (tmp_path / "decisions.log").read_text()
    assert "SECRET" not in raw and "nested" not in raw
    (rec,) = read(tmp_path / "decisions.log")
    assert rec["kind"] == "probe" and rec["reason"] == "ok" and rec["changed"] == "a,b"
    assert len(rec["detail"]) == 80 and rec["ts"].startswith("2026-10-13")
    assert oct((tmp_path / "decisions.log").stat().st_mode & 0o777) == "0o600"


def test_rotation_caps_size_and_keeps_newest(tmp_path):
    log = sub("decisions").DecisionLog(tmp_path, clock=lambda: NOON, max_bytes=600, keep=2)
    for i in range(60):
        log.write("tick", count=i)
    files = sorted(p.name for p in tmp_path.glob("decisions.log*"))
    assert files == ["decisions.log", "decisions.log.1", "decisions.log.2"]
    assert all(p.stat().st_size <= 600 for p in tmp_path.glob("decisions.log*"))
    assert read(tmp_path / "decisions.log")[-1]["count"] == 59


def test_logging_never_raises(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    sub("decisions").DecisionLog(blocker / "sub", clock=lambda: NOON).write("tick")  # no exception


def test_a_wake_leaves_a_content_free_trail(env):  # noqa: F811
    env.enable()
    env.arm()
    env.runtime.request_wake()
    env.runtime.tick()
    env.lane.results.append(sub("lanes").LaneResult("settled", "d1", reply="[SILENT]"))
    log = env.runtime.decisions.path
    kinds = [r["kind"] for r in read(log)]
    assert kinds[:3] == ["policy_changed", "bound", "policy_changed"]
    assert "operator_wake_requested" in kinds and "armed" in kinds
    assert "wake_claimed" in kinds and "delivery" in kinds
    wake = next(r for r in read(log) if r["kind"] == "wake_claimed")
    assert wake["lane"] == "fake" and wake["trigger"] == "operator_request"
    assert "report" not in log.read_text() and "finish the report" not in log.read_text()


def test_idle_ticks_do_not_repeat_the_same_decision(env):  # noqa: F811
    env.enable()
    env.arm()
    env.clock.now = NOON - 10 * HOUR + 3600  # well before the first check-in is due
    for _ in range(5):
        env.runtime.tick()
    decisions = [r for r in read(env.runtime.decisions.path) if r["kind"] == "decision"]
    assert len(decisions) == 1 and decisions[0]["action"] == "wait"


def test_appraisal_verdict_and_error_are_logged_without_text(env):  # noqa: F811
    env.enable()
    env.arm()
    env.set_verdict({"useful": False, "action": "ask"})
    env.runtime.tick()
    env.set_verdict(RuntimeError("provider echoed: finish the report"))
    env.clock.now += 3 * HOUR
    env.runtime.tick()
    log = env.runtime.decisions.path
    rows = [r for r in read(log) if r["kind"] == "appraisal"]
    assert rows and rows[0]["useful"] is False
    assert "echoed" not in log.read_text() and "finish the report" not in log.read_text()
    assert any(r["kind"] == "wake_skipped" and r["reason"] == "not_worth_waking" for r in read(log))


def test_report_is_the_funnel_from_the_log_alone(tmp_path):
    dec = sub("decisions")
    clock = [1000.0]
    log = dec.DecisionLog(tmp_path, clock=lambda: clock[0], max_bytes=400)
    for kind, fields in [("decision", {"action": "wake", "reason": "due"}),
                         ("appraisal", {"useful": False}),
                         ("wake_skipped", {"reason": "not_worth_waking"}),
                         ("decision", {"action": "wait", "reason": "busy"}),
                         ("decision", {"action": "wake", "reason": "due"}),
                         ("wake_claimed", {"lane": "live_owner"}),
                         ("delivery", {"status": "accepted"}),
                         ("wake_lost", {"status": "uncertain"})]:
        log.write(kind, **fields)
        clock[0] += 10
    assert log.path.with_name("decisions.log.1").exists()  # rotated: the report reads across files
    report = dec.summarize(log.read(0))
    assert report["due"] == 2 and report["skipped_not_worth_waking"] == 1 and report["claimed"] == 1
    assert report["deliveries"] == {"accepted": 1} and report["lost"] == 1
    assert report["waits_entered"] == {"busy": 1}
    assert dec.summarize(log.read(1060))["lines"] == 2


def test_report_through_the_cli(env, capsys):  # noqa: F811
    from types import SimpleNamespace
    env.enable()
    env.arm()
    env.runtime.tick()
    assert sub("cli").execute(env.runtime, SimpleNamespace(action="report", days=1.0)) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["due"] == 1 and out["claimed"] == 1
