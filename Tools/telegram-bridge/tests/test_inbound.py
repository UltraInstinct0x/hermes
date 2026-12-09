"""Inbound owner-proof + skip decision tests (spec D1, T2, F5).

Owner decisions: only the owner's Telegram DM routes; every other sender is ignored
(fail closed, no pairing); the owner id comes from env or the profile home channel,
never hardcoded.
"""

import conftest  # noqa: F401  (path + fake_hermes setup under unittest discovery)

import inbound
from fakes import FakeEvent, FakeSource

OWNER = "555"


def test_owner_dm_skips_and_delivers_exact_text():
    calls = []
    event = FakeEvent("hello bot", FakeSource(user_id=OWNER, chat_id=OWNER, chat_type="dm"))
    result = inbound.decide(event, owner_chat_id=OWNER, deliver=calls.append)
    assert result["action"] == "skip"
    assert result["reason"] == inbound.REASON_ROUTED
    assert calls == ["hello bot"]


def test_non_owner_is_ignored_without_delivering():
    calls = []
    event = FakeEvent("let me in", FakeSource(user_id="999", chat_id="999", chat_type="dm"))
    result = inbound.decide(event, owner_chat_id=OWNER, deliver=calls.append)
    assert result == {"action": "skip", "reason": inbound.REASON_NON_OWNER}
    assert calls == []


def test_group_chat_is_ignored():
    calls = []
    event = FakeEvent("hi all", FakeSource(user_id=OWNER, chat_id="-100", chat_type="group"))
    assert inbound.decide(event, owner_chat_id=OWNER, deliver=calls.append)["action"] == "skip"
    assert calls == []


def test_bot_sender_is_ignored():
    calls = []
    event = FakeEvent("beep", FakeSource(user_id=OWNER, chat_id=OWNER, is_bot=True))
    assert inbound.decide(event, owner_chat_id=OWNER, deliver=calls.append)["action"] == "skip"
    assert calls == []


def test_unknown_owner_ignores_everything():
    calls = []
    event = FakeEvent("hi", FakeSource(user_id=OWNER, chat_id=OWNER))
    assert inbound.decide(event, owner_chat_id=None, deliver=calls.append)["action"] == "skip"
    assert calls == []


def test_non_telegram_platform_is_left_alone():
    calls = []
    event = FakeEvent("hi", FakeSource(platform="discord", user_id=OWNER, chat_id=OWNER))
    result = inbound.decide(event, owner_chat_id=OWNER, deliver=calls.append)
    assert result == {"action": "allow"}
    assert calls == []


def test_owner_dm_without_chat_id_match_is_ignored():
    # user_id matches but chat_id differs (e.g. a forwarded context) -> fail closed.
    calls = []
    event = FakeEvent("hi", FakeSource(user_id=OWNER, chat_id="777", chat_type="dm"))
    assert inbound.decide(event, owner_chat_id=OWNER, deliver=calls.append)["action"] == "skip"
    assert calls == []


def test_delivery_failure_still_skips_the_telegram_session():
    def boom(_text):
        raise RuntimeError("mailbox down")

    event = FakeEvent("hi", FakeSource(user_id=OWNER, chat_id=OWNER))
    result = inbound.decide(event, owner_chat_id=OWNER, deliver=boom)
    assert result == {"action": "skip", "reason": inbound.REASON_DELIVER_FAILED}


# --- owner id resolution ---------------------------------------------------------

def test_owner_env_takes_precedence_over_home_channel():
    env = {inbound.OWNER_ENV: "111", inbound.HOME_CHANNEL_ENV: "222"}
    assert inbound.resolve_owner_chat_id(env=env, config_home_channel=lambda: "333") == "111"


def test_home_channel_env_used_when_owner_env_absent():
    env = {inbound.HOME_CHANNEL_ENV: "222"}
    assert inbound.resolve_owner_chat_id(env=env, config_home_channel=lambda: "333") == "222"


def test_config_home_channel_used_as_last_resort():
    assert inbound.resolve_owner_chat_id(env={}, config_home_channel=lambda: "333") == "333"


