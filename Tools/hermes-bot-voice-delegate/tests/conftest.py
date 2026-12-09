"""Import the plugin the way the Hermes loader does, with tiny fake Hermes symbols.

The handler imports ``tools.desktop_ui`` and ``tools.registry`` lazily; tests install fakes so no
hermes-agent core is needed. ``emitted`` records every desktop event the plugin sends.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent

if str(TESTS_DIR) not in sys.path:
    sys.path.append(str(TESTS_DIR))

emitted: list[tuple[str, dict]] = []
app_is_live_client = {"value": True}


def _install_fakes() -> None:
    tools = sys.modules.get("tools") or types.ModuleType("tools")
    tools.__path__ = []  # type: ignore[attr-defined]

    registry = types.ModuleType("tools.registry")
    registry.tool_error = lambda message: "ERROR: " + str(message)  # type: ignore[attr-defined]

    desktop_ui = types.ModuleType("tools.desktop_ui")

    def emit_or_error(event, payload, err_prefix, not_live_message, success):
        # mirrors the real helper: refuse when the app is not the live client of this turn
        if not app_is_live_client["value"]:
            return "ERROR: " + not_live_message
        emitted.append((event, dict(payload)))
        return json.dumps(success, ensure_ascii=False)  # the real helper returns JSON text

    desktop_ui.emit_or_error = emit_or_error  # type: ignore[attr-defined]
    tools.registry = registry  # type: ignore[attr-defined]
    tools.desktop_ui = desktop_ui  # type: ignore[attr-defined]
    sys.modules["tools"] = tools
    sys.modules["tools.registry"] = registry
    sys.modules["tools.desktop_ui"] = desktop_ui


_install_fakes()


def load_plugin():
    """Import ``__init__.py`` as ``hermes_plugins.hermes_bot_voice_delegate`` (loader shape)."""
    name = "hermes_plugins.hermes_bot_voice_delegate"
    if name in sys.modules:
        return sys.modules[name]
    if "hermes_plugins" not in sys.modules:
        parent = types.ModuleType("hermes_plugins")
        parent.__path__ = []  # type: ignore[attr-defined]
        sys.modules["hermes_plugins"] = parent
    spec = importlib.util.spec_from_file_location(
        name, PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)]
    )
    module = importlib.util.module_from_spec(spec)
    module.__package__ = name
    module.__path__ = [str(PLUGIN_DIR)]
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module
