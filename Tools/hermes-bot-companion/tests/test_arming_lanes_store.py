"""Arming (which process may dispatch), the two real lanes, and the store."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from support import sub


# ---- arming ------------------------------------------------------------------------------


@pytest.fixture
def arming(monkeypatch):
    mod = sub("arming")
    monkeypatch.setattr(mod, "process_start", lambda pid=None: f"start-{os.getpid() if pid is None else pid}")
    return mod


def marker(home: Path) -> Path:
    return home / "companion" / "proactivity" / "gateway-owner.json"


def test_stamp_names_this_process_and_keeps_the_old_keys(arming, tmp_path):
    arming.stamp_gateway_owner(tmp_path, now=datetime(2026, 10, 10, tzinfo=timezone.utc))
    doc = json.loads(marker(tmp_path).read_text())
    assert doc["pid"] == os.getpid() and doc["started_at"].startswith("2026-10-10")
    assert doc["process_start"] == f"start-{os.getpid()}" and doc["profile"] == tmp_path.name
    assert oct(marker(tmp_path).stat().st_mode & 0o777) == "0o600"
    assert arming.is_owner(tmp_path) is True


def test_a_marker_for_another_process_or_reused_pid_is_not_ownership(arming, tmp_path):
    arming.stamp_gateway_owner(tmp_path)
    doc = json.loads(marker(tmp_path).read_text())
    marker(tmp_path).write_text(json.dumps({**doc, "pid": os.getpid() + 1}))
    assert arming.is_owner(tmp_path) is False
    marker(tmp_path).write_text(json.dumps({**doc, "process_start": "some-earlier-process"}))
    assert arming.is_owner(tmp_path) is False


def test_a_legacy_marker_from_the_old_hook_is_accepted_on_pid_alone(arming, tmp_path):
    marker(tmp_path).parent.mkdir(parents=True)
    marker(tmp_path).write_text(json.dumps({"pid": os.getpid(), "started_at": "2026-10-09T23:24:56+00:00"}))
    assert arming.is_owner(tmp_path) is True
    assert arming.describe(tmp_path, now=1.0)["legacy_marker"] is True


def test_missing_marker_or_symlink_or_garbage_is_not_ownership(arming, tmp_path):
    assert arming.is_owner(tmp_path) is False
    marker(tmp_path).parent.mkdir(parents=True)
    marker(tmp_path).write_text("not json")
    assert arming.is_owner(tmp_path) is False
    marker(tmp_path).unlink()
    real = tmp_path / "real.json"
    real.write_text(json.dumps({"pid": os.getpid()}))
    marker(tmp_path).symlink_to(real)
    assert arming.is_owner(tmp_path) is False


def test_only_the_owner_writes_a_heartbeat(arming, tmp_path):
    assert arming.beat(tmp_path, now=100.0) is False
    assert not (tmp_path / "companion" / "proactivity" / "heartbeat.json").exists()
    arming.stamp_gateway_owner(tmp_path)
    assert arming.beat(tmp_path, now=100.0) is True


def test_describe_explains_every_way_of_not_being_armed(arming, tmp_path):
    assert arming.describe(tmp_path, now=1.0)["reason"] == "no_marker"
    arming.stamp_gateway_owner(tmp_path)
    assert arming.describe(tmp_path, now=1.0)["reason"] == "marker_without_heartbeat"
    arming.beat(tmp_path, now=1000.0)
    ok = arming.describe(tmp_path, now=1010.0)
    assert ok["armed"] is True and ok["reason"] == "ok" and ok["heartbeat_age_seconds"] == 10.0
    stale = arming.describe(tmp_path, now=1000.0 + arming.HEARTBEAT_STALE_SECONDS + 1)
    assert stale["armed"] is False and stale["reason"] == "heartbeat_stale"
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    doc = json.loads(marker(tmp_path).read_text())
    marker(tmp_path).write_text(json.dumps({**doc, "pid": dead.pid}))
    assert arming.describe(tmp_path, now=1010.0)["reason"] == "owner_not_running"


# ---- store -------------------------------------------------------------------------------


def test_store_round_trips_under_the_lock_and_is_private(tmp_path):
    store_mod, core = sub("store"), sub("core")
    store = store_mod.Store(tmp_path / "state")
    assert store.load()[0] == core.Policy() and store.load()[2] == core.State()

    def change(policy, state):
        state.bound, state.nudges = True, 3
        return core.apply_changes(policy, {"level": "less"}), "done"
    assert store.update(change) == "done"
    policy, valid, state = store_mod.Store(tmp_path / "state").load()
    assert (policy.base_minutes, valid, state.bound, state.nudges) == (240, True, True, 3)
    assert oct(store.path.stat().st_mode & 0o777) == "0o600"


def test_a_corrupt_file_reads_as_safe_defaults_and_can_be_repaired(tmp_path):
    store_mod, core = sub("store"), sub("core")
    store = store_mod.Store(tmp_path)
    store.path.write_text("{ torn write")
    policy, valid, state = store.load()
    assert valid is False and policy.enabled is False and state == core.State()
    store.update(lambda p, s: (core.apply_changes(p, {"timezone": "Europe/Istanbul"}), None))
    assert store.load()[1] is True


def test_a_stored_invalid_policy_never_revives_checkins(tmp_path):
    store_mod = sub("store")
    store = store_mod.Store(tmp_path)
    store.path.write_text(json.dumps({"policy": {"enabled": True, "base_minutes": -5}, "state": {}}))
    policy, valid, _ = store.load()
    assert valid is False and policy.enabled is False


def test_store_refuses_symlinked_state(tmp_path):
    store_mod = sub("store")
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(ValueError):
        store_mod.Store(link).update(lambda p, s: (p, None))


# ---- lanes -------------------------------------------------------------------------------


class FakeApi:
    """A stand-in for tools.bot_live_delivery."""

    def __init__(self, live=True, owner=False, receipt=None):
        self.live, self.owner, self.receipt, self.sent = live, owner, receipt, []

    def find_canonical_live_owner(self, home):
        return {"lease_id": "l", "session_id": "s"} if self.live else None

    def find_canonical_owner(self, home):
        return {"lease_id": "l"} if (self.owner or self.live) else None

    def deliver_to_live_owner(self, home, owner, message, delivery_id=None, **kw):
        self.sent.append((message, delivery_id))
        return self.receipt or {"status": "queued", "delivery_id": delivery_id}

    def read_delivery_result(self, home, delivery_id):
        return self.receipt


def test_live_lane_admits_without_waiting_and_polls_the_receipt(tmp_path):
    lanes = sub("lanes")
    api = FakeApi()
    lane = lanes.LiveOwnerLane(api)
    assert lane.probe(tmp_path) == lanes.READY
    result = lane.deliver(tmp_path, "hi", "a" * 32)
    assert (result.status, result.delivery_id) == ("accepted", "a" * 32)
    assert api.sent == [("hi", "a" * 32)]
    api.receipt = {"status": "settled", "reply": "[SILENT]"}
    assert lane.poll(tmp_path, "a" * 32).reply == "[SILENT]"
    api.receipt = {"status": "failed", "reason": "model_error"}
    assert lane.poll(tmp_path, "a" * 32).status == "failed"
    api.receipt = {"status": "ambiguous"}
    assert lane.poll(tmp_path, "a" * 32).status == "failed"
    api.receipt = None
    assert lane.poll(tmp_path, "a" * 32).status == "uncertain"


def test_live_lane_is_unavailable_without_a_live_owner_and_never_raises(tmp_path):
    lanes = sub("lanes")
    assert lanes.LiveOwnerLane(FakeApi(live=False)).probe(tmp_path) == lanes.UNAVAILABLE

    class Broken(FakeApi):
        def find_canonical_live_owner(self, home):
            raise RuntimeError("boom")

        def deliver_to_live_owner(self, *a, **kw):
            raise RuntimeError("boom")
    assert lanes.LiveOwnerLane(Broken()).probe(tmp_path) == lanes.UNAVAILABLE
    assert lanes.LiveOwnerLane(FakeApi(live=False)).deliver(tmp_path, "x", "b" * 32).status == "failed"
    assert lanes.LiveOwnerLane(Broken(live=True)).deliver(tmp_path, "x", "b" * 32).status == "uncertain"


def test_cli_lane_runs_only_when_nobody_owns_the_chat(tmp_path):
    lanes = sub("lanes")
    argv = ["hermes"]
    assert lanes.CliLane(FakeApi(live=False), argv=argv).probe(tmp_path) == lanes.READY
    assert lanes.CliLane(FakeApi(live=False, owner=True), argv=argv).probe(tmp_path) == lanes.BUSY_ELSEWHERE
    assert lanes.CliLane(FakeApi(live=True), argv=argv).probe(tmp_path) == lanes.UNAVAILABLE

    class Unknown(FakeApi):
        def find_canonical_owner(self, home):
            raise OSError("registry locked")
    assert lanes.CliLane(Unknown(live=False), argv=argv).probe(tmp_path) == lanes.UNAVAILABLE


def test_cli_lane_builds_the_cron_command_and_cleans_up(tmp_path):
    lanes = sub("lanes")
    seen = {}

    def runner(argv, env, timeout):
        seen.update(argv=argv, env=env, timeout=timeout,
                    text=Path(argv[argv.index("--query-file") + 1]).read_text())
        return 0, "Resumed session abc\nsession_id: abc\nWorth a look: the report is due.\n"

    lane = lanes.CliLane(FakeApi(live=False), runner=runner, argv=["hermes", "-p", "hermesbot"],
                         env={"HERMES_HOME": str(tmp_path)})
    result = lane.deliver(tmp_path, "[Proactive check-in] hi", "c" * 32)
    assert result.status == "settled" and result.reply == "Worth a look: the report is due."
    argv = seen["argv"]
    assert argv[:3] == ["hermes", "-p", "hermesbot"] and argv[3:7] == ["chat", "--in", "~", "-c"]
    assert argv[7] == "Bot Chat" and "-Q" in argv and "--create-if-missing" not in argv
    assert seen["text"] == "[Proactive check-in] hi" and seen["timeout"] == lanes.CLI_TIMEOUT_SECONDS
    assert not Path(argv[argv.index("--query-file") + 1]).exists()


def test_cli_lane_failure_and_timeout_are_never_replayed(tmp_path):
    lanes = sub("lanes")

    def fails(argv, env, timeout):
        return 2, ""

    def hangs(argv, env, timeout):
        raise subprocess.TimeoutExpired(argv, timeout)
    ok = dict(argv=["hermes"], env={})
    assert lanes.CliLane(FakeApi(live=False), runner=fails, **ok).deliver(tmp_path, "x", "d" * 32).status == "failed"
    timed = lanes.CliLane(FakeApi(live=False), runner=hangs, **ok).deliver(tmp_path, "x", "d" * 32)
    assert timed.status == "uncertain"


def test_lane_set_prefers_a_registered_lane_and_reports_why_none_is_ready(tmp_path):
    lanes = sub("lanes")

    class Fixed:
        def __init__(self, name, state):
            self.name, self.state = name, state

        def probe(self, home):
            return self.state
    s = lanes.LaneSet([Fixed("a", lanes.UNAVAILABLE), Fixed("b", lanes.BUSY_ELSEWHERE)])
    assert s.choose(tmp_path) == (None, lanes.BUSY_ELSEWHERE)
    s = lanes.LaneSet([Fixed("a", lanes.UNAVAILABLE)])
    assert s.choose(tmp_path) == (None, lanes.UNAVAILABLE)
    s = lanes.LaneSet([Fixed("turn", lanes.READY)])
    s.register(Fixed("notice", lanes.READY), first=True)   # the seam for a future no-turn lane
    assert s.choose(tmp_path)[0].name == "notice" and s.by_name("turn").name == "turn"
