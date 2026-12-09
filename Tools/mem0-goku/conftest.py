"""Test setup: a throwaway HERMES_HOME and no MEM0_* from the real environment. Nothing in these
tests reaches a network, a gateway or ~/.hermes; helpers are in testkit.py."""

import os
import sys
import tempfile
from pathlib import Path

import pytest

os.environ["HERMES_HOME"] = tempfile.mkdtemp(prefix="mem0-goku-tests-")
for _key in [k for k in os.environ if k.startswith("MEM0_")]:
    del os.environ[_key]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from testkit import load_plugin  # noqa: E402


@pytest.fixture
def plugin():
    return load_plugin()
