"""Plugin registration + manifest (loader shape, like the other box plugins)."""

from __future__ import annotations

import conftest  # noqa: F401  (path + fake tools.registry setup)

from pathlib import Path

from conftest import load_plugin

PLUGIN_DIR = Path(__file__).resolve().parents[1]


class FakeCtx:
    def __init__(self) -> None:
        self.tools = []

    def register_tool(self, **kwargs) -> None:
        self.tools.append(kwargs)


def test_manifest_declares_the_tool():
    text = (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: hermes-bot-clipboard" in text
    assert "clipboard_bridge" in text


def test_register_wires_the_tool():
    module = load_plugin()
    ctx = FakeCtx()
    module.register(ctx)
    assert len(ctx.tools) == 1
    tool = ctx.tools[0]
    assert tool["name"] == "clipboard_bridge"
    assert tool["toolset"] == "desktop_ui"
    assert callable(tool["handler"])
    schema = tool["schema"]
    assert schema["parameters"]["required"] == []
    assert set(schema["parameters"]["properties"]["action"]["enum"]) == {
        "sync",
        "status",
        "start_display",
    }
    assert schema["parameters"]["properties"]["action"]["default"] == "sync"
    assert set(schema["parameters"]["properties"]["direction"]["enum"]) == {
        "mac_to_box",
        "box_to_mac",
        "status",
    }
    assert set(schema["parameters"]["properties"]["kind"]["enum"]) == {
        "text",
        "image",
        "file",
    }
