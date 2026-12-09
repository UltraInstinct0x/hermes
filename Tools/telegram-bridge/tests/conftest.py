"""Make the bridge modules importable as top-level modules for unit tests.

The real Hermes loader imports ``__init__.py`` as a package submodule; these tests run
against the pure modules directly (no gateway, no state.db), so the bridge directory is
put on ``sys.path``. ``outbound`` carries an import shim so it works either way.

The Hermes core symbols the plugin imports lazily are replaced by ``fake_hermes`` shims
installed into ``sys.modules`` before any plugin code runs (spec S09 R16).
"""

import sys
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
# Append (not insert): the bridge lives in a directory that contains a module named
# ``typing.py``; putting it ahead of stdlib would shadow the standard library for the
# whole pytest process. None of the imported bridge modules (inbound, deliver, outbound,
# botchat, presence, fakes) collide with a stdlib name, so append is sufficient.
for _p in (BRIDGE_DIR, TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

import fake_hermes  # noqa: E402

fake_hermes.install()

try:
    import pytest
except ImportError:  # unittest discovery without pytest
    pytest = None

if pytest is not None:

    @pytest.fixture(autouse=True)
    def _fresh_bridge_state(monkeypatch):
        """Reset fakes and process-level counters; clear owner/token env between tests."""
        import inbound
        import redact

        fake_hermes.STATE.reset()
        inbound.reset_counters()
        redact._secrets.clear()
        for name in ("HERMES_BOT_OWNER_TELEGRAM_ID", "TELEGRAM_HOME_CHANNEL", "TELEGRAM_BOT_TOKEN"):
            monkeypatch.delenv(name, raising=False)
        pkg = sys.modules.get("hermes_plugins.telegram_bridge")
        if pkg is not None:
            pkg.reset_state()
        yield
