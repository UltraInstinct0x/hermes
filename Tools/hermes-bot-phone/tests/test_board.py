"""Telling the chat that raised a Board card when the person answers it in Needs You: one turn per answer, through
Neo's own calls (the kanban dashboard's comment and move-to-Ready routes) on a real board made by Hermes's own
``kanban_db``, in a throwaway kanban home. Never for a Bot's comment, an unblock without an answer, a card already
done, or a chat no host takes. Needs HERMES_SOURCE."""
from __future__ import annotations

import importlib
import importlib.util
import sys

import pytest
from harness import PKG_NAME, SOURCE

pytestmark = pytest.mark.skipif(SOURCE is None, reason="set HERMES_SOURCE to a Hermes Agent checkout")

CHAT = "sess-bot-chat"
KEY = f"agent:main:local:dm:{CHAT}"
ANSWER = "The second venue, on Friday at seven. Book a table for four and send the confirmation here."


@pytest.fixture
def board_mod(pkg):
    return importlib.import_module(f"{PKG_NAME}.board")


@pytest.fixture
def tell_mod(pkg):
    return importlib.import_module(f"{PKG_NAME}.tell")


@pytest.fixture
def kb(tmp_path, monkeypatch):
    """Hermes's kanban_db on an empty default board in this test's own kanban home."""
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path))
    for name in ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD"):
        monkeypatch.delenv(name, raising=False)
    from hermes_cli import kanban_db

    kanban_db.init_db()
    return kanban_db


