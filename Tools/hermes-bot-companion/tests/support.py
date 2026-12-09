"""Import the plugin the way the Hermes loader does, with no Hermes installed.

The plugin directory is a package (it has __init__.py) that uses relative imports, so the tests
load it as ``hermes_plugins.hermes_bot_companion`` exactly like the clipboard plugin's tests do
(pytest.ini uses importlib mode so pytest does not try to import the directory itself). Pure
modules are then reached as ``pkg.core``, ``pkg.lanes`` and so on. Nothing here touches Hermes:
the lanes get fake ``tools.bot_live_delivery`` APIs, the model gets a fake appraiser.
"""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
PKG_NAME = "hermes_plugins.hermes_bot_companion"


def load_plugin():
    if PKG_NAME in sys.modules:
        return sys.modules[PKG_NAME]
    if "hermes_plugins" not in sys.modules:
        parent = types.ModuleType("hermes_plugins")
        parent.__path__ = []  # type: ignore[attr-defined]
        sys.modules["hermes_plugins"] = parent
    spec = importlib.util.spec_from_file_location(
        PKG_NAME, PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)])
    module = importlib.util.module_from_spec(spec)
    module.__package__ = PKG_NAME
    module.__path__ = [str(PLUGIN_DIR)]  # type: ignore[attr-defined]
    sys.modules[PKG_NAME] = module
    spec.loader.exec_module(module)
    return module


def sub(name: str):
    """A plugin submodule, e.g. sub('core')."""
    load_plugin()
    return importlib.import_module(f"{PKG_NAME}.{name}")


class FakeCtx:
    """Just enough of PluginContext: records registrations, never calls Hermes."""

    def __init__(self):
        self.tools, self.cli, self.unload = {}, {}, []
        self.llm = None

    def register_tool(self, **kw):
        self.tools[kw["name"]] = kw

    def register_cli_command(self, name, help, setup_fn, handler_fn=None, **kw):
        self.cli[name] = (setup_fn, handler_fn)

    def on_unload(self, callback):
        self.unload.append(callback)


# a fixed local time: Tuesday 2026-10-13 12:00 in Europe/Istanbul (UTC+3), inside 8-22
TZ = "Europe/Istanbul"
NOON = 1791882000.0  # 2026-10-13T09:00:00Z == 12:00 Istanbul
HOUR = 3600.0
