"""A check-in queued for a live owner that never claims it is taken back, not lost.

Measured on the box, 2026-10-13 08:01 local: wake ac7b0568 was admitted to the mailbox of a live
session whose poller had wedged (fork PR #4). The receipt stayed `queued` for 10+ hours; the plugin
only ever saw `accepted`, then marked the wake `uncertain` after two hours without a log line.
"""
from __future__ import annotations

import json

import pytest

from support import HOUR, NOON, sub
from test_runtime import env  # noqa: F401  (fixture)


class Mailbox:
    """tools.bot_live_delivery with one receipt, the cancel fence and the owner check."""

    def __init__(self, status="queued", held=True):
        self.record = {"status": status, "delivery_id": "d" * 32}
        self.held = held
        self.cancelled = []

    def read_delivery_result(self, home, delivery_id):
        return dict(self.record)

    def owner_holds_delivery(self, home, record):
        if isinstance(self.held, Exception):
            raise self.held
        return self.held

    def cancel_queued_delivery(self, home, delivery_id, *, error, reason):
        self.cancelled.append(reason)
        if self.record["status"] == "queued":
            self.record.update(status="cancelled", reason=reason)
        return dict(self.record)


def lane(api):
    return sub("lanes").LiveOwnerLane(api=api)


def test_a_fresh_queued_wake_held_by_a_live_owner_is_left_alone(tmp_path):
    api = Mailbox(held=True)
    assert lane(api).reclaim(tmp_path, "d" * 32, queued_for=60) is None
    assert api.cancelled == []


def test_a_queued_wake_whose_owner_is_gone_is_cancelled_and_never_ran(tmp_path):
    api = Mailbox(held=False)
    result = lane(api).reclaim(tmp_path, "d" * 32, queued_for=5)
    assert (result.status, result.detail, result.never_ran) == ("failed", "owner_gone", True)


def test_an_owner_that_holds_but_never_claims_is_stalled_after_the_cap(tmp_path):
    lanes = sub("lanes")
    api = Mailbox(held=True)
    assert lane(api).reclaim(tmp_path, "d" * 32, queued_for=lanes.STALLED_QUEUE_SECONDS - 1) is None
    result = lane(api).reclaim(tmp_path, "d" * 32, queued_for=lanes.STALLED_QUEUE_SECONDS)
    assert (result.detail, result.never_ran) == ("owner_stalled", True)


def test_an_unknown_owner_waits_for_the_cap_too(tmp_path):
    api = Mailbox(held=RuntimeError("registry locked"))
    assert lane(api).reclaim(tmp_path, "d" * 32, queued_for=60) is None


def test_a_claim_that_won_the_lock_is_never_reported_as_not_run(tmp_path):
    api = Mailbox(held=False)

    def claim_wins(home, delivery_id, *, error, reason):
        return {"status": "claimed", "claimed_at": 1}
    api.cancel_queued_delivery = claim_wins
    assert lane(api).reclaim(tmp_path, "d" * 32, queued_for=5) is None


def test_a_claimed_receipt_is_never_touched(tmp_path):
    api = Mailbox(status="claimed", held=False)
    assert lane(api).reclaim(tmp_path, "d" * 32, queued_for=10 * HOUR) is None
    assert api.cancelled == []


def test_a_cancelled_unclaimed_receipt_reads_as_never_ran():
    lanes = sub("lanes")
    assert lanes._from_record({"status": "cancelled", "reason": "x"}, "d").never_ran is True
    assert lanes._from_record({"status": "cancelled", "claimed_at": 5}, "d").never_ran is False
    assert lanes._from_record({"status": "failed"}, "d").never_ran is False


# ---- runtime: the released wake is tried again ---------------------------------------------------


class ReclaimingLane:
    name = "live_owner"

    def __init__(self):
        self.sent, self.reclaims = [], []
        self.give_back = False

    def probe(self, home):
        return "ready"

    def deliver(self, home, message, delivery_id):
        self.sent.append(delivery_id)
        return sub("lanes").LaneResult("accepted", delivery_id, detail="queued")

    def poll(self, home, delivery_id):
        return sub("lanes").LaneResult("accepted", delivery_id, detail="queued")

    def reclaim(self, home, delivery_id, queued_for):
        self.reclaims.append(queued_for)
        if self.give_back:
            return sub("lanes").LaneResult("failed", delivery_id, detail="owner_stalled", never_ran=True)
        return None


@pytest.fixture
def stalled(env):  # noqa: F811
    lane_ = ReclaimingLane()
    env.runtime.lanes = sub("lanes").LaneSet([lane_])
    env.enable()
    env.arm()
    return env, lane_


def kinds(env):
    return [json.loads(line)["kind"] for line in env.runtime.decisions.path.read_text().splitlines()]


def test_a_stalled_wake_is_released_and_tried_again(stalled):
    env, lane_ = stalled
    assert env.runtime.tick()["woke"] == "live_owner"
    env.clock.now += 60
    assert env.runtime.tick() == {"waited": "in_flight"}
    lane_.give_back = True
    env.clock.now += 20 * 60
    env.runtime.tick()
    # released in the settle step, then claimed again in the same tick: one wake in the budget, not two
    assert kinds(env).count("wake_released") == 1 and len(lane_.sent) == 2
    state = env.state()
    assert state.wakes == [env.clock.now] and state.nudges == 1 and state.unrun_streak == 1


def test_releases_are_bounded_so_a_broken_owner_cannot_loop(stalled):
    env, lane_ = stalled
    env.runtime.tick()
    lane_.give_back = True
    for _ in range(env.core.MAX_UNRUN_RETRIES + 2):
        env.clock.now += 20 * 60
        env.runtime.tick()
    assert kinds(env).count("wake_released") == env.core.MAX_UNRUN_RETRIES
    assert "wake_dropped" in kinds(env)
    assert len(lane_.sent) == env.core.MAX_UNRUN_RETRIES + 1


def test_a_lost_wake_is_written_to_the_log(env):  # noqa: F811
    env.enable()
    env.arm()
    env.runtime.tick()
    env.clock.now += env.core.ACCEPTED_CAP_SECONDS + 10
    env.runtime.tick()
    assert '"kind": "wake_lost"' in env.runtime.decisions.path.read_text()


def test_settling_resets_the_unrun_streak(env):  # noqa: F811
    core = env.core
    state = core.State(unrun_streak=2, last_wake={"id": "w", "status": "accepted", "ts": NOON})
    core.finish_wake(state, "w", "settled")
    assert state.unrun_streak == 0
