"""Telling the asking chat: an outcome from the phone starts one turn there, never two, never in a chat no host takes,
and never for an expiry, a lost change or one the Bot took back. Also the schema step from version 1 and the
cancel_change action."""
from __future__ import annotations

import importlib
import json
import sqlite3

import pytest
from harness import PKG_NAME, snapshot

KEY = "agent:main:local:dm:sess-bot-chat"
ASKER = {"key": KEY, "session": "sess-bot-chat", "profile": "default"}
DEVICE = "dev-0123456789"


@pytest.fixture
def tell_mod(pkg):
    return importlib.import_module(f"{PKG_NAME}.tell")


class Ctx:
    """A plugin context whose host takes (or refuses) every turn, as ``inject_message`` answers."""

    def __init__(self, takes: bool = True) -> None:
        self.takes = takes
        self.turns: list[tuple[str, str]] = []

    def inject_message(self, content: str, role: str = "user", *, session_key: str | None = None, origin=None) -> bool:
        assert role == "user" and origin is None
        if self.takes:
            self.turns.append((session_key, content))
        return self.takes


@pytest.fixture
def shared(store):
    store.ingest(snapshot())
    return store


def queue(store, asker=ASKER, kind="set_timer", summary="Timer \"Tea\" for 5 min"):
    change = store.add_change(store.devices()[0], kind, {"seconds": 300}, None, summary, asker=asker)
    store.pending_for(DEVICE)  # the phone fetched it
    return change["id"]


def answer(store, change_id, outcome="applied", **extra):
    return store.record_outcome({"device_id": DEVICE, "change_id": change_id, "outcome": outcome, **extra})


def teller(tell_mod, store, ctx, profile="default"):
    return tell_mod.Teller(ctx, [tell_mod.PhoneTells(lambda: store)], profile)


def test_an_outcome_starts_one_turn_in_the_asking_chat(tell_mod, shared):
    change_id = queue(shared)
    assert answer(shared, change_id) == {"ok": True, "state": "applied"}
    ctx = Ctx()
    assert teller(tell_mod, shared, ctx).tick() == 1
    [(key, text)] = ctx.turns
    assert key == KEY
    assert text.startswith(f"[Phone change {change_id} was applied on Test iPhone: Timer \"Tea\" for 5 min]")
    assert "neo_phone pending" in text and "[SILENT]" in text
    # The Bot heard it: its next write doesn't report it again.
    assert shared.unreported() == []


def test_it_never_tells_twice(tell_mod, shared):
    change_id = queue(shared)
    answer(shared, change_id)
    first, second = Ctx(), Ctx()
    assert teller(tell_mod, shared, first).tick() == 1
    assert teller(tell_mod, shared, second).tick() == 0, "another process finds nothing left to tell"
    assert teller(tell_mod, shared, first).tick() == 0
    # The phone answers again (a push and a foreground check both delivered it): that stands, and isn't told.
    assert answer(shared, change_id, "dismissed")["duplicate"] is True
    assert teller(tell_mod, shared, first).tick() == 0
    assert len(first.turns) == 1 and second.turns == []


def test_a_chat_no_host_takes_gets_no_turn_and_pending_still_reports_it(tell_mod, shared, clock):
    change_id = queue(shared)
    answer(shared, change_id, "failed", note="Calendar access was turned off")
    gone = Ctx(takes=False)
    teller_ = teller(tell_mod, shared, gone)
    assert teller_.tick() == 0
    assert teller_.tick() == 0, "not tried again before its wait"
    store_mod = importlib.import_module(f"{PKG_NAME}.store")
    for wait in store_mod.TELL_RETRY_S:
        clock.now += wait
        assert teller_.tick() == 0
    clock.now += 10 ** 6
    assert teller_.tick() == 0
    assert gone.turns == []
    with sqlite3.connect(shared.path) as db:
        assert db.execute("SELECT tell, tell_tries FROM changes WHERE id = ?", (change_id,)).fetchone() == \
            ("gave_up", len(store_mod.TELL_RETRY_S) + 1)
    # Left to pending: the next write's earlier_changes says how it went.
    [earlier] = shared.unreported()
    assert earlier["change_id"] == change_id and earlier["state"] == "failed"


