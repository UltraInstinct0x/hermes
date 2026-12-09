"""The alias route. Needs fastapi + httpx (present in the Hermes venv on the box); skipped where they are not."""
from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
except Exception:  # noqa: BLE001
    FastAPI = None  # type: ignore[assignment]


@unittest.skipIf(FastAPI is None, "fastapi/httpx not installed here (run on the box venv)")
class AliasRoute(unittest.TestCase):
    def client(self, table: str) -> "TestClient":
        os.environ["BOX_VOICE_ALIASES"] = table
        spec = importlib.util.spec_from_file_location("box_voice_plugin_api_test", PLUGIN_DIR / "dashboard" / "plugin_api.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        app = FastAPI()
        app.include_router(mod.router, prefix="/api/plugins/box-voice")
        return TestClient(app)

    def test_serves_the_table_with_an_etag(self) -> None:
        res = self.client(str(PLUGIN_DIR / "data" / "aliases.json")).get("/api/plugins/box-voice/aliases")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["schema"], 1)
        self.assertEqual(body["etag"], res.headers["etag"].strip('"'))
        self.assertTrue(any(r["id"] == "chat-page" for r in body["rules"]))

    def test_conditional_get(self) -> None:
        c = self.client(str(PLUGIN_DIR / "data" / "aliases.json"))
        etag = c.get("/api/plugins/box-voice/aliases").headers["etag"]
        res = c.get("/api/plugins/box-voice/aliases", headers={"If-None-Match": etag})
        self.assertEqual(res.status_code, 304)

    def test_404_without_a_table(self) -> None:
        res = self.client("/nonexistent/aliases.json").get("/api/plugins/box-voice/aliases")
        self.assertEqual(res.status_code, 404)


if __name__ == "__main__":
    unittest.main()
