"""pytest fixtures; the helpers live in support.py (importable once tests/ is on sys.path)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.append(str(TESTS_DIR))

from support import Clock, FakeCtx, FakeGbrain, FakeLlm, FakeMem0, load_plugin, make_db, sub  # noqa: E402


@pytest.fixture
def pkg():
    return load_plugin()


@pytest.fixture
def world(tmp_path):
    """A profile home with a state.db, an empty vault directory, a fake model and fake mem0."""
    home = tmp_path / "profiles" / "hermesbot"
    home.mkdir(parents=True)
    vault = tmp_path / "vault" / "(020) Sessions"
    vault.mkdir(parents=True)

    class World:
        pass
    w = World()
    w.home, w.vault, w.clock = home, vault, Clock()
    w.llm, w.mem0, w.gbrain = FakeLlm(), FakeMem0(), FakeGbrain()
    w.ctx = FakeCtx({"vault_dir": str(vault), "timezone": "Europe/Istanbul"}, llm=w.llm)
    w.make_db = lambda sessions, messages: make_db(home, sessions, messages)

    def fabric(**kw):
        runtime = sub("runtime")
        kw.setdefault("gbrain", w.gbrain)
        return runtime.Fabric(w.ctx, home, clock=w.clock, background=False, redactor=None,
                              mem0_factory=lambda settings: w.mem0, **kw)
    w.fabric = fabric
    return w