def test_no_owner_source_resolves_to_none():
    assert inbound.resolve_owner_chat_id(env={}, config_home_channel=lambda: None) is None
    assert inbound.resolve_owner_chat_id(env={}, config_home_channel=lambda: "") is None


def test_owner_id_is_never_hardcoded():
    # Sanity: with no env and no config the resolver yields None (no baked-in id).
    assert inbound.resolve_owner_chat_id(env={}, config_home_channel=lambda: None) is None


# --- S09: counted drops, rate limit, idempotency, ordering, media (R3-R6, R9a, R14) ----

import asyncio
import logging
import time

import deliver
import outbound
import ratelimit
from fakes import load_package


def _owner_event(text="hello bot", **kwargs):
    return FakeEvent(text, FakeSource(user_id=OWNER, chat_id=OWNER, chat_type="dm"), **kwargs)


def _codes(caplog):
    return [r.getMessage() for r in caplog.records if "code=TB-" in r.getMessage()]


def test_non_owner_counted_and_dropped(caplog):
    calls = []
    with caplog.at_level(logging.WARNING):
        event = FakeEvent("hello", FakeSource(user_id="999", chat_id="999", chat_type="dm"))
        result = inbound.decide(event, owner_chat_id=OWNER, deliver=calls.append)
        assert result == {"action": "skip", "reason": inbound.REASON_NON_OWNER}
        assert calls == []
        lines = _codes(caplog)
        assert len(lines) == 1
        assert "code=TB-INBOUND-NONOWNER count=1 chat_type=dm has_user=true owner=present" in lines[0]
        assert "hello" not in lines[0]
        inbound.decide(event, owner_chat_id=None, deliver=calls.append)
        assert "count=2" in _codes(caplog)[1] and "owner=MISSING" in _codes(caplog)[1]


def test_non_telegram_is_allowed_silently(caplog):
    calls = []
    event = FakeEvent("hi", FakeSource(platform="discord"))
    with caplog.at_level(logging.WARNING):
        assert inbound.decide(event, owner_chat_id=OWNER, deliver=calls.append) == {"action": "allow"}
    assert calls == [] and caplog.records == []


def test_rate_limit(caplog):
    now = [0.0]
    limiter = ratelimit.SlidingWindowLimiter(20, 60, clock=lambda: now[0])
    calls = []
    results = []
    with caplog.at_level(logging.WARNING):
        for n in range(21):
            now[0] = n * 0.5  # all 21 inside one 60 s window
            results.append(inbound.decide(_owner_event(f"m{n}", message_id=str(n)), owner_chat_id=OWNER,
                                          deliver=calls.append, rate_limiter=limiter))
    assert [r["reason"] for r in results[:20]] == [inbound.REASON_ROUTED] * 20
    assert results[20] == {"action": "skip", "reason": inbound.REASON_RATE_LIMITED}
    assert len(calls) == 20
    assert "code=TB-INBOUND-RATE count=21 limit=20 window_s=60" in _codes(caplog)[0]
    now[0] = 61.0  # the window rolls: allowed again
    again = inbound.decide(_owner_event("later", message_id="99"), owner_chat_id=OWNER,
                           deliver=calls.append, rate_limiter=limiter)
    assert again["reason"] == inbound.REASON_ROUTED


def test_limiter_counts_only_inside_window():
    now = [0.0]
    limiter = ratelimit.SlidingWindowLimiter(2, 60, clock=lambda: now[0])
    assert limiter.allow("a") and limiter.allow("a") and not limiter.allow("a")
    assert limiter.count("a") == 2 and limiter.count("b") == 0
    now[0] = 60.0
    assert limiter.count("a") == 0 and limiter.allow("a")