def test_a_chat_opened_later_is_told_then(tell_mod, shared, clock):
    change_id = queue(shared)
    answer(shared, change_id, "dismissed")
    ctx = Ctx(takes=False)
    assert teller(tell_mod, shared, ctx).tick() == 0
    ctx.takes = True
    clock.now += 30
    assert teller(tell_mod, shared, ctx).tick() == 1
    assert f"{change_id} was declined" in ctx.turns[0][1]


def test_a_bot_that_already_read_the_outcome_is_not_told(tell_mod, shared):
    change_id = queue(shared)
    answer(shared, change_id)
    assert [c["change_id"] for c in shared.changes()] == [change_id]  # pending, before the poll
    ctx = Ctx()
    assert teller(tell_mod, shared, ctx).tick() == 0 and ctx.turns == []


def test_nobody_to_tell(tell_mod, shared, clock):
    untold = queue(shared, asker=None)
    other_profile = queue(shared, asker={**ASKER, "profile": "scout"})
    expires = queue(shared)
    answer(shared, untold)
    answer(shared, other_profile)
    clock.now += 8 * 24 * 3600  # the third expires unanswered (fetched, never answered)
    shared.pending_for(DEVICE)  # the phone's next fetch sweeps it to expired
    ctx = Ctx()
    assert teller(tell_mod, shared, ctx).tick() == 0, "no chat, another profile's chat, an expiry"
    assert teller(tell_mod, shared, ctx, profile="scout").tick() == 1
    assert ctx.turns[0][1].startswith(f"[Phone change {other_profile} ")
    assert expires not in json.dumps(ctx.turns)


def test_sharing_turned_off_tells_nobody(tell_mod, shared):
    queue(shared)
    shared.forget(DEVICE)
    ctx = Ctx()
    assert teller(tell_mod, shared, ctx).tick() == 0 and ctx.turns == []


def test_a_process_without_a_gateway_leaves_the_tell(tell_mod, shared):
    change_id = queue(shared)
    answer(shared, change_id)

    class Manager:
        has_gateway_message_injector = False
        has_tui_message_injector = False

    serve = Ctx()
    serve._manager = Manager()
    assert teller(tell_mod, shared, serve).tick() == 0 and serve.turns == []
    desktop_host = Ctx()  # hermes serve's desktop chat host: a TUI host, not the gateway
    desktop_host._manager = Manager()
    desktop_host._manager.has_tui_message_injector = True
    assert teller(tell_mod, shared, desktop_host).tick() == 0 and desktop_host.turns == []
    gateway = Ctx()
    gateway._manager = Manager()
    gateway._manager.has_gateway_message_injector = True
    assert teller(tell_mod, shared, gateway).tick() == 1


def test_a_host_that_raises_took_nothing(tell_mod, shared, clock):
    change_id = queue(shared)
    answer(shared, change_id)

    class Broken(Ctx):
        def inject_message(self, *args, **kwargs):
            raise RuntimeError("loop closed")

    assert teller(tell_mod, shared, Broken()).tick() == 0
    clock.now += 30
    ctx = Ctx()
    assert teller(tell_mod, shared, ctx).tick() == 1


def test_silent_is_a_machinery_reply_in_core(tell_mod, shared):
    """The turn ``inject_message`` admits is an internal event, so core lets a bare [SILENT] reply vanish."""
    pytest.importorskip("gateway.response_filters")
    from gateway.config import Platform
    from gateway.platforms.event import MessageEvent, MessageType
    from gateway.response_filters import display_kind_for_event, is_intentional_silence_response, silence_allowed
    from gateway.session import SessionSource

    change_id = queue(shared)
    answer(shared, change_id)
    ctx = Ctx()
    teller(tell_mod, shared, ctx).tick()
    source = SessionSource(platform=Platform.LOCAL, chat_id="sess-bot-chat", chat_type="dm")
    # As gateway/run_plugin_injection.py builds the admitted event.
    event = MessageEvent(text=ctx.turns[0][1], message_type=MessageType.TEXT, source=source, internal=True,
                         allow_gateway_control=False)
    assert silence_allowed(display_kind_for_event(event))
    assert is_intentional_silence_response("[SILENT]")
    person = MessageEvent(text="hi", message_type=MessageType.TEXT, source=source)
    assert not silence_allowed(display_kind_for_event(person)), "a person's turn always gets a visible reply"


