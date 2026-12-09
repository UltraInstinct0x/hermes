"""The wake goes through hermes-bot-push's intake contract (its core.py), and never fails the tool."""
from __future__ import annotations

import importlib
import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from harness import PKG_NAME, PLUGIN_DIR

PUSH_CORE = PLUGIN_DIR.parent / "hermes-bot-push" / "core.py"


@pytest.fixture
def wake_mod(pkg):
    module = importlib.import_module(f"{PKG_NAME}.wake")
    module._core = None
    yield module
    module._core = None


@pytest.fixture
def intake():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = self.rfile.read(int(self.headers["content-length"]))
            received.append((self.headers.get("x-hermes-push-secret"), json.loads(body)))
            self.send_response(202)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/bff/internal/push-event", received
    server.shutdown()


CHANGE = {"id": "ch_test12345678", "kind": "add_event", "auto": False, "summary": "Add \"Lunch\", Wed 9 Dec, 12:30 to 13:30",
          "device_id": "dev-0123456789", "expires_at": 1765200000.5}


def test_posts_phone_changes_with_the_push_secret(wake_mod, intake, tmp_path, monkeypatch):
    url, received = intake
    home = tmp_path / "profiles" / "hermesbot"
    (home / "runtime" / "bff").mkdir(parents=True)
    (home / "runtime" / "bff" / "push-intake-secret").write_text("s" * 40)
    plugins = tmp_path / "plugins" / "hermes-bot-push"
    plugins.mkdir(parents=True)
    shutil.copy(PUSH_CORE, plugins / "core.py")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(wake_mod, "_home", lambda: home)
    wake = wake_mod.make_wake(lambda: tmp_path, spawn=lambda work: work(), env={"HERMES_BOT_PUSH_URL": url})
    wake(CHANGE)
    assert received == [("s" * 40, {"type": "phone.changes", "changeId": "ch_test12345678", "kind": "add_event",
                                    "auto": False, "title": "wants to add an event", "summary": CHANGE["summary"],
                                    "deviceId": "dev-0123456789", "expiresAt": 1765200000, "profile": "hermesbot"})]
    assert wake_mod.wake_state(tmp_path, home) == "ready"


def test_no_push_plugin_or_no_secret_is_quiet(wake_mod, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(wake_mod, "push_core_candidates", lambda here, home, root: [tmp_path / "missing.py"])
    monkeypatch.setattr(wake_mod, "_home", lambda: tmp_path)
    wake_mod.make_wake(lambda: tmp_path, spawn=lambda work: work())(CHANGE)
    assert "isn't installed" in caplog.text
    assert wake_mod.wake_state(tmp_path, tmp_path) == "no_push_plugin"
    wake_mod._core = None
    monkeypatch.setattr(wake_mod, "push_core_candidates", lambda here, home, root: [PUSH_CORE])
    monkeypatch.setenv("HERMES_BOT_PUSH_SECRET_FILE", str(tmp_path / "absent"))
    wake_mod.make_wake(lambda: tmp_path, spawn=lambda work: work())(CHANGE)
    assert "secret is not readable" in caplog.text
    assert wake_mod.wake_state(tmp_path, tmp_path) == "no_secret"
