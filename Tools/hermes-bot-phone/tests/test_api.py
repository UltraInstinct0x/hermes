"""Neo's routes, mounted the way hermes serve mounts them (/api/plugins/hermes-bot-phone/). Needs fastapi and
httpx (the Hermes venv has them); skipped where they are not."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from harness import HOME, PLUGIN_DIR, snapshot

fastapi = pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

PREFIX = "/api/plugins/hermes-bot-phone"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setitem(sys.modules, "hermes_constants", None)  # the root is HERMES_HOME here
    spec = importlib.util.spec_from_file_location("hermes_bot_phone_api_test", PLUGIN_DIR / "dashboard" / "plugin_api.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    app = fastapi.FastAPI()
    app.include_router(module.router, prefix=PREFIX)
    return TestClient(app)


def test_sync_answers_the_waiting_changes_and_outcome_closes_one(client, tmp_path):
    first = client.post(f"{PREFIX}/sync", json=snapshot())
    assert first.status_code == 200 and first.json() == {"ok": True, "changes": []}
    assert (tmp_path / "hermes-bot-phone" / "phone.sqlite3").exists()
    store_spec = importlib.util.spec_from_file_location("hermes_bot_phone_store_test", PLUGIN_DIR / "store.py")
    store_mod = importlib.util.module_from_spec(store_spec)
    store_spec.loader.exec_module(store_mod)
    store = store_mod.PhoneStore(tmp_path)
    queued = store.add_change(store.devices()[0], "add_reminder", {"title": "Milk"}, None, "Remind you: \"Milk\"")
    changes = client.get(f"{PREFIX}/changes", params={"device": "dev-0123456789"}).json()["changes"]
    assert changes[0]["id"] == queued["id"] and changes[0]["fields"] == {"title": "Milk"}
    done = client.post(f"{PREFIX}/outcome", json={"device_id": "dev-0123456789", "change_id": queued["id"],
                                                  "outcome": "applied", "item_id": "r_abc"})
    assert done.json() == {"ok": True, "state": "applied"}
    assert client.post(f"{PREFIX}/sync", json=snapshot()).json()["changes"] == []


def test_refusals(client):
    bad = client.post(f"{PREFIX}/sync", json={"device": {"id": "x"}})
    assert bad.status_code == 400 and bad.json()["error"] == "invalid"
    assert client.post(f"{PREFIX}/sync", content=b"not json").status_code == 400
    assert client.get(f"{PREFIX}/changes").status_code == 400
    unknown = client.post(f"{PREFIX}/outcome", json={"device_id": "dev-0123456789", "change_id": "ch_unknown123",
                                                     "outcome": "applied"})
    assert unknown.status_code == 404


def test_forget_and_info(client):
    client.post(f"{PREFIX}/sync", json=snapshot())
    assert client.post(f"{PREFIX}/forget", json={"device_id": "dev-0123456789"}).json() == {"ok": True, "forgotten": True}
    info = client.get(f"{PREFIX}/info").json()
    assert info["ok"] is True and info["version"] == "0.1.0"
    assert info["wake"] in ("no_push_plugin", "no_secret", "ready")
