"""Two ways in: the plugin's modules loaded as the Hermes loader names them (``hermes_plugins.hermes_bot_phone``,
no Hermes needed), and, with HERMES_SOURCE set, Hermes's own plugin manager and dashboard discovery in a
throwaway HERMES_HOME (test_hermes.py). Nothing touches ~/.hermes.

    HERMES_SOURCE=<hermes-agent checkout> <its venv>/bin/python -m pytest Tools/hermes-bot-phone/tests
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import sys
import tempfile
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1]
PKG_NAME = "hermes_plugins.hermes_bot_phone"
HOME = Path(tempfile.mkdtemp(prefix="hermes-bot-phone-test-"))
os.environ["HERMES_HOME"] = str(HOME)
SOURCE = Path(os.environ["HERMES_SOURCE"]).expanduser() if os.environ.get("HERMES_SOURCE") else None
if SOURCE:
    sys.path.insert(0, str(SOURCE))

# 2026-12-08 09:00 in Istanbul (UTC+3).
NOW = datetime(2026, 12, 8, 6, 0, tzinfo=timezone.utc).timestamp()


def load_plugin():
    if PKG_NAME in sys.modules:
        return sys.modules[PKG_NAME]
    if "hermes_plugins" not in sys.modules:
        parent = types.ModuleType("hermes_plugins")
        parent.__path__ = []  # type: ignore[attr-defined]
        sys.modules["hermes_plugins"] = parent
    spec = importlib.util.spec_from_file_location(PKG_NAME, PLUGIN_DIR / "__init__.py",
                                                  submodule_search_locations=[str(PLUGIN_DIR)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[PKG_NAME] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def pkg():
    return load_plugin()


@pytest.fixture
def store_mod(pkg):
    return importlib.import_module(f"{PKG_NAME}.store")


@pytest.fixture
def tools_mod(pkg):
    return importlib.import_module(f"{PKG_NAME}.tools")


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(store_mod, tmp_path, clock):
    return store_mod.PhoneStore(tmp_path, clock=clock)


def snapshot(**sharing):
    """A sync as Neo sends it (Neo/App/Phone/NeoPhoneSync.swift)."""
    shared = {"calendar": True, "reminders": True, "alarms": True, "shortcuts": True, "auto_add": False, **sharing}
    return {
        "device": {"id": "dev-0123456789", "name": "Test iPhone", "time_zone": "Europe/Istanbul", "app_version": "1"},
        "sharing": shared,
        "datasets": {
            "calendars": [
                {"id": "c_home", "kind": "event", "title": "Home", "writable": True, "default": True},
                {"id": "c_holidays", "kind": "event", "title": "Holidays", "writable": False},
                {"id": "c_list", "kind": "reminder", "title": "Errands", "writable": True, "default": True},
            ],
            "events": {"from": "2026-12-01T00:00:00+03:00", "to": "2027-01-08T00:00:00+03:00", "items": [
                {"id": "e_dentist", "calendar_id": "c_home", "title": "Dentist", "start": "2026-12-08T14:00:00+03:00",
                 "end": "2026-12-08T15:00:00+03:00", "location": "Main St"},
                {"id": "e_trip", "calendar_id": "c_home", "title": "Trip", "start": "2026-12-10T00:00:00+03:00",
                 "end": "2026-12-11T00:00:00+03:00", "all_day": True},
            ]},
            "reminders": [
                {"id": "r_milk", "list_id": "c_list", "title": "Buy milk", "due": "2026-12-08T18:00:00+03:00"},
                {"id": "r_done", "list_id": "c_list", "title": "Old thing", "completed": True},
            ],
            "alarms": [{"id": "a_1", "kind": "alarm", "label": "Gym", "fires_at": "2026-12-09T06:30:00+03:00",
                        "state": "scheduled"}],
            "shortcuts": [{"name": "Lights Off", "note": "Turns off the living room lights"}],
        },
    }
