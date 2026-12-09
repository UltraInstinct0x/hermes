"""Bot Chat detection tests (spec D2/T4): title + compression tip resolution."""

import conftest  # noqa: F401  (path + fake_hermes setup under unittest discovery)

import botchat
from fakes import FakeDB


def test_resolves_row_id_when_no_compression_chain():
    db = FakeDB(title="Bot Chat", session_id="root")
    assert botchat.resolve_tip(db) == "root"


def test_resolves_compression_tip():
    db = FakeDB(title="Bot Chat", session_id="root", chain={"root": "tip-2"})
    assert botchat.resolve_tip(db) == "tip-2"


def test_other_title_is_not_bot_chat():
    db = FakeDB(title="Random Chat", session_id="root")
    assert botchat.resolve_tip(db) is None


def test_no_row_is_none():
    db = FakeDB(title=None, session_id="root")
    assert botchat.resolve_tip(db) is None


def test_is_bot_chat_session_matches_tip_only():
    db = FakeDB(title="Bot Chat", session_id="root", chain={"root": "tip-2"})
    assert botchat.is_bot_chat_session("tip-2", "/tmp/home", db=db) is True
    assert botchat.is_bot_chat_session("root", "/tmp/home", db=db) is False
    assert botchat.is_bot_chat_session("", "/tmp/home", db=db) is False
    assert botchat.is_bot_chat_session("other", "/tmp/home", db=db) is False


def test_missing_state_db_is_none(tmp_path):
    assert botchat.canonical_bot_chat_session_id(tmp_path) is None
