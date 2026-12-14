"""``/app-widgets open`` (docs/widgets.md §11): the widgets still waiting on the person, across every
Bot and chat, for the app's Needs You; settled ones move to ``recent``. Read only, and never for a
messaging chat."""
from __future__ import annotations

import json

import pytest
from pathlib import Path

from harness import as_input, call, plugin_module, session

SPEC = Path(__file__).resolve().parents[1] / "spec"
APP = {"platform": "api_server", "session_id": "sess-app"}


def example(name: str, **changes) -> dict:
    payload = as_input(json.loads((SPEC / "examples" / f"{name}.json").read_text()))
    payload.update(changes)
    return {k: v for k, v in payload.items() if v is not None}


def make(widgets, payload, profile="hermes", session_id="sess-app"):
    widgets.mark_session(session_id)
    with session(platform="api_server", session_id=session_id, profile=profile):
        result = call(widgets, {"op": "create", "payload": payload}, session_id=session_id)
    assert "error" not in result, result
    return result


def act(widgets, op, profile="hermes", **args):
    with session(**APP, profile=profile):
        return call(widgets, {"op": op, **args}, session_id=APP["session_id"])


def listed(widgets, **args):
    with session(**APP):
        result = widgets.command("open", args)
    assert result["ok"], result
    return result


def test_an_open_choice_is_listed_with_its_bot_chat_and_labels(widgets):
    widget = make(widgets, example("choice-1"), profile="hermesbot")
    entry, = listed(widgets)["open"]
    assert entry["id"] == widget["id"] and entry["rev"] == 1 and entry["state"] == "open"
    assert (entry["type"], entry["style"], entry["select"], entry["other"]) == ("choice", "list", "one", False)
    assert entry["bot"] == "hermesbot" and entry["session_id"] == "sess-app" and entry["platform"] == "api_server"
    assert entry["title"] == "Flights to San Francisco" and entry["question"]
    assert entry["options"] == ["UA 1187 · 10:55 AM → 2:20 PM", "DL 1213 · 7:00 AM → 12:35 PM", "B6 915 · 1:20 PM → 4:45 PM"]
    assert entry["private"] is False and entry["requires_signature"] is False
    assert isinstance(entry["created_at"], float) and "settled_at" not in entry


def test_answered_resolved_and_expired_requests_move_to_recent(widgets, clock):
    answered = make(widgets, example("choice-1"))
    resolved = make(widgets, example("choice-1"))
    expiring = make(widgets, example("approval-1"), profile="chef-remy")  # expires 11:30 that morning
    assert {e["id"] for e in listed(widgets)["open"]} == {answered["id"], resolved["id"], expiring["id"]}
    claim = act(widgets, "claim", id=answered["id"], rev=1, action="answer", mid="m-1",
                values={"selected": ["ua1187"]}, device="iPhone")
    assert claim["result"] == "ok"
    assert act(widgets, "resolve", id=resolved["id"], state="done", answer={"selected": ["dl1213"]})["rev"] == 2
    clock.advance(minutes=20)
    result = listed(widgets)
    assert result["open"] == []
    states = {e["id"]: (e["state"], e.get("resolution")) for e in result["recent"]}
    assert states == {answered["id"]: ("answered", None), resolved["id"]: ("resolved", "done"),
                      expiring["id"]: ("expired", None)}
    assert result["recent"][0]["id"] == expiring["id"]  # settled last
    clock.advance(days=2)
    assert listed(widgets)["recent"] == []
    # One widget is read whatever its age: the app's check before it sends.
    assert listed(widgets, id=answered["id"])["recent"][0]["state"] == "answered"


def test_an_update_asks_again(widgets):
    widget = make(widgets, example("choice-1"))
    act(widgets, "claim", id=widget["id"], rev=1, action="answer", mid="m-1", values={"selected": ["ua1187"]})
    assert listed(widgets)["open"] == []
    assert act(widgets, "update", id=widget["id"], payload=example("choice-1"))["rev"] == 2
    entry, = listed(widgets)["open"]
    assert (entry["id"], entry["rev"]) == (widget["id"], 2)


def test_only_top_level_asking_widgets_count(widgets):
    make(widgets, example("metric-1"))
    make(widgets, example("choice-1", style="suggestions", question=None))
    stack = make(widgets, example("stack-2"), profile="ops")  # holds an approval
    entries = listed(widgets)["open"]
    assert all(e["type"] in ("approval", "choice", "form") for e in entries)
    assert not {e["id"] for e in entries} & set(stack["children"].values())
    assert all(e["style"] != "suggestions" for e in entries)


