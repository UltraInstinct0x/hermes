"""Typing indicator tests (owner decision: typing during an owner's Bot Chat turn).

Covers the contract proven from the 16:39:58→16:40:27 log: a 29 s turn must show
typing for the WHOLE turn (N actions >= 7), the repeater stops when the turn ends,
survives/absorbs sender errors, honours the 120 s cap, and emits exactly ONE summary
line at the end ("typing: N actions over S seconds") — never one line per action.

The clock and sleep are injected so these tests are deterministic and instant.
"""

import conftest  # noqa: F401  (path + fake_hermes setup under unittest discovery)

import logging
import sys
import threading
import time
from pathlib import Path

import pytest

BRIDGE_DIR = Path(__file__).resolve().parents[1]

sys.path.insert(0, str(BRIDGE_DIR))
import typing_indicator as typing_mod  # noqa: E402


class Recorder:
    """Records ``sender(chat_id)`` calls; optionally raises on every call."""

    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def __call__(self, chat_id):
        self.calls.append(chat_id)
        if self.fail:
            raise RuntimeError("network down")
        return {"ok": True}


class FakeClock:
    """Deterministic monotonic clock + sleep.

    ``sleep`` advances virtual time and, when ``stop_after`` is passed, sets the
    indicator's stop event — simulating the turn ending at that virtual second.
    """

    def __init__(self, stop_after=None):
        self.t = 0.0
        self.stop_after = stop_after
        self.stop_event = None  # bound to indicator._stop by the test
        self.sleeps = []

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds
        if (
            self.stop_after is not None
            and self.t >= self.stop_after
            and self.stop_event is not None
        ):
            self.stop_event.set()
        return self.stop_event is not None and self.stop_event.is_set()


def _inline_indicator(rec, clock, *, interval_s=4.0, cap_s=120.0):
    ind = typing_mod.TypingIndicator(
        "555", sender=rec, interval_s=interval_s, cap_s=cap_s,
        clock=clock.monotonic, sleep=clock.sleep, spawn_thread=False,
    )
    clock.stop_event = ind._stop
    return ind


# ---- deterministic, fake-clock tests ------------------------------------


def test_29s_turn_shows_at_least_seven_actions_and_stops_on_end():
    """The exact reported case: 29 s turn -> >= 7 actions, one END summary line."""
    rec = Recorder()
    clk = FakeClock(stop_after=29.0)
    ind = _inline_indicator(rec, clk, interval_s=4.0)

    ind.start()  # runs the loop inline; returns when the turn (stop_after) ends

    # 1 immediate + sends at t=4,8,...,28  -> 8 actions, comfortably >= 7.
    assert len(rec.calls) >= 7
    assert len(rec.calls) == ind._actions == 8
    # stops on end: the loop returned (inline) and no more sends happen.
    before = len(rec.calls)
    ind.stop()
    assert len(rec.calls) == before


def test_stops_on_end_via_explicit_stop_real_thread():
    rec = Recorder()
    ind = typing_mod.TypingIndicator("555", sender=rec, interval_s=0.02)
    ind.start()
    assert rec.calls == ["555"]  # immediate, before any interval
    deadline = time.time() + 2.0
    while len(rec.calls) < 3 and time.time() < deadline:
        time.sleep(0.005)
    assert len(rec.calls) >= 3  # it repeats
    ind.stop()
    after = len(rec.calls)
    time.sleep(0.1)
    assert len(rec.calls) == after  # and stops


def test_stops_on_error_sender_never_propagates():
    """A failing sender is absorbed: the loop keeps trying and stop() is safe."""
    rec = Recorder(fail=True)
    clk = FakeClock(stop_after=29.0)
    ind = _inline_indicator(rec, clk, interval_s=4.0)

    ind.start()  # must not raise

    assert ind._actions == 0
    assert ind._failures >= 7          # kept attempting despite every send failing
    assert ind._first_failure is not None
    ind.stop()                          # must not raise either


def test_cap_stops_a_never_stopped_indicator():
    """Without any stop(), the repeater self-terminates at cap_s (120 s)."""
    rec = Recorder()
    clk = FakeClock(stop_after=None)   # never signalled to stop
    ind = _inline_indicator(rec, clk, interval_s=4.0, cap_s=120.0)

    ind.start()

    assert ind._cap_hit is True
    # 1 immediate + sends at t=4..116 (29) -> bounded at 30, never unbounded.
    assert ind._actions == 30
    assert ind._actions <= 31


def test_one_summary_line_per_turn_at_the_end(caplog):
    rec = Recorder()
    clk = FakeClock(stop_after=29.0)
    ind = _inline_indicator(rec, clk, interval_s=4.0)

    with caplog.at_level(logging.WARNING, logger="typing_indicator"):
        ind.start()
        ind.stop()  # duplicate report must be suppressed

    summary = [r.getMessage() for r in caplog.records if "typing:" in r.getMessage()]
    assert len(summary) == 1, summary
    assert "typing: 8 actions over" in summary[0]
    # never a per-action line
    assert not [r for r in caplog.records if "first of this turn" in r.getMessage()]


def test_empty_chat_id_is_a_noop():
    rec = Recorder()
    ind = typing_mod.TypingIndicator(None, sender=rec)
    ind.start()
    ind.stop()
    assert rec.calls == []


def test_bot_api_sender_raises_without_a_token():
    sender = typing_mod.bot_api_sender("")
    with pytest.raises(RuntimeError):
        sender("555")


# --- S09 R12: failure cause in the single summary line, missing token no-op -----------

def test_summary_line_and_failure_code(caplog):
    rec = Recorder(fail=True)
    clk = FakeClock(stop_after=29.0)
    ind = _inline_indicator(rec, clk, interval_s=4.0)
    with caplog.at_level(logging.WARNING):
        ind.start()  # must not raise
        ind.stop()
    assert ind._actions == 0
    summary = [r.getMessage() for r in caplog.records if "typing:" in r.getMessage()]
    assert len(summary) == 1
    assert "failures=" in summary[0] and "code=TB-TYPING-SEND" in summary[0] and "first=RuntimeError" in summary[0]
    assert "network down" not in summary[0]  # the cause stays one class name, never a long message


def test_missing_token_is_a_noop_with_one_code_line(caplog):
    calls = []
    sender = typing_mod.bot_api_sender("")
    wrapped = lambda chat_id: calls.append(chat_id) or sender(chat_id)  # noqa: E731
    wrapped.has_token = sender.has_token
    ind = typing_mod.TypingIndicator("555", sender=wrapped)
    with caplog.at_level(logging.WARNING):
        ind.start()
        ind.stop()
    assert calls == []
    lines = [r.getMessage() for r in caplog.records if "code=TB-TYPING-NOTOKEN" in r.getMessage()]
    assert len(lines) == 1
    assert not [r for r in caplog.records if "typing:" in r.getMessage()]


def test_token_is_never_logged_when_the_sender_fails(caplog):
    token = "sk-test-0000"

    def leaky(chat_id):
        raise RuntimeError(f"https://api.telegram.org/bot{token}/sendChatAction refused")

    leaky.has_token = True
    typing_mod.redact.register_secret(token)
    clk = FakeClock(stop_after=9.0)
    ind = typing_mod.TypingIndicator("555", sender=leaky, clock=clk.monotonic, sleep=clk.sleep,
                                     spawn_thread=False)
    clk.stop_event = ind._stop
    with caplog.at_level(logging.WARNING):
        ind.start()
        ind.stop()
    assert all(token not in r.getMessage() for r in caplog.records)
