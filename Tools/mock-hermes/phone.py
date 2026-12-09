"""Phone for your Bots (docs/neo-phone.md): the box plugin `hermes-bot-phone`'s routes on Bot Mode.

Shaped like the plugin's `dashboard/plugin_api.py` and `store.py` (hermes-bot-app `box/hermes-bot-phone/`), mounted by
`hermes serve` under `/api/plugins/hermes-bot-phone/` behind its normal sign-in:

  POST /sync      {device, sharing, datasets}: 200 {ok, changes}; 400/409/413 {ok:false, error, message}
  GET  /changes   ?device=<id>: 200 {ok, changes}
  POST /outcome   {device_id, change_id, outcome, note?, result?, item_id?}: 200 {ok, state}; 404 not_found
  POST /forget    {device_id}: 200 {ok, forgotten}
  GET  /info      200 {ok, version, wake}

Mock-only, to play a Bot and check what the phone did:

  POST /api/mock/phone/change  {kind, fields, target?, summary, reason?, auto?, expires_in?}: queue a change as a Bot's tool would
  GET  /api/mock/phone/state   devices, the datasets they sent, every change with its state and outcome
  POST /api/mock/phone/plugin  {installed?: bool, wake?: "ready"|"no_push_plugin"|"no_secret"}

Without the plugin (`installed: false`) every route answers Hermes's own 404 for a route nobody mounted.
"""

import re
import threading
import time
import uuid

BASE = "/api/plugins/hermes-bot-phone"
VERSION = "0.1.0"
DATASETS = ("calendars", "events", "reminders", "alarms", "shortcuts")
KINDS = ("add_event", "update_event", "delete_event", "add_reminder", "update_reminder", "complete_reminder",
         "delete_reminder", "set_alarm", "set_timer", "cancel_alarm", "run_shortcut")
AUTO_KINDS = ("add_event", "add_reminder", "set_alarm", "set_timer")
OUTCOMES = ("applied", "dismissed", "failed")
MAX_DEVICES = 4
CHANGE_TTL = 7 * 86400
DEVICE_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
CHANGE_ID = re.compile(r"^ch_[A-Za-z0-9_-]{8,64}$")

LOCK = threading.Lock()
STATE = {"installed": True, "wake": "ready", "devices": {}, "datasets": {}, "changes": []}


def refusal(code, message, status=400):
    return status, {"ok": False, "error": code, "message": message}


def missing():
    return 404, {"detail": "Not Found"}


def shared(sharing):
    kept = set()
    if sharing.get("calendar") or sharing.get("reminders"):
        kept.add("calendars")
    for key, dataset in (("calendar", "events"), ("reminders", "reminders"), ("alarms", "alarms"), ("shortcuts", "shortcuts")):
        if sharing.get(key):
            kept.add(dataset)
    return kept


def wire(change):
    out = {key: change[key] for key in ("id", "kind", "fields", "summary", "auto", "created_at", "expires_at")}
    for key in ("target", "reason"):
        if change.get(key):
            out[key] = change[key]
    return out


def pending_for(device_id):
    now = time.time()
    for change in STATE["changes"]:
        if change["state"] == "waiting" and change["expires_at"] <= now:
            change["state"] = "expired"
    waiting = [c for c in STATE["changes"] if c["device_id"] == device_id and c["state"] == "waiting"]
    for change in waiting:
        change.setdefault("offered_at", now)
    return [wire(c) for c in waiting]


def sync(query, body):
    if not STATE["installed"]:
        return missing()
    device = body.get("device") if isinstance(body, dict) else None
    if not isinstance(device, dict) or not DEVICE_ID.match(str(device.get("id") or "")):
        return refusal("invalid", "device.id is missing or malformed")
    sharing = body.get("sharing")
    if not isinstance(sharing, dict):
        return refusal("invalid", "sharing must be an object")
    sharing = {key: sharing.get(key) is True for key in ("calendar", "reminders", "alarms", "shortcuts", "auto_add")}
    datasets = body.get("datasets") or {}
    if not isinstance(datasets, dict):
        return refusal("invalid", "datasets must be an object")
    with LOCK:
        devices = STATE["devices"]
        if device["id"] not in devices and len(devices) >= MAX_DEVICES:
            return refusal("too_many_devices", f"At most {MAX_DEVICES} devices share with this Hermes", 409)
        devices[device["id"]] = {"id": device["id"], "name": str(device.get("name") or "iPhone")[:60],
                                 "time_zone": device.get("time_zone") or "UTC", "sharing": sharing,
                                 "app_version": device.get("app_version"), "last_seen": time.time()}
        kept = STATE["datasets"].setdefault(device["id"], {})
        allowed = shared(sharing)
        for kind in list(kept):
            if kind not in allowed:
                del kept[kind]
        for kind in DATASETS:
            if kind in allowed and datasets.get(kind) is not None:
                kept[kind] = {"synced_at": time.time(), "body": datasets[kind]}
        return 200, {"ok": True, "changes": pending_for(device["id"])}


