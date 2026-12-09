"""GET /api/plugins/box-voice/aliases: the server-owned transcript alias table, for clients whose speech
engine does not go through the box (the Mac's local Nemotron) and for clients that want to show it.

Mounted by the Hermes web server under ``/api/plugins/box-voice/`` behind its normal auth (session token or
cookie); nothing here is public. The table file is the same one the STT provider applies, so a client that
fetches it applies exactly what the box applies.

  200  the table document (``schema``, ``version``, ``etag``, ``rules``), ``ETag`` header set
  304  when ``If-None-Match`` carries the current etag
  404  no valid table on this box (clients fall back to their built-in table)
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

_spec = importlib.util.spec_from_file_location("box_voice_aliases_api", Path(__file__).resolve().parent.parent / "aliases.py")
_aliases = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _aliases  # dataclasses resolve their module through sys.modules
_spec.loader.exec_module(_aliases)

_source = _aliases.TableSource()
router = APIRouter()


@router.get("/aliases")
def get_aliases(request: Request):
    table = _source.current()
    if table is None:
        return JSONResponse({"detail": "no alias table on this box"}, status_code=404)
    etag = f'"{table.etag}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return JSONResponse(table.public(), headers={"ETag": etag, "Cache-Control": "private, max-age=0, must-revalidate"})
