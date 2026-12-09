"""A `fastapi` stand-in for the dashboard route's tests, installed only when FastAPI is missing.

CI installs only pytest; a Hermes venv has the real FastAPI and is left alone. The route never reads a real
~/.hermes: every test points it at a temporary root (`test_runs_route.py`).
"""
from __future__ import annotations

import sys
import types

try:
    import fastapi  # noqa: F401  (a Hermes venv)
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

        def get(self, path: str):
            def decorator(fn):
                self.routes[("GET", path)] = fn
                return fn
            return decorator

    class Response:
        def __init__(self) -> None:
            self.headers = {}

    fake.APIRouter = APIRouter
    fake.HTTPException = HTTPException
    fake.Response = Response
    sys.modules["fastapi"] = fake