def changes(query, body):
    if not STATE["installed"]:
        return missing()
    device = (query.get("device") or [""])[0]
    with LOCK:
        return 200, {"ok": True, "changes": pending_for(device)}


def outcome(query, body):
    if not STATE["installed"]:
        return missing()
    body = body if isinstance(body, dict) else {}
    if not DEVICE_ID.match(str(body.get("device_id") or "")):
        return refusal("invalid", "device_id is missing or malformed")
    if not CHANGE_ID.match(str(body.get("change_id") or "")):
        return refusal("invalid", "change_id is missing or malformed")
    if body.get("outcome") not in OUTCOMES:
        return refusal("invalid", f"outcome is one of {', '.join(OUTCOMES)}")
    with LOCK:
        change = next((c for c in STATE["changes"] if c["id"] == body["change_id"] and c["device_id"] == body["device_id"]), None)
        if change is None:
            return refusal("not_found", "No such change for this device", 404)
        # Like the plugin: expiry stops the phone starting a change, not reporting one it had already fetched.
        fetched, now = change.get("offered_at") is not None, time.time()
        if not ((change["state"] == "waiting" and (change["expires_at"] > now or fetched))
                or (change["state"] == "expired" and fetched)):
            if change["state"] == "waiting":
                change["state"] = "expired"
            return 200, {"ok": True, "state": change["state"], "duplicate": True}
        change.update(state=body["outcome"], note=body.get("note"), result=body.get("result"), item_id=body.get("item_id"),
                      finished_at=time.time())
        return 200, {"ok": True, "state": change["state"]}


def forget(query, body):
    if not STATE["installed"]:
        return missing()
    device = (body or {}).get("device_id") if isinstance(body, dict) else None
    if not DEVICE_ID.match(str(device or "")):
        return refusal("invalid", "device_id is missing or malformed")
    with LOCK:
        forgotten = STATE["devices"].pop(device, None) is not None
        STATE["datasets"].pop(device, None)
        # Like the plugin: the phone's finished changes go; one still waiting stays as a bare lost entry.
        STATE["changes"] = [c for c in STATE["changes"] if c["device_id"] != device or c["state"] == "waiting"]
        for change in STATE["changes"]:
            if change["device_id"] == device:
                change.update(state="lost", summary="A change for a phone that stopped sharing", fields={}, target=None,
                              reason=None, result=None, item_id=None)
        return 200, {"ok": True, "forgotten": forgotten}


def info(query, body):
    if not STATE["installed"]:
        return missing()
    return 200, {"ok": True, "version": VERSION, "wake": STATE["wake"]}


def mock_change(query, body):
    """A Bot's tool queueing a change for the most recently seen device that shares."""
    body = body if isinstance(body, dict) else {}
    if body.get("kind") not in KINDS:
        return refusal("invalid", "Unknown change")
    with LOCK:
        devices = sorted(STATE["devices"].values(), key=lambda d: -d["last_seen"])
        device = next((d for d in devices if any(d["sharing"][k] for k in ("calendar", "reminders", "alarms", "shortcuts"))), None)
        if device is None:
            return refusal("no_device", "No phone shares with this Hermes yet")
        now = time.time()
        change = {"id": f"ch_{uuid.uuid4().hex[:16]}", "device_id": device["id"], "kind": body["kind"],
                  "fields": body.get("fields") or {}, "target": body.get("target"), "reason": body.get("reason"),
                  "summary": body.get("summary") or body["kind"],
                  "auto": bool(body.get("auto", True)) and device["sharing"]["auto_add"] and body["kind"] in AUTO_KINDS,
                  "created_at": now, "expires_at": now + (body["expires_in"] if isinstance(body.get("expires_in"), (int, float))
                                       else 3600 if body["kind"] == "run_shortcut" else CHANGE_TTL),
                  "state": "waiting"}
        STATE["changes"].append(change)
        return 200, {"ok": True, "change_id": change["id"], "status": "queued" if change["auto"] else "waiting_for_approval"}


def mock_state(query, body):
    with LOCK:
        return 200, {"devices": list(STATE["devices"].values()), "datasets": STATE["datasets"],
                     "changes": [dict(c) for c in STATE["changes"]]}


def mock_plugin(query, body):
    body = body if isinstance(body, dict) else {}
    with LOCK:
        if "installed" in body:
            STATE["installed"] = body["installed"] is True
        if body.get("wake") in ("ready", "no_push_plugin", "no_secret"):
            STATE["wake"] = body["wake"]
        return 200, {"ok": True, "installed": STATE["installed"], "wake": STATE["wake"]}


def install(backend_globals):
    routes = backend_globals["HTTP_ROUTES"]
    routes[("POST", f"{BASE}/sync")] = sync
    routes[("GET", f"{BASE}/changes")] = changes
    routes[("POST", f"{BASE}/outcome")] = outcome
    routes[("POST", f"{BASE}/forget")] = forget
    routes[("GET", f"{BASE}/info")] = info
    routes[("POST", "/api/mock/phone/change")] = mock_change
    routes[("GET", "/api/mock/phone/state")] = mock_state
    routes[("POST", "/api/mock/phone/plugin")] = mock_plugin