def test_idempotent_by_update_id(caplog):
    calls = []
    ledger = outbound.MemoryLedger(max_size=4096)
    first = _owner_event("a", message_id="1", platform_update_id=1001)
    again = _owner_event("a", message_id="2", platform_update_id=1001)  # new message id, same update
    with caplog.at_level(logging.WARNING):
        r1 = inbound.decide(first, owner_chat_id=OWNER, deliver=calls.append, ledger=ledger)
        r2 = inbound.decide(again, owner_chat_id=OWNER, deliver=calls.append, ledger=ledger)
    assert r1["reason"] == inbound.REASON_ROUTED
    assert r2 == {"action": "skip", "reason": inbound.REASON_DUPLICATE}
    assert calls == ["a"]
    assert any("code=TB-INBOUND-DUP key=" in line for line in _codes(caplog))


def test_idempotent_falls_back_to_chat_and_message_id():
    calls = []
    ledger = outbound.MemoryLedger(max_size=4096)
    ev1 = _owner_event("a", message_id="42")
    ev2 = _owner_event("a", message_id="42")
    assert inbound.delivery_key(ev1) == deliver.delivery_id_for("telegram", "555", "42")
    assert inbound.decide(ev1, owner_chat_id=OWNER, deliver=calls.append, ledger=ledger)["reason"] == inbound.REASON_ROUTED
    assert inbound.decide(ev2, owner_chat_id=OWNER, deliver=calls.append, ledger=ledger)["reason"] == inbound.REASON_DUPLICATE
    assert calls == ["a"]


def test_failed_delivery_is_not_recorded_so_a_replay_can_retry(caplog):
    ledger = outbound.MemoryLedger(max_size=4096)

    def boom(_text):
        raise RuntimeError("mailbox down")

    with caplog.at_level(logging.WARNING):
        result = inbound.decide(_owner_event(platform_update_id=7), owner_chat_id=OWNER,
                                deliver=boom, ledger=ledger)
    assert result == {"action": "skip", "reason": inbound.REASON_DELIVER_FAILED}
    assert "code=TB-INBOUND-DELIVER cause=RuntimeError: mailbox down" in _codes(caplog)[0]
    calls = []
    retry = inbound.decide(_owner_event(platform_update_id=7), owner_chat_id=OWNER,
                           deliver=calls.append, ledger=ledger)
    assert retry["reason"] == inbound.REASON_ROUTED and calls == ["hello bot"]


def test_ordering_is_serialized(monkeypatch):
    module = load_package()
    module.reset_state()
    monkeypatch.setenv("HERMES_BOT_OWNER_TELEGRAM_ID", OWNER)
    events = []

    def fake_deliver_inbound(home, text, *, profile="", delivery_id=None, **_):
        events.append(f"start:{text}")
        if text == "first":
            time.sleep(0.05)
        events.append(f"end:{text}")
        return {"lane": "live", "receipt": {}}

    monkeypatch.setattr(module.deliver_mod, "deliver_inbound", fake_deliver_inbound)

    async def run():
        one = _owner_event("first", message_id="1", platform_update_id=1)
        two = _owner_event("second", message_id="2", platform_update_id=2)
        return await asyncio.gather(
            module._on_pre_gateway_dispatch(event=one),
            module._on_pre_gateway_dispatch(event=two),
        )

    results = asyncio.run(run())
    assert [r["reason"] for r in results] == [inbound.REASON_ROUTED] * 2
    assert events == ["start:first", "end:first", "start:second", "end:second"]


def test_replayed_update_through_the_hook_delivers_once(monkeypatch):
    module = load_package()
    module.reset_state()
    monkeypatch.setenv("HERMES_BOT_OWNER_TELEGRAM_ID", OWNER)
    texts = []
    monkeypatch.setattr(module.deliver_mod, "deliver_inbound",
                        lambda home, text, **k: texts.append(text) or {"lane": "live", "receipt": {}})

    async def run():
        for message_id in ("1", "2"):
            await module._on_pre_gateway_dispatch(
                event=_owner_event("hi", message_id=message_id, platform_update_id=500))

    asyncio.run(run())
    assert texts == ["hi"]


def test_media_caption():
    calls = []
    inbound.decide(_owner_event("", media_types=["photo"], media_urls=["/tmp/x/secret.jpg"]),
                   owner_chat_id=OWNER, deliver=calls.append)
    inbound.decide(_owner_event("look at this", media_types=["photo"]),
                   owner_chat_id=OWNER, deliver=calls.append)
    assert calls == ["[telegram media: photo]", "look at this"]
    assert all("/tmp" not in c for c in calls)


