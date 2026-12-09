"""pytest fixtures; the helpers live in support.py (importable once tests/ is on sys.path)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.append(str(TESTS_DIR))

from support import FakeCtx, load_plugin, sub  # noqa: E402


@pytest.fixture
def pkg():
    return load_plugin()


@pytest.fixture
def core():
    return sub("core")


@pytest.fixture
def ctx():
    return FakeCtx()
