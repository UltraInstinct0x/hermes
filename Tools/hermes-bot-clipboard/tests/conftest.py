"""Import the plugin the way the Hermes loader does, plus tiny fake Hermes symbols.

The plugin imports ``tools.registry.tool_error`` lazily inside the handler; tests install a
fake ``tools.registry`` module so no hermes-agent core is needed.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent

if str(TESTS_DIR) not in sys.path:
    sys.path.append(str(TESTS_DIR))


def _install_fake_tools_registry() -> None:
    if "tools" in sys.modules and hasattr(sys.modules["tools"], "registry"):
        return
    tools = sys.modules.get("tools") or types.ModuleType("tools")
    tools.__path__ = []  # type: ignore[attr-defined]
    registry = types.ModuleType("tools.registry")

    def tool_error(message: str) -> str:
        return "ERROR: " + str(message)

    registry.tool_error = tool_error  # type: ignore[attr-defined]
    tools.registry = registry  # type: ignore[attr-defined]
    sys.modules["tools"] = tools
    sys.modules["tools.registry"] = registry


_install_fake_tools_registry()


def load_plugin():
    """Import ``__init__.py`` as ``hermes_plugins.hermes_bot_clipboard`` (loader shape)."""
    name = "hermes_plugins.hermes_bot_clipboard"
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
