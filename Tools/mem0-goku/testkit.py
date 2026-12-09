"""Test helpers for mem0-goku: load the plugin as Hermes does, and a fake mem0 server on
httpx.MockTransport. conftest.py sets up the throwaway HERMES_HOME before this is imported."""

import importlib.util
import json
import os
import sys
import tempfile
import threading
import uuid
from pathlib import Path

import httpx

PLUGIN_DIR = Path(__file__).resolve().parent
HOST = "https://mem0.example.invalid"


def load_plugin():
    """The plugin as Hermes loads it: a package (so its relative import works)."""
    name = f"mem0_goku_under_test_{uuid.uuid4().hex[:8]}"
    spec = importlib.util.spec_from_file_location(name, PLUGIN_DIR / "__init__.py",
                                                  submodule_search_locations=[str(PLUGIN_DIR)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class FakeMem0:
    """Just enough of Box/mem0-server's HTTP API. ``fail_next`` scripts failures for POST /memories."""

    def __init__(self, rows=None):
        self.rows = {r["id"]: dict(r) for r in rows or []}
        self.requests = []
        self.fail_next: list = []  # each: an int status, or an httpx exception class
        self.lock = threading.Lock()

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        with self.lock:
            self.requests.append({"method": request.method, "path": request.url.path, "json": body,
                                  "params": dict(request.url.params), "headers": dict(request.headers)})
            failure = self.fail_next.pop(0) if (request.method, request.url.path) == ("POST", "/memories") and self.fail_next else None
        if isinstance(failure, int):
            return httpx.Response(failure, json={"detail": "scripted"})
        if failure is not None:
            raise failure("scripted", request=request)
        path, method = request.url.path, request.method
        if path == "/search":
            include = body.get("include_superseded")
            agent = (body.get("filters") or {}).get("agent_id")
            hits = [dict(r) for r in self.rows.values()
                    if (include or not (r.get("metadata") or {}).get("superseded_by"))
                    and (not agent or r.get("agent_id") == agent)]
            for hit in hits:
                hit["superseded"] = bool((hit.get("metadata") or {}).get("superseded_by"))
            return httpx.Response(200, json={"results": hits[: body.get("top_k") or 20]})
        if path == "/memories" and method == "POST":
            text = body["messages"][0]["content"]
            new_id = str(uuid.uuid4())
            self.rows[new_id] = {"id": new_id, "memory": text, "user_id": body["user_id"],
                                 "agent_id": body["agent_id"], "created_at": "2026-12-10T08:00:00+00:00",
                                 "metadata": body.get("metadata") or {}}
            return httpx.Response(200, json={"results": [{"id": new_id, "memory": text, "event": "ADD"}]})
        if path == "/memories" and method == "GET":
            return httpx.Response(200, json={"results": list(self.rows.values())})
        if path.startswith("/memories/"):
            memory_id = path.split("/")[2]
            row = self.rows.get(memory_id)
            if method == "GET":
                return httpx.Response(200, json=row)
            if row is None:
                return httpx.Response(404, json={"detail": "Memory not found"})
            if method == "PUT":
                row["memory"] = body["text"]
                return httpx.Response(200, json={"message": "ok"})
            if method == "DELETE":
                del self.rows[memory_id]
                return httpx.Response(200, json={"message": "ok"})
        return httpx.Response(404, json={"detail": "no route"})

    def calls(self, method, path_prefix):
        return [r for r in self.requests if r["method"] == method and r["path"].startswith(path_prefix)]


def make_provider(module, server: FakeMem0, *, agent_context="primary", agent_id="hermesbot", **cfg):
    provider = module.Mem0GokuMemoryProvider()
    config = {"api_key": "test-key", "host": HOST, "user_id": "goku", "agent_id": agent_id, **cfg}
    home = Path(tempfile.mkdtemp(dir=os.environ["HERMES_HOME"]))
    original = module._load_config
    module._load_config = lambda: dict(config)
    try:
        provider.initialize(session_id="s1", platform="cli", agent_context=agent_context, hermes_home=str(home))
    finally:
        module._load_config = original
    provider._transport = httpx.MockTransport(server.handler)
    return provider


def settle(provider, timeout=5.0):
    """Wait for the provider's background threads."""
    for thread, _ in list(provider._side_threads):
        thread.join(timeout)
    if provider._prefetch_thread is not None:
        provider._prefetch_thread.join(timeout)