# --- the Bot takes a change back -----------------------------------------------------------------


def test_cancel_change_takes_back_a_waiting_change(tools_mod, shared):
    with tools_mod.asking(ASKER):
        queued = json.loads(tools_mod.run(lambda: tools_mod.handle_phone(
            shared, {"action": "set_timer", "seconds": 300, "label": "Tea"}), "neo_phone"))
        assert "don't ask them to remember" in queued["note"]
        assert "isn't told" not in queued["note"]
        done = json.loads(tools_mod.run(lambda: tools_mod.handle_calendar(
            shared, {"action": "cancel_change", "change_id": queued["change_id"]}), "neo_calendar"))
        again = json.loads(tools_mod.run(lambda: tools_mod.handle_phone(
            shared, {"action": "cancel_change", "change_id": queued["change_id"]}), "neo_phone"))
    assert done["ok"] is True and done["status"] == "withdrawn"
    assert shared.pending_for(DEVICE) == [], "the phone isn't offered it any more"
    assert again["ok"] is False and again["error"] == "not_waiting"
    assert shared.unreported() == [], "the Bot that took it back isn't told about it"


def test_another_bot_cant_take_it_back(tools_mod, shared):
    change_id = queue(shared)
    with tools_mod.asking({**ASKER, "profile": "scout"}):
        refused = json.loads(tools_mod.run(lambda: tools_mod.handle_phone(
            shared, {"action": "cancel_change", "change_id": change_id}), "neo_phone"))
    assert refused["error"] == "not_found"
    assert [c["id"] for c in shared.pending_for(DEVICE)] == [change_id]


def test_a_withdrawn_change_the_phone_already_held_still_reports_and_tells(tell_mod, shared):
    change_id = queue(shared)  # fetched
    shared.withdraw(change_id, "default")
    assert answer(shared, change_id) == {"ok": True, "state": "applied"}
    ctx = Ctx()
    assert teller(tell_mod, shared, ctx).tick() == 1
    never_fetched = shared.add_change(shared.devices()[0], "set_timer", {"seconds": 60}, None, "Timer", asker=ASKER)["id"]
    shared.withdraw(never_fetched, "default")
    assert answer(shared, never_fetched)["state"] == "withdrawn"
    assert teller(tell_mod, shared, ctx).tick() == 0


def test_a_write_outside_a_chat_says_it_cant_be_told(tools_mod, shared):
    queued = json.loads(tools_mod.run(lambda: tools_mod.handle_phone(
        shared, {"action": "set_timer", "seconds": 300}), "neo_phone"))
    assert "isn't told" in queued["note"] and "until pending shows applied" in queued["note"]


# --- the schema --------------------------------------------------------------------------------


def test_a_version_1_store_gains_the_asker_columns(store_mod, tmp_path):
    path = store_mod.store_path(tmp_path)
    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as db:
        for statement in store_mod._SCHEMA_V1:
            db.execute(statement)
        db.execute("INSERT INTO changes (id, device_id, kind, fields, summary, auto, state, created_at, expires_at) "
                   "VALUES ('ch_oldchange1', ?, 'set_timer', '{}', 'Timer', 0, 'waiting', 0, 9e12)", (DEVICE,))
        db.execute("PRAGMA user_version = 1")
    store = store_mod.PhoneStore(tmp_path)
    store.ingest(snapshot())
    assert answer(store, "ch_oldchange1") == {"ok": True, "state": "applied"}
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == store_mod.SCHEMA_VERSION == 2
        assert db.execute("SELECT state, tell FROM changes").fetchone() == ("applied", None), \
            "a change from before has no chat to tell"


def test_the_phone_is_told_which_bot_asked(shared):
    # Neo shows a waiting change under the Bot that asked, in Bots → Needs You (docs/neo-phone.md §2).
    asked = queue(shared)
    untold = queue(shared, asker=None)
    wire = {c["id"]: c for c in shared.pending_for(DEVICE)}
    assert wire[asked]["profile"] == ASKER["profile"]
    assert "profile" not in wire[untold]
