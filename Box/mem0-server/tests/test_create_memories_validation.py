import importlib
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient


os.environ["AUTH_DISABLED"] = "true"
os.environ["MEM0_TELEMETRY"] = "false"


class MemoryStub:
    def __init__(self):
        self.calls = []
        self.read_calls = []

    def add(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        return {"results": []}

    def get_all(self, **kwargs):
        self.read_calls.append(kwargs)
        return {"results": []}


with patch("server_state.initialize_state"):
    main = importlib.import_module("main")


def memory_payload(**identifiers):
    return {
        "messages": [{"role": "user", "content": "Remember this"}],
        **identifiers,
    }


class CreateMemoryValidationTests(unittest.TestCase):
    def setUp(self):
        self.memory_stub = MemoryStub()
        self.memory_patch = patch.object(main, "get_memory_instance", return_value=self.memory_stub)
        self.logging_patch = patch.object(main, "_persist_request_log", return_value=None)
        self.memory_patch.start()
        self.logging_patch.start()
        self.client = TestClient(main.app)

    def tearDown(self):
        self.client.close()
        self.logging_patch.stop()
        self.memory_patch.stop()

    def test_goku_requires_agent_id(self):
        response = self.client.post("/memories", json=memory_payload(user_id="goku"))

        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.memory_stub.calls, [])

    def test_goku_rejects_malformed_agent_id(self):
        # The live validator checks the id's shape only (any Bot's own id is accepted).
        for agent_id in ("", "has space", "semi;colon", "x" * 65):
            with self.subTest(agent_id=agent_id):
                response = self.client.post(
                    "/memories",
                    json=memory_payload(user_id="goku", agent_id=agent_id),
                )

                self.assertEqual(response.status_code, 422)
                self.assertEqual(self.memory_stub.calls, [])

    def test_goku_accepts_poke_agent_id(self):
        response = self.client.post(
            "/memories",
            json=memory_payload(user_id="goku", agent_id="poke"),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.memory_stub.calls), 1)
        self.assertEqual(self.memory_stub.calls[0][1]["agent_id"], "poke")

    def test_goku_accepts_any_well_formed_agent_id(self):
        for agent_id in ("hermesbot", "poke-mac", "app_dev2"):
            with self.subTest(agent_id=agent_id):
                self.memory_stub.calls.clear()
                response = self.client.post(
                    "/memories",
                    json=memory_payload(user_id="goku", agent_id=agent_id),
                )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(self.memory_stub.calls), 1)

    def test_goku_historical_agent_namespaces_remain_readable(self):
        for agent_id in ("clawd", "hermes", "skynet"):
            with self.subTest(agent_id=agent_id):
                self.memory_stub.read_calls.clear()
                response = self.client.get(
                    "/memories",
                    params={"user_id": "goku", "agent_id": agent_id},
                )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    self.memory_stub.read_calls,
                    [{"filters": {"user_id": "goku", "agent_id": agent_id}}],
                )

    def test_non_goku_agent_id_remains_unrestricted(self):
        for agent_id in (None, "vegeta"):
            with self.subTest(agent_id=agent_id):
                self.memory_stub.calls.clear()
                identifiers = {"user_id": "bulma"}
                if agent_id is not None:
                    identifiers["agent_id"] = agent_id

                response = self.client.post("/memories", json=memory_payload(**identifiers))

                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(self.memory_stub.calls), 1)
                self.assertEqual(self.memory_stub.calls[0][1].get("agent_id"), agent_id)


if __name__ == "__main__":
    unittest.main()
