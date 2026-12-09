import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest


class Context:
    def __init__(self):
        self.hooks = {}
        self.rpc = {}

    def register_hook(self, name, handler):
        self.hooks[name] = handler

    def register_rpc(self, name, handler):
        self.rpc[name] = handler

    def opened(self, id, kind="approval", params=None):
        self.hooks["on_session_prompt"](
            session_id="S", kind=kind, prompt_id=id, execution_generation=1,
            params=params if params is not None else {"command": "inspect", "choices": ["once", "deny"]},
        )

    def settled(self, id):
        self.hooks["on_session_prompt_settled"](
            session_id="S", kind="approval", prompt_id=id, execution_generation=1, reason="settled",
        )

    def read(self, name, **params):
        return self.rpc[name](params, session_id=None)


@pytest.fixture
def register(monkeypatch):
    state = ModuleType("hermes_state")
    state.get_hermes_home = lambda: None
    monkeypatch.setitem(sys.modules, "hermes_state", state)
    plugin_file = Path(__file__).resolve().parents[1] / "__init__.py"
    spec = importlib.util.spec_from_file_location("ledger_plugin", plugin_file)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)

    def for_home(home):
        home.mkdir(exist_ok=True)
        state.get_hermes_home = lambda: home
        ctx = Context()
        module.register(ctx)
        return ctx

    return for_home


def test_open_and_settle_persist_one_opaque_id_in_the_owning_profile(register, tmp_path):
    first = register(tmp_path / "first")
    second = register(tmp_path / "second")
    assert set(first.rpc) == {"list", "history"}
    first.opened("same-id")
    original = first.read("list")["open"][0]
    first.opened("same-id")
    second.opened("same-id")
    first.settled("missing")
    assert first.read("list")["open"] == [original]
    first.settled("same-id")
    first.settled("same-id")
    after = first.read("list", profile="first")
    assert after["open_count"] == 0
    assert after["recent"][0]["state"] == "settled"
    assert after["recent"][0]["ledger_id"] == original["ledger_id"]
    assert second.read("list")["open"][0]["ledger_id"] != original["ledger_id"]
    with pytest.raises(ValueError):
        first.read("list", home=str(tmp_path / "second"))


def test_new_observer_never_presents_unverified_rows_as_pending(register, tmp_path):
    first = register(tmp_path)
    first.opened("left-open")
    first.opened("finished")
    first.settled("finished")
    original = first.read("list")["open"][0]["ledger_id"]
    restarted = register(tmp_path)
    after = restarted.read("list")
    assert after["open"] == []
    rows = {row["request_id"]: row for row in restarted.read("history")["requests"]}
    assert rows["left-open"]["ledger_id"] == original
    assert rows["left-open"]["state"] == "unverified"
    assert rows["finished"]["state"] == "settled"
    restarted.opened("new")
    assert [row["request_id"] for row in restarted.read("list")["open"]] == ["new"]


def test_oversized_clarification_does_not_break_list_or_history(register, tmp_path):
    ctx = register(tmp_path)
    ctx.opened("approval")
    ctx.opened("clarify", "clarify", {
        "questions": [{"question": '"\\💬' * 9000, "choices": ["💬" * 5000] * 10}] * 30,
        "answer": "never stored",
    })
    for rows in (ctx.read("list")["open"], ctx.read("history")["requests"]):
        by_id = {row["request_id"]: row for row in rows}
        assert by_id["approval"]["choices"] == ["once", "deny"]
        assert by_id["clarify"]["details_omitted"]
        assert by_id["clarify"]["choices"] is None
        assert "never stored" not in json.dumps(rows)


def test_history_round_trips_at_equal_timestamps(register, tmp_path, monkeypatch):
    ctx = register(tmp_path)
    module = sys.modules["ledger_plugin.ledger"]
    monkeypatch.setattr(module.time, "time", lambda: 42.0)
    for id in ("a", "b", "c"):
        ctx.opened(id)
    first = ctx.read("history", limit=2)
    assert [row["request_id"] for row in first["requests"]] == ["c", "b"]
    second = ctx.read("history", limit=2, before=first["next_before"], before_id="b")
    assert [row["request_id"] for row in second["requests"]] == ["a"]
    assert second["next_before"] is None
