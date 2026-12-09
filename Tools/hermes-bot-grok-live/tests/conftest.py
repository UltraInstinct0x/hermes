"""Stand-ins installed before the tests import the plugin.

CI installs only pytest, so a small `fastapi` stand-in (the four names the plugin imports) goes in when the real
one is missing; a real install (the Hermes venv on the box) is left alone. Hermes' own modules are always faked per
test (see `hermes` in test_grok_live.py): the tests never read a real ~/.hermes.
"""
from __future__ import annotations

import sys
import types

try:
    import fastapi  # noqa: F401  (the Hermes venv)
except ImportError:
    fake = types.ModuleType("fastapi")

    class HTTPException(Exception):
        def __init__(self, status_code: int, detail: str = "", headers=None) -> None:
            super().__init__(detail)
            self.status_code = status_code
            self.detail = detail
            self.headers = headers

    class APIRouter:
        def __init__(self) -> None:
            self.routes = {}

        def _register(self, kind: str, path: str):
            def decorator(fn):
                self.routes[(kind, path)] = fn
                return fn
            return decorator

        def get(self, path: str):
            return self._register("GET", path)

        def websocket(self, path: str):
            return self._register("WS", path)

    class Response:
        def __init__(self) -> None:
            self.headers = {}

    fake.APIRouter = APIRouter
    fake.HTTPException = HTTPException
    fake.Response = Response
    fake.WebSocket = object
    sys.modules["fastapi"] = fake