@pytest.fixture
def neo(kb):
    """The dashboard's kanban routes, as Neo calls them through the gateway."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    spec = importlib.util.spec_from_file_location("hermes_bot_phone_kanban_routes",
                                                  SOURCE / "plugins" / "kanban" / "dashboard" / "plugin_api.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    app = FastAPI()
    app.include_router(module.router, prefix="/api/plugins/kanban")
    client = TestClient(app)

    def answer(task_id: str, text: str = ANSWER, *, move: bool = True) -> None:
        # docs/neo-requests.md "Board questions": the comment (author dashboard), then the move to Ready.
        assert client.post(f"/api/plugins/kanban/tasks/{task_id}/comments", json={"body": text}).json() == {"ok": True}
        if move:
            assert client.patch(f"/api/plugins/kanban/tasks/{task_id}", json={"status": "ready"}).status_code == 200

    return answer


@pytest.fixture
def answers(board_mod, tmp_path, clock):
    return board_mod.BoardAnswers(tmp_path, clock=clock)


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


def _conn():
    from hermes_cli import kanban_db_connect

    return kanban_db_connect.connect_closing()


def teller(tell_mod, answers, ctx, profile="default"):
    return tell_mod.Teller(ctx, [tell_mod.BoardTells(answers)], profile)


def key(profile="default", chat=CHAT):
    return f"agent:{'main' if profile == 'default' else profile}:local:dm:{chat}"


@pytest.fixture
def card(kb, answers):
    """A card a Bot made in its Bot Chat (recorded by the plugin's kanban_create hook), blocked on the person."""

    def make(*, profile="default", chat=CHAT, kind="needs_input", recorded=True, creator=None):
        with _conn() as conn:
            task_id = kb.create_task(conn, title="Pick a venue", assignee="hermesbot", created_by=profile,
                                     session_id=chat, creator_task_id=creator)
            if kind != "none":
                assert kb.block_task(conn, task_id, kind=kind, reason="Which venue?")
        if recorded and creator is None:
            answers.record_origin(task_id, key(profile, chat), chat, profile)
        return task_id

    return make


def test_an_answer_starts_one_turn_in_the_chat_that_raised_the_card(card, neo, answers, tell_mod):
    task_id = card()
    ctx = Ctx()
    told = teller(tell_mod, answers, ctx)
    assert told.tick() == 0  # the first look marks where the board is
    neo(task_id)
    assert told.tick() == 1 and told.tick() == 0
    [(key, text)] = ctx.turns
    assert key == KEY
    assert text.startswith(f'[Board card {task_id} answered: "{ANSWER}"]')
    assert "hermesbot's worker carries on" in text and "don't redo that work" in text
    assert "don't comment on, unblock or complete the card" in text and "exactly [SILENT]" in text


def test_a_long_answer_is_cut_to_200_characters(card, kb, neo, answers, tell_mod):
    task_id = card()
    ctx = Ctx()
    told = teller(tell_mod, answers, ctx)
    told.tick()
    neo(task_id, "word " * 100)
    told.tick()
    quoted = ctx.turns[0][1].split('answered: "', 1)[1].split('"]', 1)[0]
    assert len(quoted) == 200 and quoted.endswith("…")


def test_a_bots_comment_starts_no_turn(card, kb, answers, tell_mod):
    task_id = card()
    ctx = Ctx()
    told = teller(tell_mod, answers, ctx)
    told.tick()
    with _conn() as conn:
        kb.add_comment(conn, task_id, "hermesbot", "Going with the second venue.")  # as kanban_comment writes it
        assert kb.unblock_task(conn, task_id)
    assert told.tick() == 0 and ctx.turns == [] and answers.answers() == []


def test_an_unblock_without_an_answer_starts_no_turn(card, kb, neo, answers, tell_mod):
    task_id = card()
    ctx = Ctx()
    told = teller(tell_mod, answers, ctx)
    told.tick()
    with _conn() as conn:
        assert kb.unblock_task(conn, task_id)  # dragged to Ready on the Board, nothing said
    assert told.tick() == 0 and ctx.turns == []
    # A comment after the move belongs to no answer either.
    neo(task_id, move=False)
    assert told.tick() == 0 and ctx.turns == []


def test_a_stopped_card_is_not_an_answer(card, kb, neo, answers, tell_mod):
    task_id = card(kind="transient")
    ctx = Ctx()
    told = teller(tell_mod, answers, ctx)
    told.tick()
    neo(task_id, "Try again")
    assert told.tick() == 0 and ctx.turns == []


def test_a_card_blocked_on_the_board_is_answered_like_needs_input(card, kb, neo, answers, tell_mod):
    """An untyped block (moved to Blocked on the Board) is in Needs You too (BoardCardAttention.needsYou)."""
    task_id = card(kind="capability")
    other = card(kind="none")
    with _conn() as conn:
        assert kb.block_task(conn, other, reason="moved on the Board")
    ctx = Ctx()
    told = teller(tell_mod, answers, ctx)
    told.tick()
    neo(task_id)
    neo(other)
    assert told.tick() == 2 and {text.split()[2] for _, text in ctx.turns} == {task_id, other}


def test_an_answer_is_told_once_whatever_happens_twice(card, kb, neo, answers, board_mod, tell_mod, tmp_path, clock):
    task_id = card()
    first, second = Ctx(), Ctx()
    a = teller(tell_mod, answers, first)
    b = teller(tell_mod, board_mod.BoardAnswers(tmp_path, clock=clock), second)  # another process, same file
    a.tick(), b.tick()
    # Two comments before one move to Ready: one answer, the latest comment quoted.
    neo(task_id, "The first venue", move=False)
    neo(task_id, "No, the second one")
    assert a.tick() + b.tick() == 1 and a.tick() + b.tick() == 0
    [(_, text)] = first.turns + second.turns
    assert '"No, the second one"' in text


def test_a_new_question_on_the_same_card_is_a_new_answer(card, kb, neo, answers, tell_mod):
    task_id = card()
    ctx = Ctx()
    told = teller(tell_mod, answers, ctx)
    told.tick()
    neo(task_id, "Friday")
    told.tick()
    with _conn() as conn:
        # Another kind: a second needs_input block in a row is a loop, which core sends to Triage (not Needs You).
        assert kb.block_task(conn, task_id, kind="capability", reason="May I pay the deposit?")
    neo(task_id, "Seven")
    assert told.tick() == 1
    assert [text.split('answered: "')[1].split('"')[0] for _, text in ctx.turns] == ["Friday", "Seven"]


def test_a_card_already_done_starts_no_turn(card, kb, neo, answers, tell_mod):
    done, archived = card(), card()
    ctx = Ctx()
    told = teller(tell_mod, answers, ctx)
    told.tick()
    neo(done)
    neo(archived)
    with _conn() as conn:  # the worker finished before the poll came round
        assert kb.complete_task(conn, done, result="Booked", force=True)
        assert kb.archive_task(conn, archived)
    assert told.tick() == 0 and ctx.turns == []
    assert {row["state"] for row in answers.answers()} == {"skipped"}


def test_a_chat_no_host_takes_gets_no_turn_and_is_given_up(card, kb, neo, answers, tell_mod, clock):
    task_id = card()
    gone = Ctx(takes=False)  # the chat isn't a live session any more
    told = teller(tell_mod, answers, gone)
    told.tick()
    neo(task_id)
    assert told.tick() == 0
    for wait in (30, 120, 600, 1800):
        clock.now += wait - 1
        assert told.tick() == 0 and answers.answers()[0]["state"] == "due"
        clock.now += 1
        assert told.tick() == 0
    assert answers.answers()[0]["state"] == "gave_up"
    clock.now += 3600
    assert teller(tell_mod, answers, Ctx()).tick() == 0 and gone.turns == []


def test_a_chat_opened_later_is_told_then(card, kb, neo, answers, tell_mod, clock):
    task_id = card()
    told = teller(tell_mod, answers, Ctx(takes=False))
    told.tick()
    neo(task_id)
    told.tick()
    clock.now += 30
    ctx = Ctx()
    assert teller(tell_mod, answers, ctx).tick() == 1 and ctx.turns[0][0] == KEY


def test_each_profile_tells_only_its_own_chats(card, kb, neo, answers, tell_mod):
    task_id = card(profile="hermesbot")
    default, pilot = Ctx(), Ctx()
    root, bot = teller(tell_mod, answers, default), teller(tell_mod, answers, pilot, profile="hermesbot")
    root.tick(), bot.tick()
    neo(task_id)
    assert root.tick() == 0 and bot.tick() == 1
    assert pilot.turns[0][0] == key("hermesbot") and default.turns == []


def test_a_card_a_worker_made_under_the_chats_card_tells_that_chat(card, kb, neo, answers, tell_mod):
    parent = card(kind="none")
    child = card(creator=parent)  # a worker's card under it: same session, creator_task_id
    ctx = Ctx()
    told = teller(tell_mod, answers, ctx)
    told.tick()
    neo(child)
    assert told.tick() == 1 and ctx.turns[0][0] == KEY


def test_a_card_from_no_chat_is_not_told(card, kb, neo, answers, tell_mod):
    task_id = card(recorded=False)  # made from the CLI, the dashboard or cron: no chat recorded
    ctx = Ctx()
    told = teller(tell_mod, answers, ctx)
    told.tick()
    neo(task_id)
    assert told.tick() == 0 and ctx.turns == []


def test_answers_from_before_the_first_look_are_not_told(card, kb, neo, answers, tell_mod):
    task_id = card()
    neo(task_id)
    ctx = Ctx()
    assert teller(tell_mod, answers, ctx).tick() == 0 and ctx.turns == []


def test_a_process_without_a_gateway_leaves_the_board_alone(kb, neo, answers, tell_mod):
    class Manager:
        has_gateway_message_injector = False

    serve = Ctx()
    serve._manager = Manager()
    assert teller(tell_mod, answers, serve).tick() == 0
    assert not answers.path.exists()  # it never even looked


def test_silent_is_a_machinery_reply_in_core(card, kb, neo, answers, tell_mod):
    """The turn ``inject_message`` admits is an internal event, so core lets a bare [SILENT] reply vanish."""
    from gateway.config import Platform
    from gateway.platforms.event import MessageEvent, MessageType
    from gateway.response_filters import display_kind_for_event, is_intentional_silence_response, silence_allowed
    from gateway.session import SessionSource

    task_id = card()
    ctx = Ctx()
    told = teller(tell_mod, answers, ctx)
    told.tick()
    neo(task_id)
    told.tick()
    source = SessionSource(platform=Platform.LOCAL, chat_id=CHAT, chat_type="dm")
    event = MessageEvent(text=ctx.turns[0][1], message_type=MessageType.TEXT, source=source, internal=True,
                         allow_gateway_control=False)
    assert silence_allowed(display_kind_for_event(event))
    assert is_intentional_silence_response("[SILENT]")


def test_a_failing_board_never_stops_phone_outcomes(tell_mod, answers):
    class Broken:
        def tells_due(self, profile):
            raise RuntimeError("disk")

    class Phone:
        name, given_up = "phone outcome", "left to pending"

        def due(self, profile):
            return True

        def claim(self, profile):
            return [("ch_1", KEY, "note", "the outcome of ch_1")]

        def release(self, ref):
            return "due"

    ctx = Ctx()
    assert tell_mod.Teller(ctx, [tell_mod.BoardTells(Broken()), Phone()], "default").tick() == 1


def test_a_scripts_cli_comment_is_not_an_answer(card, kb, answers, tell_mod):
    task_id = card()
    ctx = Ctx()
    told = teller(tell_mod, answers, ctx)
    told.tick()
    with _conn() as conn:
        kb.add_comment(conn, task_id, "user", "done by a script")  # `hermes kanban comment` with no profile
        assert kb.unblock_task(conn, task_id)
    assert told.tick() == 0 and ctx.turns == []


def test_an_answer_on_a_deleted_board_is_dropped(card, kb, neo, answers, tell_mod, tmp_path):
    task_id = card()
    told = teller(tell_mod, answers, Ctx(takes=False))
    told.tick()
    neo(task_id)
    told.tick()  # found, offered, nobody took it
    for name in ("kanban.db", "kanban.db-wal", "kanban.db-shm"):
        (tmp_path / name).unlink(missing_ok=True)
    answers.clock.now += 30
    assert told.tick() == 0 and answers.answers()[0]["state"] == "skipped"
