"""Outbound mirror tests (spec D4/D5, T5): Bot Chat only, presence-aware, once per turn."""

import conftest  # noqa: F401  (path + fake_hermes setup under unittest discovery)

import outbound
from fakes import RecordingSender

OWNER = "555"
FRESH = 1_000_000.0


def _mirror(sender, *, session_id="tip", final_text="reply", turn_id="t1",
            surfaces=None, now=FRESH, ledger=None):
    return outbound.mirror_reply(
        session_id=session_id,
        final_text=final_text,
        turn_id=turn_id,
        is_bot_chat_fn=lambda sid: sid == "tip",
        owner_chat_id=OWNER,
        send_fn=sender,
        surfaces=surfaces if surfaces is not None else {"desktop": now},
        now=now,
        ledger=ledger or outbound.MemoryLedger(),
    )


def test_bot_chat_reply_is_sent_once_silently_when_present():
    sender = RecordingSender()
    result = _mirror(sender, surfaces={"desktop": FRESH - 5})
    assert result["sent"] is True
    assert result["silent"] is True
    assert sender.calls == [{"chat_id": OWNER, "text": "reply", "silent": True}]


def test_stale_presence_rings():
    sender = RecordingSender()
    result = _mirror(sender, surfaces={"desktop": FRESH - 500})
    assert result["sent"] is True
    assert result["silent"] is False
    assert sender.calls[0]["silent"] is False


def test_absent_presence_rings():
    sender = RecordingSender()
    result = _mirror(sender, surfaces={})
    assert result["sent"] is True and result["silent"] is False


def test_non_bot_chat_session_sends_nothing():
    sender = RecordingSender()
    result = _mirror(sender, session_id="some-other-session")
    assert result == {"sent": False, "reason": "not-bot-chat"}
    assert sender.calls == []


def test_empty_final_text_sends_nothing():
    sender = RecordingSender()
    result = _mirror(sender, final_text="   ")
    assert result == {"sent": False, "reason": "empty"}
    assert sender.calls == []


def test_no_owner_chat_id_sends_nothing():
    sender = RecordingSender()
    result = outbound.mirror_reply(
        session_id="tip", final_text="reply", turn_id="t1",
        is_bot_chat_fn=lambda sid: True, owner_chat_id=None, send_fn=sender,
        surfaces={}, now=FRESH, ledger=outbound.MemoryLedger())
    assert result == {"sent": False, "reason": "no-owner-chat-id"}
    assert sender.calls == []


def test_same_turn_id_mirrored_twice_sends_once():
    sender = RecordingSender()
    ledger = outbound.MemoryLedger()
    first = _mirror(sender, turn_id="turn-9", ledger=ledger)
    second = _mirror(sender, turn_id="turn-9", ledger=ledger)
    assert first["sent"] is True
    assert second == {"sent": False, "reason": "duplicate"}
    assert len(sender.calls) == 1


def test_failed_send_is_not_recorded_so_a_retry_is_allowed():
    failing = RecordingSender(error="flood wait")
    ledger = outbound.MemoryLedger()
    first = _mirror(failing, turn_id="turn-1", ledger=ledger)
    assert first["sent"] is False and first["reason"] == "send-failed"
    retry = RecordingSender()
    second = _mirror(retry, turn_id="turn-1", ledger=ledger)
    assert second["sent"] is True and len(retry.calls) == 1


def test_ledger_falls_back_to_session_id_when_turn_id_empty():
    sender = RecordingSender()
    ledger = outbound.MemoryLedger()
    assert _mirror(sender, turn_id="", ledger=ledger)["sent"] is True
    assert _mirror(sender, turn_id="", ledger=ledger)["reason"] == "duplicate"


def test_decide_silent_uses_any_fresh_surface():
    assert outbound.decide_silent({"phone": FRESH - 1}, FRESH) is True
    assert outbound.decide_silent({"phone": FRESH - 1000}, FRESH) is False


# --- direct mirror for the deferred/CLI lane ---------------------------------------

def _mirror_cli(sender, *, delivery_id="delivery-1", surfaces=None, ledger=None):
    return outbound.mirror_cli_reply(
        delivery_id=delivery_id,
        final_text="cli reply",
        owner_chat_id=OWNER,
        send_fn=sender,
        surfaces=surfaces if surfaces is not None else {},
        now=FRESH,
        ledger=ledger or outbound.MemoryLedger(),
    )


def test_cli_mirror_uses_the_presence_rule_for_silent_vs_ring():
    present = RecordingSender()
    silent = _mirror_cli(present, delivery_id="d-present", surfaces={"desktop": FRESH - 1})
    assert silent["sent"] is True and silent["silent"] is True
    assert present.calls[0]["silent"] is True

    absent = RecordingSender()
    ring = _mirror_cli(absent, delivery_id="d-absent", surfaces={})
    assert ring["sent"] is True and ring["silent"] is False
    assert absent.calls[0]["silent"] is False


def test_cli_mirror_same_delivery_id_sends_once():
    sender = RecordingSender()
    ledger = outbound.MemoryLedger()
    first = _mirror_cli(sender, delivery_id="dup-id", ledger=ledger)
    second = _mirror_cli(sender, delivery_id="dup-id", ledger=ledger)
    assert first["sent"] is True
    assert second == {"sent": False, "reason": "duplicate"}
    assert len(sender.calls) == 1


