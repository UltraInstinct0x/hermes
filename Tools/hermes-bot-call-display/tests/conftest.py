"""Load the plugin the way the Hermes loader does (hermes_plugins.hermes_bot_call_display), with no Hermes installed."""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1]
PKG_NAME = "hermes_plugins.hermes_bot_call_display"


def load_plugin():
    if PKG_NAME in sys.modules:
        return sys.modules[PKG_NAME]
    if "hermes_plugins" not in sys.modules:
        parent = types.ModuleType("hermes_plugins")
        parent.__path__ = []  # type: ignore[attr-defined]
        sys.modules["hermes_plugins"] = parent
    spec = importlib.util.spec_from_file_location(PKG_NAME, PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)])
    module = importlib.util.module_from_spec(spec)
    module.__package__ = PKG_NAME
    module.__path__ = [str(PLUGIN_DIR)]  # type: ignore[attr-defined]
    sys.modules[PKG_NAME] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def pkg():
    return load_plugin()


class FakeCtx:
    def __init__(self):
        self.tools = []

    def register_tool(self, **kwargs):
        self.tools.append(kwargs)


@pytest.fixture
def ctx():
    return FakeCtx()
