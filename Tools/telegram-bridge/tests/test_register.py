"""Plugin registration test (spec T1): manifest + register() wire the two hooks.

Loads the package the same way the Hermes plugin loader does (importlib spec by path,
module name ``hermes_plugins.telegram_bridge`` — see
``hermes_cli/plugins_loader.py:655-705``) with a fake plugin context.
"""

import conftest  # noqa: F401  (path + fake_hermes setup under unittest discovery)

from pathlib import Path

from fakes import load_package

BRIDGE_DIR = Path(__file__).resolve().parents[1]


class FakeCtx:
    def __init__(self):
        self.hooks = []

    def register_hook(self, name, callback):
        self.hooks.append((name, callback))


def _load_package():
    return load_package()


def test_manifest_declares_the_two_hooks():
    text = (BRIDGE_DIR / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: telegram-bridge" in text
    assert "pre_gateway_dispatch" in text
    assert "on_stream_end" in text


def test_register_wires_both_hooks():
    module = _load_package()
    ctx = FakeCtx()
    module.register(ctx)
    names = sorted(name for name, _ in ctx.hooks)
    assert names == ["on_stream_end", "pre_gateway_dispatch"]
    callbacks = dict(ctx.hooks)
    assert callable(callbacks["on_stream_end"])
    assert callable(callbacks["pre_gateway_dispatch"])
