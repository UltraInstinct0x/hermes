"""The app_voice tool: what it accepts, what it emits, and what it refuses."""

from __future__ import annotations

import pytest

import conftest
from conftest import load_plugin


@pytest.fixture(autouse=True)
def _reset():
    conftest.emitted.clear()
    conftest.app_is_live_client["value"] = True
    yield


class FakeCtx:
    def __init__(self) -> None:
        self.tools = []

    def register_tool(self, **kwargs) -> None:
        self.tools.append(kwargs)


def _tool():
    ctx = FakeCtx()
    load_plugin().register(ctx)
    return ctx.tools[0]


def test_register_exposes_one_desktop_ui_tool_with_the_two_actions_only():
    tool = _tool()
    assert tool["name"] == "app_voice"
    assert tool["toolset"] == "desktop_ui"
    schema = tool["schema"]
    assert schema["parameters"]["properties"]["action"]["enum"] == ["set_mode", "stop_call"]
    assert schema["parameters"]["properties"]["mode"]["enum"] == ["live", "free", "auto"]
    assert schema["parameters"]["required"] == ["action"]


def test_the_description_tells_the_model_it_cannot_start_a_call_and_must_be_asked():
    text = _tool()["schema"]["description"]
    assert "cannot start a call" in text
    assert "ONLY when the person asks" in text


def test_set_mode_emits_voice_control_with_the_mode():
    result = _tool()["handler"]({"action": "set_mode", "mode": "free"})
    assert conftest.emitted == [("voice.control", {"action": "set_mode", "mode": "free"})]
    assert result["success"] is True
    assert result["mode"] == "free"
    assert "next call" in result["note"]


def test_stop_call_emits_voice_control_without_a_mode():
    result = _tool()["handler"]({"action": "stop_call"})
    assert conftest.emitted == [("voice.control", {"action": "stop_call"})]
    assert result["success"] is True
    assert "mode" not in result


def test_input_is_normalized_case_and_padding():
    _tool()["handler"]({"action": " SET_MODE ", "mode": " Auto "})
    assert conftest.emitted == [("voice.control", {"action": "set_mode", "mode": "auto"})]


@pytest.mark.parametrize("action", ["start", "start_call", "call", "", None, "mute"])
def test_the_agent_can_never_start_a_call_or_invent_an_action(action):
    result = _tool()["handler"]({"action": action})
    assert isinstance(result, str) and result.startswith("ERROR:")
    assert "cannot be started by the agent" in result
    assert conftest.emitted == []


@pytest.mark.parametrize("mode", ["turbo", "", None, "gpt-live"])
def test_set_mode_with_a_bad_mode_is_refused_and_nothing_is_sent(mode):
    result = _tool()["handler"]({"action": "set_mode", "mode": mode})
    assert isinstance(result, str) and result.startswith("ERROR:")
    assert "live, free, auto" in result
    assert conftest.emitted == []


def test_missing_args_do_not_crash():
    for args in (None, {}):
        assert _tool()["handler"](args).startswith("ERROR:")
    assert conftest.emitted == []


def test_without_the_app_as_live_client_it_says_so_and_sends_nothing():
    conftest.app_is_live_client["value"] = False
    result = _tool()["handler"]({"action": "stop_call"})
    assert result.startswith("ERROR:")
    assert "live client of this turn" in result
    assert conftest.emitted == []


def test_manifest_matches_the_tool():
    text = (conftest.PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: hermes-bot-voice" in text
    assert "app_voice" in text
