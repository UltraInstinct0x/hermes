"""Neo's side of hermes-bot-phone, mounted by ``hermes serve`` under ``/api/plugins/hermes-bot-phone/``
behind its normal auth (session token or cookie; the box BFF adds it for ``/gw/<id>/api/*``).

  POST /sync      the device, what it shares and a snapshot of each shared dataset; answers the changes
                  waiting for it. 200 {ok, changes}; 400 {ok:false, error, message}; 409 too many devices
  GET  /changes   ?device=<id>: the changes waiting for it (a wake's quick fetch). 200 {ok, changes}
  POST /outcome   {device_id, change_id, outcome: applied|dismissed|failed, note?, result?, item_id?}
                  200 {ok, state}; 404 an unknown change. A second answer for the same change is a no-op
  POST /forget    {device_id}: sharing turned off; everything about the device goes. 200 {ok, forgotten}
  GET  /info      {ok, version, wake: ready|no_push_plugin|no_secret}: Neo's setup row

Loaded by file path (no package), so ``store.py`` and ``wake.py`` are loaded the same way; this
process shares nothing with the tools but the SQLite file in the Hermes root.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

VERSION = "0.3.0"
_HERE = Path(__file__).resolve().parent.parent


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, _HERE / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_store = _load("hermes_bot_phone_api_store", "store.py")
_wake = _load("hermes_bot_phone_api_wake", "wake.py")
router = APIRouter()


def _phone_store():
    return _store.PhoneStore(_store.hermes_root())


def _refusal(error) -> JSONResponse:
    return JSONResponse({"ok": False, "error": error.code, "message": str(error)}, status_code=error.status)


async def _body(request: Request):
    raw = await request.body()
    if len(raw) > _store.MAX_BODY_BYTES:
        raise _store.PhoneError("too_large", "The upload is too large", 413)
    try:
        return json.loads(raw or b"{}")
    except ValueError as error:
        raise _store.PhoneError("invalid", "The body is not JSON") from error


@router.post("/sync")
async def sync(request: Request):
    try:
        store = _phone_store()
        device = store.ingest(await _body(request))
        return {"ok": True, "changes": store.pending_for(device["id"])}
    except _store.PhoneError as error:
        return _refusal(error)


@router.get("/changes")
def changes(device: str = ""):
    try:
        return {"ok": True, "changes": _phone_store().pending_for(device)}
    except _store.PhoneError as error:
        return _refusal(error)


@router.post("/outcome")
async def outcome(request: Request):
    try:
        return _phone_store().record_outcome(await _body(request))
    except _store.PhoneError as error:
        return _refusal(error)


@router.post("/forget")
async def forget(request: Request):
    try:
        body = await _body(request)
        return {"ok": True, "forgotten": _phone_store().forget(body.get("device_id") if isinstance(body, dict) else None)}
    except _store.PhoneError as error:
        return _refusal(error)


@router.get("/info")
def info():
    root = _store.hermes_root()
    home = Path(os.environ.get("HERMES_HOME") or root)
    return {"ok": True, "version": VERSION, "wake": _wake.wake_state(root, home)}