def test_a_private_or_signed_request_says_only_that_it_waits(widgets):
    private = make(widgets, example("approval-2"))  # private, can't be undone: signed
    form = make(widgets, example("form-1"))
    entries = {e["id"]: e for e in listed(widgets)["open"]}
    secret = entries[private["id"]]
    assert secret["private"] is True and secret["requires_signature"] is True
    assert not {"title", "question", "options"} & secret.keys()
    assert entries[form["id"]]["type"] == "form" and entries[form["id"]]["title"] == "Lake house in Tahoe"


def test_newest_first_and_capped(widgets, clock):
    core = plugin_module("core")
    ids = []
    for _ in range(core.OPEN_LIMIT + 3):
        ids.append(make(widgets, example("choice-1"))["id"])
        clock.advance(seconds=1)
    entries = listed(widgets)["open"]
    assert len(entries) == core.OPEN_LIMIT
    assert [e["created_at"] for e in entries] == sorted((e["created_at"] for e in entries), reverse=True)


def test_one_widget_and_bad_ids(widgets):
    widget = make(widgets, example("choice-1"))
    assert [e["id"] for e in listed(widgets, id=widget["id"])["open"]] == [widget["id"]]
    assert listed(widgets, id="w_nothere1") == {"ok": True, "open": [], "recent": []}
    with session(**APP):
        assert widgets.command("open", {"id": "../keys"})["ok"] is False
        assert widgets.command("open", {"id": 7})["ok"] is False


def test_open_is_for_the_app_only(widgets):
    make(widgets, example("choice-1"))
    with session(platform="telegram", session_id="sess-tg", chat_id="1"):
        refused = widgets.command("open", {})
    assert refused == {"ok": False, "error": "/app-widgets open is for the Hermes app, not telegram"}
    for platform in ("api_server", "cli"):
        with session(platform=platform, session_id="sess-ok"):
            assert len(widgets.command("open", {})["open"]) == 1


def test_open_reads_and_never_writes(widgets):
    make(widgets, example("choice-1"))
    files = {p: p.read_bytes() for p in widgets.store.dir.iterdir() if p.is_file()}
    listed(widgets)
    assert {p: p.read_bytes() for p in widgets.store.dir.iterdir() if p.is_file()} == files


def test_the_command_answers_one_line(hermes):
    plugins, _core = hermes
    handler = plugins.get_plugin_command_handler("app-widgets")
    for raw in ("open", "open {}", 'open {"id": "w_nothere1"}', "open not-json", "open []"):
        answer = handler(raw)
        assert "\n" not in answer and "ok" in json.loads(answer)


def test_a_replaced_question_no_longer_waits(widgets):
    old = make(widgets, example("choice-1"))
    new = make(widgets, example("choice-1", supersedes=old["id"]))
    assert [e["id"] for e in listed(widgets)["open"]] == [new["id"]]
    # The app's check before it sends: the old one isn't asked any more.
    assert listed(widgets, id=old["id"]) == {"ok": True, "open": [], "recent": []}


def test_a_replacement_in_another_chat_leaves_the_question_waiting(widgets):
    old = make(widgets, example("choice-1"))
    new = make(widgets, example("choice-1", supersedes=old["id"]), session_id="sess-other")
    assert {e["id"] for e in listed(widgets)["open"]} == {old["id"], new["id"]}
    assert [e["id"] for e in listed(widgets, id=old["id"])["open"]] == [old["id"]]


def test_an_answer_behind_face_id_is_marked_signed(widgets):
    action = {"id": "answer", "label": "Book it", "requires": "authentication"}
    make(widgets, example("choice-1", actions=[action]))
    entry, = listed(widgets)["open"]
    assert entry["requires_signature"] is True


def test_option_details_are_listed_with_their_labels(widgets):
    payload = example("choice-1")
    payload["options"] = [{"id": "std-a", "label": "Standard fare", "detail": "Refundable · $350"},
                          {"id": "std-b", "label": "Standard fare", "detail": "Non-refundable · $280"},
                          {"id": "none", "label": "Neither"}]
    make(widgets, payload)
    entry, = listed(widgets)["open"]
    assert entry["options"] == ["Standard fare", "Standard fare", "Neither"]
    assert entry["details"] == ["Refundable · $350", "Non-refundable · $280", None]


@pytest.mark.parametrize("platform", ["gui", "desktop", "local", "tui", "cli", "api_server"])
def test_open_answers_the_apps_own_chats(widgets, platform):
    """Neo sends `open` through a Bot's open Bot Chat, which Hermes binds as `gui` (run as `desktop`)."""
    make(widgets, example("choice-1"))
    with session(platform=platform, session_id="sess-app", chat_id="1"):
        answer = widgets.command("open", {})
    assert answer["ok"] is True