def test_cli_mirror_requires_a_delivery_id():
    sender = RecordingSender()
    result = _mirror_cli(sender, delivery_id="")
    assert result == {"sent": False, "reason": "no-delivery-id"}
    assert sender.calls == []


# --- S09: 4096 split, passthrough, media, bot-chat guard, exactly-once (R7-R9b, R11, R13) ----

import logging


def _utf16(text):
    return len(text.encode("utf-16-le")) // 2


def _mirror_text(sender, text, *, turn_id="t1", ledger=None, is_bot_chat=True, surfaces=None):
    return outbound.mirror_reply(
        session_id="s1", final_text=text, turn_id=turn_id,
        is_bot_chat_fn=lambda _sid: is_bot_chat, owner_chat_id=OWNER,
        send_fn=sender, surfaces=surfaces or {}, now=FRESH,
        ledger=ledger if ledger is not None else outbound.MemoryLedger(),
    )


def test_split_4096_lossless():
    assert outbound.split_for_telegram("abc", 4096) == ["abc"]
    two = outbound.split_for_telegram("x" * 5000, 4096)
    assert [len(c) for c in two] == [4096, 904]
    text = "y" * 100 + "\n" + "z" * 4000 + "\n" + "w" * 4000
    chunks = outbound.split_for_telegram(text)
    assert "".join(chunks) == text
    assert chunks[0] == "y" * 100 + "\n"
    assert all(_utf16(c) <= 4096 for c in chunks)
    # astral characters count as two UTF-16 units and are never split in half
    emoji = "\U0001F600" * 3000
    parts = outbound.split_for_telegram(emoji)
    assert "".join(parts) == emoji and all(_utf16(p) <= 4096 for p in parts) and len(parts) == 2
    sender = RecordingSender()
    result = _mirror_text(sender, "x" * 5000)
    assert result["sent"] is True and result["chunks"] == 2
    assert [len(c["text"]) for c in sender.calls] == [4096, 904]
    one = RecordingSender()
    _mirror_text(one, "x" * 4096)
    assert len(one.calls) == 1


def test_failed_chunk_records_nothing_and_stops():
    class FailSecond(RecordingSender):
        def __call__(self, chat_id, text, silent):
            super().__call__(chat_id, text, silent)
            return {"error": "boom"} if len(self.calls) == 2 else {"message_id": 1}

    ledger = outbound.MemoryLedger()
    sender = FailSecond()
    result = _mirror_text(sender, "x" * 9000, ledger=ledger)
    assert result["sent"] is False and result["reason"] == "send-failed"
    assert len(sender.calls) == 2 and not ledger.contains("t1")


def test_markdown_passthrough():
    text = "*hi* _there_ [a](b) (c) <b>x</b> & `tick`\n```\ncode <>&\n```"
    sender = RecordingSender()
    _mirror_text(sender, text)
    assert sender.calls[0]["text"] == text
    plain = RecordingSender()
    _mirror_text(plain, "*hi* _there_ <b>x</b> `tick`")
    assert plain.calls[0]["text"] == "*hi* _there_ <b>x</b> `tick`"


def test_media_lines_stripped():
    sender = RecordingSender()
    _mirror_text(sender, "line one\nMEDIA:/tmp/secret.png\nline two")
    assert sender.calls[0]["text"] == "line one\nline two"
    assert all("/tmp/secret.png" not in c["text"] for c in sender.calls)
    lower = RecordingSender()
    _mirror_text(lower, "a\n  media:/x/y.png  \nb", turn_id="t2")
    assert lower.calls[0]["text"] == "a\nb"
    only = RecordingSender()
    result = _mirror_text(only, "MEDIA:/tmp/x.png")
    assert result == {"sent": False, "reason": "media-only"}
    assert only.calls == []
    assert outbound.sanitize_reply("no directives *here*") == "no directives *here*"


def test_non_bot_chat_sends_nothing():
    sender = RecordingSender()
    result = _mirror_text(sender, "hello", is_bot_chat=False)
    assert result == {"sent": False, "reason": "not-bot-chat"}
    assert sender.calls == []


def test_exactly_once():
    sender = RecordingSender()
    ledger = outbound.MemoryLedger()
    first = _mirror_text(sender, "hi", ledger=ledger)
    second = _mirror_text(sender, "hi", ledger=ledger)
    assert first["sent"] is True
    assert second == {"sent": False, "reason": "duplicate"}
    assert len(sender.calls) == 1
    failing = RecordingSender(error="down")
    assert _mirror_text(failing, "hi", turn_id="t9", ledger=ledger)["reason"] == "send-failed"
    assert not ledger.contains("t9")


def test_send_exception_logs_one_code_line(caplog):
    def boom(chat_id, text, silent):
        raise RuntimeError("socket closed")

    with caplog.at_level(logging.WARNING):
        result = _mirror_text(boom, "hi", turn_id="t-exc")
    assert result["reason"] == "send-failed"
    lines = [r.getMessage() for r in caplog.records if "code=TB-SEND" in r.getMessage()]
    assert len(lines) == 1 and "cause=RuntimeError: socket closed" in lines[0]
