import runpy
from pathlib import Path

import pytest

WATCH = runpy.run_path(str(Path(__file__).resolve().parents[1] / "gateway_watch.py"))


def test_gateway_and_dispatcher_outages_are_independent_and_recovery_is_deduplicated(tmp_path):
    state, tick = tmp_path / "state.db", tmp_path / "tick.json"
    notices = []

    def poll(gateway, time):
        WATCH["update"](state, {"gateway": gateway, "dispatcher": WATCH["dispatcher_fresh"](tick, time, 180)},
                        notices.append)

    tick.write_text('{"last_dispatch_tick": 100}')
    poll(True, 101)
    poll(False, 102)
    poll(False, 103)
    poll(False, 281)
    poll(True, 282)
    tick.write_text('{"last_dispatch_tick": 283}')
    poll(True, 284)
    poll(True, 285)
    assert [(n["signal"], n["status"]) for n in notices] == [
        ("gateway", "down"), ("dispatcher", "down"), ("gateway", "recovered"), ("dispatcher", "recovered")]


def test_failed_delivery_retries_the_same_alert_id(tmp_path):
    state = tmp_path / "state.db"
    tried, delivered = [], []

    def unavailable(alert):
        tried.append(alert)
        raise OSError("receiver unavailable")

    with pytest.raises(OSError):
        WATCH["update"](state, {"gateway": False}, unavailable)
    WATCH["update"](state, {"gateway": True}, delivered.append)
    assert delivered[0] == tried[0]
    assert delivered[1]["status"] == "recovered"
