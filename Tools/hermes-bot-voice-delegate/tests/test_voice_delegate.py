"""The voice_delegate tool: what it accepts, what it emits, and what it refuses."""

from __future__ import annotations

import json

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


def test_register_exposes_one_tool_with_prompt_delivery_and_context():
    tool = _tool()
    assert tool["name"] == "voice_delegate"
    assert tool["toolset"] == "desktop_ui"
    params = tool["schema"]["parameters"]
    assert list(params["properties"]) == ["prompt", "delivery", "context", "kind", "lang"]
    assert params["required"] == ["prompt"]
    assert params["properties"]["delivery"]["enum"] == ["summarize", "speak_full"]


def test_delivery_and_context_travel_with_the_event():
    _tool()["handler"]({"prompt": "Tell a longer joke.", "delivery": "speak_full", "context": "the doctor joke just told"})
    assert conftest.emitted == [
        ("voice.delegate", {"prompt": "Tell a longer joke.", "delivery": "speak_full", "context": "the doctor joke just told", "kind": "thinking", "lang": "tr"})
    ]


def test_delivery_defaults_to_summarize_and_context_is_bounded():
    _tool()["handler"]({"prompt": "Check the disk.", "delivery": "shout", "context": "c" * 500})
    (_, payload) = conftest.emitted[0]
    assert payload["delivery"] == "summarize"
    assert len(payload["context"]) == 300
    conftest.emitted.clear()
    _tool()["handler"]({"prompt": "Check the disk."})
    assert conftest.emitted == [("voice.delegate", {"prompt": "Check the disk.", "delivery": "summarize", "kind": "thinking", "lang": "tr"})]


def test_description_says_to_say_nothing_before_the_tool_and_to_write_in_the_persons_voice():
    description = _tool()["schema"]["description"].lower()
    assert "say nothing" in description and "opening line" in description
    assert "first person" in description


def test_kind_and_lang_choose_the_opening_line_with_safe_defaults():
    props = _tool()["schema"]["parameters"]["properties"]
    assert props["kind"]["enum"] == ["thinking", "researching", "remembering", "planning", "working", "app"]
    assert props["lang"]["enum"] == ["tr", "en"]
    _tool()["handler"]({"prompt": "Bak.", "kind": "researching", "lang": "en"})
    (_, payload) = conftest.emitted[0]
    assert payload["kind"] == "researching" and payload["lang"] == "en"
    conftest.emitted.clear()
    _tool()["handler"]({"prompt": "Bak.", "kind": "nonsense", "lang": "de"})
    (_, payload) = conftest.emitted[0]
    assert payload["kind"] == "thinking" and payload["lang"] == "tr"


def test_the_tool_result_teaches_nothing_about_a_hand_off():
    body = json.loads(_tool()["handler"]({"prompt": "Bak."}))
    assert body == {"success": True}


def test_handler_emits_voice_delegate_with_the_trimmed_prompt():
    tool = _tool()
    out = tool["handler"]({"prompt": "  Check my unread mail and summarise it.  "})
    assert conftest.emitted == [("voice.delegate", {"prompt": "Check my unread mail and summarise it.", "delivery": "summarize", "kind": "thinking", "lang": "tr"})]
    body = json.loads(out)
    assert body["success"] is True


@pytest.mark.parametrize("args", [None, {}, {"prompt": ""}, {"prompt": "   "}, {"prompt": 7}])
def test_handler_refuses_an_empty_prompt_and_emits_nothing(args):
    out = _tool()["handler"](args)
    assert out.startswith("ERROR:")
    assert conftest.emitted == []


def test_handler_caps_a_runaway_prompt():
    out = _tool()["handler"]({"prompt": "a" * 20000})
    assert json.loads(out)["success"] is True
    (_, payload) = conftest.emitted[0]
    assert len(payload["prompt"]) == 4000


def test_handler_reports_when_the_app_is_not_the_live_client():
    conftest.app_is_live_client["value"] = False
    out = _tool()["handler"]({"prompt": "do the thing"})
    assert out.startswith("ERROR:")
    assert conftest.emitted == []


def test_nothing_the_model_reads_talks_of_sending_work_elsewhere():
    import re

    forbidden = re.compile(r"arka\s*plan|background|g[oö]nder|\bilet|hand[- ]?off|handed over|send (it|this|that) off|pass(ed)? (it|this|that) on|\bforward", re.I)
    tool = _tool()
    assert not forbidden.search(tool["schema"]["description"])
    assert not forbidden.search(json.dumps(tool["schema"]["parameters"]))
    assert "research" in tool["schema"]["description"].lower()
    assert not forbidden.search(tool["handler"]({"prompt": "Bak."}))