def test_fail_closed_matrix():
    cases = {
        "user mismatch": FakeSource(user_id="999", chat_id=OWNER),
        "chat mismatch": FakeSource(user_id=OWNER, chat_id="999"),
        "group": FakeSource(user_id=OWNER, chat_id=OWNER, chat_type="group"),
        "channel": FakeSource(user_id=OWNER, chat_id=OWNER, chat_type="channel"),
        "bot": FakeSource(user_id=OWNER, chat_id=OWNER, is_bot=True),
    }
    for label, source in cases.items():
        calls = []
        result = inbound.decide(FakeEvent("x", source), owner_chat_id=OWNER, deliver=calls.append)
        assert result == {"action": "skip", "reason": inbound.REASON_NON_OWNER}, label
        assert calls == [], label
    calls = []
    unknown = inbound.decide(_owner_event(), owner_chat_id=None, deliver=calls.append)
    assert unknown["reason"] == inbound.REASON_NON_OWNER and calls == []


def test_owner_id_resolution_order_and_codes(caplog):
    assert inbound.resolve_owner_chat_id(env={"HERMES_BOT_OWNER_TELEGRAM_ID": " 7 ", "TELEGRAM_HOME_CHANNEL": "8"}) == "7"
    assert inbound.resolve_owner_chat_id(env={"TELEGRAM_HOME_CHANNEL": "8"}) == "8"

    def boom():
        raise RuntimeError("config unreadable")

    with caplog.at_level(logging.WARNING):
        assert inbound.resolve_owner_chat_id(env={}, config_home_channel=boom) is None
    assert "code=TB-OWNER-RESOLVE cause=RuntimeError: config unreadable" in _codes(caplog)[0]


# --- Telegram has no secure channel: a credential typed here is held back, never delivered or logged -------------

# Built from parts so no scanner mistakes a test fixture for a real credential.
_FAKE_GH = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
_FAKE_SK = "sk" + "-" + "ant-" + "a1B2c3D4e5F6g7H8i9J0k1L2"


def test_a_message_that_looks_like_a_credential_is_held_back_and_the_owner_is_told(caplog):
    for text in (f"here is my token {_FAKE_GH}", _FAKE_SK, "-----BEGIN OPENSSH PRIVATE KEY-----\nabc"):
        delivered, told = [], []
        event = FakeEvent(text, FakeSource(user_id=OWNER, chat_id=OWNER, chat_type="dm"))
        with caplog.at_level(logging.WARNING):
            result = inbound.decide(event, owner_chat_id=OWNER, deliver=delivered.append, on_secret=lambda: told.append(1))
        assert result == {"action": "skip", "reason": inbound.REASON_SECRET_HELD}
        assert delivered == [], "a credential never becomes a Bot Chat message"
        assert told == [1], "the owner is told plainly"
        assert _FAKE_GH not in caplog.text and _FAKE_SK not in caplog.text, "the text is never logged"


def test_ordinary_messages_are_still_delivered_and_the_reply_is_plain():
    delivered = []
    text = "my token is in the vault, please use sk later"
    event = FakeEvent(text, FakeSource(user_id=OWNER, chat_id=OWNER, chat_type="dm"))
    result = inbound.decide(event, owner_chat_id=OWNER, deliver=delivered.append, on_secret=lambda: None)
    assert result["reason"] == inbound.REASON_ROUTED and delivered == [text]
    assert "—" not in inbound.SECRET_HELD_REPLY
    assert "not accepted in Telegram chat" in inbound.SECRET_HELD_REPLY


def test_a_failing_reply_never_breaks_the_decision():
    def boom():
        raise RuntimeError("telegram down")

    event = FakeEvent(_FAKE_GH, FakeSource(user_id=OWNER, chat_id=OWNER, chat_type="dm"))
    assert inbound.decide(event, owner_chat_id=OWNER, deliver=lambda t: None, on_secret=boom)["reason"] == inbound.REASON_SECRET_HELD
