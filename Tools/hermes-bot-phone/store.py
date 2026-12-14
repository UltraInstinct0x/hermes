"""The host's copy of what Neo shares from the iPhone, and the changes Bots ask the phone to make.

Stdlib only: the tools (``tools.py``, in each Bot's gateway process) and the routes
(``dashboard/plugin_api.py``, in ``hermes serve``) load this same file and share nothing but the
SQLite file in the Hermes root.

- The phone shares only what the person turned on in Neo (``sharing``). Each sync replaces a shared
  dataset whole; a dataset the phone stops sharing is wiped here at once.
- Datasets are JSON snapshots keyed by kind (``calendars``, ``events``, ``reminders``, ``alarms``,
  ``shortcuts``), so a later kind (health, location, contacts, photos) adds a name, not a table.
- A Bot never changes the phone itself: a write is a pending change the phone fetches, shows the
  person (or applies, for an add they let Bots make without asking) and reports back on.

The change queue, its kinds and its limits follow Hermes Conduit's phone store
(``notifier/phone_store.py``), adapted. Portions Copyright (c) 2026 Hermes Conduit contributors,
MIT License (see LICENSE-conduit beside this file).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DIR_NAME = "hermes-bot-phone"
FILE_NAME = "phone.sqlite3"
SCHEMA_VERSION = 2

DATASETS = ("calendars", "events", "reminders", "alarms", "shortcuts")
CALENDAR_CHANGE_KINDS = ("add_event", "update_event", "delete_event", "add_reminder", "update_reminder",
                         "complete_reminder", "delete_reminder")
ALARM_CHANGE_KINDS = ("set_alarm", "set_timer", "cancel_alarm")
SHORTCUT_CHANGE_KINDS = ("run_shortcut",)
CHANGE_KINDS = CALENDAR_CHANGE_KINDS + ALARM_CHANGE_KINDS + SHORTCUT_CHANGE_KINDS
# Adds the person may let Bots make without asking. Updates, deletes, completions, cancels and
# Shortcut runs always ask.
AUTO_KINDS = ("add_event", "add_reminder", "set_alarm", "set_timer")
OUTCOMES = ("applied", "dismissed", "failed")
STATES = ("waiting",) + OUTCOMES + ("expired", "lost", "withdrawn")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

MAX_DEVICES = 4
MAX_CALENDARS = 100
MAX_EVENTS = 3000
MAX_REMINDERS = 2000
MAX_ALARMS = 50
MAX_SHORTCUTS = 50
MAX_TITLE_CHARS = 200
MAX_LOCATION_CHARS = 300
MAX_NOTES_CHARS = 2000
MAX_URL_CHARS = 1000
MAX_LABEL_CHARS = 80
MAX_REASON_CHARS = 200
MAX_NOTE_CHARS = 300
MAX_RESULT_CHARS = 4000
MAX_SHORTCUT_NAME_CHARS = 100
MAX_SHORTCUT_NOTE_CHARS = 200
MAX_SHORTCUT_INPUT_CHARS = 4000
MAX_DEVICE_NAME_CHARS = 60
MAX_PENDING = 50
MAX_ALARM_MINUTES = 10080
MIN_TIMER_S = 5
MAX_TIMER_S = 24 * 3600
CHANGE_TTL_S = 7 * 24 * 3600
SHORTCUT_TTL_S = 3600
FINISHED_KEPT_S = 30 * 24 * 3600
MAX_CLOCK_SKEW_S = 5 * 60
MAX_BODY_BYTES = 4 * 1024 * 1024
# Telling the asking Bot about an outcome (``tell.py``): a try that no host accepted is tried again after these
# waits (the chat may not be open in any client yet), then left to ``pending`` and ``earlier_changes``.
TELL_RETRY_S = (30, 120, 600, 1800)
# What a change still waiting when its phone stopped sharing says afterwards: its details went with the phone.
LOST_SUMMARY = "A change for a phone that stopped sharing"

_DEVICE_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}\Z")
_ITEM_ID = re.compile(r"^[A-Za-z0-9:_@.-]{1,100}\Z")
_CHANGE_ID = re.compile(r"^ch_[A-Za-z0-9_-]{8,64}\Z")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
_CLOCK = re.compile(r"^([01]\d|2[0-3]):[0-5]\d\Z")
_TZ = re.compile(r"^[A-Za-z0-9_+\-/]{1,64}\Z")
# Control, zero-width and bidi characters never reach a Bot or the phone's approval card.
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏ -‮⁠-⁯﻿]+")


class PhoneError(ValueError):
    """A refusal with a short code (the tools' ``error``, the routes' status)."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def hermes_root() -> Path:
    """The shared Hermes root: a Bot's process runs with ``HERMES_HOME`` set to its profile, and every
    profile and ``hermes serve`` must find the same file."""
    try:
        from hermes_constants import get_default_hermes_root

        return Path(get_default_hermes_root())
    except Exception:  # noqa: BLE001 — outside Hermes (the tests' plain loader)
        home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
        return home.parent.parent if home.parent.name == "profiles" else home


def _asker_text(value: Any) -> str | None:
    return value.strip()[:300] if isinstance(value, str) and value.strip() else None


def store_path(root: Path | None = None) -> Path:
    return (root or hermes_root()) / DIR_NAME / FILE_NAME


# --- cleaning --------------------------------------------------------------------------------------


def clean_text(value: Any, field: str, limit: int, *, required: bool = False, cap: bool = False) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise PhoneError("invalid", f"{field} is required")
        return None
    if not isinstance(value, str):
        raise PhoneError("invalid", f"{field} must be text")
    text = _CONTROL.sub(" ", value).strip()
    if len(text) > limit:
        if not cap:
            raise PhoneError("invalid", f"{field} is at most {limit} characters")
        text = text[:limit].rstrip()
    return text or None


def _notes(value: Any, field: str = "notes", limit: int = MAX_NOTES_CHARS) -> str | None:
    """Notes (and a Shortcut's input) keep their line breaks; everything else is cleaned like text."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise PhoneError("invalid", f"{field} must be text")
    text = "\n".join(_CONTROL.sub(" ", line).rstrip() for line in value.replace("\r\n", "\n").split("\n")).strip()
    if len(text) > limit:
        raise PhoneError("invalid", f"{field} is at most {limit} characters")
    return text or None


def _url(value: Any, field: str = "url") -> str | None:
    text = clean_text(value, field, MAX_URL_CHARS)
    if text is None:
        return None
    if not re.match(r"^https?://[^\s]+\Z", text, re.IGNORECASE):
        raise PhoneError("invalid", f"{field} must be an http or https link")
    return text


def _bool(value: Any, field: str) -> bool | None:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise PhoneError("invalid", f"{field} must be true or false")
    return value


def _whole(value: Any, field: str, low: int, high: int) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise PhoneError("invalid", f"{field} must be a whole number from {low} to {high}")
    return value


def _item_id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _ITEM_ID.match(value):
        raise PhoneError("invalid", f"{field} is missing or malformed")
    return value


def zone(name: Any) -> ZoneInfo:
    try:
        return ZoneInfo(name) if isinstance(name, str) and _TZ.match(name) else ZoneInfo("UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def parse_moment(value: Any, field: str, tz: ZoneInfo) -> tuple[datetime, bool]:
    """(moment, is_date): an ISO time with an offset, or a ``YYYY-MM-DD`` date at the start of that
    day in the phone's time zone."""
    if not isinstance(value, str) or not value.strip():
        raise PhoneError("invalid", f"{field} is required")
    text = value.strip()
    if _DATE.match(text):
        try:
            day = date.fromisoformat(text)
        except ValueError as error:
            raise PhoneError("invalid", f"{field} is not a real date") from error
        return datetime(day.year, day.month, day.day, tzinfo=tz), True
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise PhoneError("invalid", f"{field} must be an ISO time with an offset, or a date") from error
    if moment.tzinfo is None:
        raise PhoneError("invalid", f"{field} needs a UTC offset (for example +03:00)")
    if not 2000 <= moment.year <= 2100:
        raise PhoneError("invalid", f"{field} is out of range")
    return moment, False


def iso_local(epoch: float, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(epoch, tz).isoformat(timespec="minutes")


def ago(epoch: float | None, now: float) -> str | None:
    if epoch is None:
        return None
    seconds = max(0, int(now - epoch))
    if seconds < 90:
        return "just now"
    if seconds < 90 * 60:
        return f"{round(seconds / 60)} min ago"
    if seconds < 36 * 3600:
        return f"{round(seconds / 3600)} h ago"
    return f"{round(seconds / 86400)} days ago"


def new_change_id() -> str:
    return "ch_" + secrets.token_urlsafe(12)


# --- the sync payload ----------------------------------------------------------------------------


def _list(value: Any, field: str, limit: int) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise PhoneError("invalid", f"{field} must be a list")
    if len(value) > limit:
        raise PhoneError("too_large", f"{field} has more than {limit} items")
    return value


def _object(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PhoneError("invalid", f"{field} must be an object")
    return value


def clean_sharing(raw: Any) -> dict[str, Any]:
    raw = _object(raw if raw is not None else {}, "sharing")
    return {
        "calendar": bool(raw.get("calendar") is True),
        "reminders": bool(raw.get("reminders") is True),
        "alarms": bool(raw.get("alarms") is True),
        "shortcuts": bool(raw.get("shortcuts") is True),
        "auto_add": bool(raw.get("auto_add") is True),
    }


def _timed(value: Any, field: str) -> float:
    if not isinstance(value, str):
        raise PhoneError("invalid", f"{field} must be an ISO time")
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise PhoneError("invalid", f"{field} must be an ISO time") from error
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def clean_calendars(items: Any, sharing: dict[str, Any]) -> list[dict[str, Any]]:
    found = []
    for raw in _list(items, "calendars", MAX_CALENDARS):
        raw = _object(raw, "calendar")
        kind = raw.get("kind")
        if kind not in ("event", "reminder"):
            raise PhoneError("invalid", "calendar kind is event or reminder")
        if (kind == "event" and not sharing["calendar"]) or (kind == "reminder" and not sharing["reminders"]):
            continue  # not shared: dropped here, never stored
        found.append({"id": _item_id(raw.get("id"), "calendar id"), "kind": kind,
                      "title": clean_text(raw.get("title"), "calendar title", 100, cap=True) or "Untitled",
                      "writable": raw.get("writable") is not False, "default": raw.get("default") is True})
    return found


def clean_events(raw: Any) -> dict[str, Any]:
    raw = _object(raw, "events")
    window_from, window_to = _timed(raw.get("from"), "events.from"), _timed(raw.get("to"), "events.to")
    if window_to <= window_from:
        raise PhoneError("invalid", "events.to must be after events.from")
    items = []
    for item in _list(raw.get("items"), "events.items", MAX_EVENTS):
        item = _object(item, "event")
        start, end = _timed(item.get("start"), "event start"), _timed(item.get("end"), "event end")
        entry = {"id": _item_id(item.get("id"), "event id"),
                 "calendar_id": _item_id(item.get("calendar_id"), "event calendar_id"),
                 "title": clean_text(item.get("title"), "event title", MAX_TITLE_CHARS, cap=True) or "",
                 "start_ts": start, "end_ts": max(end, start), "all_day": item.get("all_day") is True,
                 "recurring": item.get("recurring") is True,
                 "busy": item.get("availability") not in ("free",)}
        location = clean_text(item.get("location"), "event location", MAX_LOCATION_CHARS, cap=True)
        if location:
            entry["location"] = location
        items.append(entry)
    return {"from": window_from, "to": window_to, "items": items}


def clean_reminders(items: Any) -> list[dict[str, Any]]:
    found = []
    for item in _list(items, "reminders", MAX_REMINDERS):
        item = _object(item, "reminder")
        entry: dict[str, Any] = {"id": _item_id(item.get("id"), "reminder id"),
                                 "list_id": _item_id(item.get("list_id"), "reminder list_id"),
                                 "title": clean_text(item.get("title"), "reminder title", MAX_TITLE_CHARS, cap=True) or "",
                                 "completed": item.get("completed") is True,
                                 "priority": _whole(item.get("priority"), "reminder priority", 0, 9) or 0}
        due = item.get("due")
        if isinstance(due, str) and due:
            if _DATE.match(due):
                entry["due"] = due
                entry["due_all_day"] = True
            else:
                entry["due_ts"] = _timed(due, "reminder due")
                entry["due_all_day"] = False
        found.append(entry)
    return found


def clean_alarms(items: Any) -> list[dict[str, Any]]:
    found = []
    for item in _list(items, "alarms", MAX_ALARMS):
        item = _object(item, "alarm")
        kind = item.get("kind") if item.get("kind") in ("alarm", "timer") else "alarm"
        entry: dict[str, Any] = {"id": _item_id(item.get("id"), "alarm id"), "kind": kind}
        label = clean_text(item.get("label"), "alarm label", MAX_LABEL_CHARS, cap=True)
        if label:
            entry["label"] = label
        if item.get("fires_at"):
            entry["fires_ts"] = _timed(item.get("fires_at"), "alarm fires_at")
        repeats = item.get("repeats")
        if isinstance(repeats, list) and all(day in WEEKDAYS for day in repeats):
            entry["repeats"] = list(repeats)
        if item.get("state") in ("scheduled", "countdown", "paused", "alerting"):
            entry["state"] = item["state"]
        found.append(entry)
    return found


def clean_shortcuts(items: Any) -> list[dict[str, Any]]:
    found, seen = [], set()
    for item in _list(items, "shortcuts", MAX_SHORTCUTS):
        item = _object(item, "shortcut")
        name = clean_text(item.get("name"), "shortcut name", MAX_SHORTCUT_NAME_CHARS, required=True)
        if name.casefold() in seen:
            continue
        seen.add(name.casefold())
        entry = {"name": name}
        note = clean_text(item.get("note"), "shortcut note", MAX_SHORTCUT_NOTE_CHARS, cap=True)
        if note:
            entry["note"] = note
        found.append(entry)
    return found


def shared_datasets(sharing: dict[str, Any]) -> set[str]:
    """The datasets a device may keep here with this sharing."""
    kept = set()
    if sharing["calendar"] or sharing["reminders"]:
        kept.add("calendars")
    if sharing["calendar"]:
        kept.add("events")
    if sharing["reminders"]:
        kept.add("reminders")
    if sharing["alarms"]:
        kept.add("alarms")
    if sharing["shortcuts"]:
        kept.add("shortcuts")
    return kept


# --- the store -----------------------------------------------------------------------------------

_SCHEMA_V1 = (
    """CREATE TABLE IF NOT EXISTS devices (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, time_zone TEXT NOT NULL, sharing TEXT NOT NULL,
        last_seen REAL NOT NULL, app_version TEXT)""",
    """CREATE TABLE IF NOT EXISTS datasets (
        device_id TEXT NOT NULL, kind TEXT NOT NULL, synced_at REAL NOT NULL, body TEXT NOT NULL,
        PRIMARY KEY (device_id, kind))""",
    """CREATE TABLE IF NOT EXISTS changes (
        id TEXT PRIMARY KEY, device_id TEXT NOT NULL, kind TEXT NOT NULL, fields TEXT NOT NULL,
        target TEXT, reason TEXT, summary TEXT NOT NULL, auto INTEGER NOT NULL, state TEXT NOT NULL,
        note TEXT, result TEXT, item_id TEXT, created_at REAL NOT NULL, expires_at REAL NOT NULL,
        offered_at REAL, finished_at REAL, reported INTEGER NOT NULL DEFAULT 0)""",
    "CREATE INDEX IF NOT EXISTS changes_by_device ON changes (device_id, state)",
)
# Version 2: the asking chat (its gateway route key, session id and profile) and the tell: NULL (nobody to tell),
# due, told, skipped (a Bot already read the outcome) or gave_up (no host took it; pending still reports it).
_ASKER_COLUMNS = (("asker_key", "TEXT"), ("asker_session", "TEXT"), ("asker_profile", "TEXT"), ("tell", "TEXT"),
                  ("tell_tries", "INTEGER NOT NULL DEFAULT 0"), ("tell_after", "REAL"))



class PhoneStore:
    def __init__(self, root: Path | None = None, clock: Callable[[], float] = time.time) -> None:
        self.path = store_path(root)
        self.clock = clock

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        db = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout = 5000")
            db.execute("PRAGMA journal_mode = WAL")
            self._migrate(db)
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        finally:
            db.close()
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @staticmethod
    def _migrate(db: sqlite3.Connection) -> None:
        """Version 1 is the first slice; version 2 adds who asked for a change (the chat to tell) and where
        telling it stands. The routes and every Bot's process migrate the same file, so it happens in one write
        transaction that reads the version again."""
        if db.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
            return
        db.execute("BEGIN IMMEDIATE")
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version < 1:
                for statement in _SCHEMA_V1:
                    db.execute(statement)
            if version < 2:
                have = {row[1] for row in db.execute("PRAGMA table_info(changes)")}
                for column, kind in _ASKER_COLUMNS:
                    if column not in have:
                        db.execute(f"ALTER TABLE changes ADD COLUMN {column} {kind}")
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise

    def exists(self) -> bool:
        return self.path.exists()

    # --- the phone's side (routes) ----------------------------------------------------------

    def ingest(self, payload: Any) -> dict[str, Any]:
        """One sync: the device, what it shares and a snapshot of each shared dataset it sent. A
        dataset it no longer shares is wiped. Returns the device row."""
        payload = _object(payload, "body")
        device = _object(payload.get("device"), "device")
        device_id = device.get("id")
        if not isinstance(device_id, str) or not _DEVICE_ID.match(device_id):
            raise PhoneError("invalid", "device.id is missing or malformed")
        name = clean_text(device.get("name"), "device.name", MAX_DEVICE_NAME_CHARS, cap=True) or "iPhone"
        tz = device.get("time_zone") if isinstance(device.get("time_zone"), str) and _TZ.match(device["time_zone"]) else "UTC"
        sharing = clean_sharing(payload.get("sharing"))
        sent = _object(payload.get("datasets") if payload.get("datasets") is not None else {}, "datasets")
        kept = shared_datasets(sharing)
        cleaned: dict[str, Any] = {}
        for kind, cleaner in (("calendars", lambda v: clean_calendars(v, sharing)), ("events", clean_events),
                              ("reminders", clean_reminders), ("alarms", clean_alarms), ("shortcuts", clean_shortcuts)):
            if kind in sent and kind in kept:
                cleaned[kind] = cleaner(sent[kind])
        now = self.clock()
        with self._db() as db:
            known = db.execute("SELECT id FROM devices WHERE id = ?", (device_id,)).fetchone()
            if known is None and db.execute("SELECT COUNT(*) FROM devices").fetchone()[0] >= MAX_DEVICES:
                raise PhoneError("too_many_devices", f"At most {MAX_DEVICES} devices share with this Hermes", 409)
            db.execute("INSERT INTO devices (id, name, time_zone, sharing, last_seen, app_version) VALUES (?, ?, ?, ?, ?, ?) "
                       "ON CONFLICT(id) DO UPDATE SET name = excluded.name, time_zone = excluded.time_zone, "
                       "sharing = excluded.sharing, last_seen = excluded.last_seen, app_version = excluded.app_version",
                       (device_id, name, tz, json.dumps(sharing), now,
                        clean_text(device.get("app_version"), "device.app_version", 40, cap=True)))
            for kind in DATASETS:
                if kind not in kept:
                    db.execute("DELETE FROM datasets WHERE device_id = ? AND kind = ?", (device_id, kind))
            for kind, body in cleaned.items():
                db.execute("INSERT OR REPLACE INTO datasets (device_id, kind, synced_at, body) VALUES (?, ?, ?, ?)",
                           (device_id, kind, now, json.dumps(body)))
            self._expire(db, now)
        return {"id": device_id, "name": name, "time_zone": tz, "sharing": sharing, "last_seen": now}

    def forget(self, device_id: Any) -> bool:
        """Everything about a device goes: the person turned sharing off in Neo. Its finished changes are
        deleted (their summaries and Shortcut results came from the phone); one it never answered stays as a
        bare ``lost`` stub (its kind only, no summary, fields, reason or result), so a Bot asking about it is told."""
        if not isinstance(device_id, str) or not _DEVICE_ID.match(device_id):
            raise PhoneError("invalid", "device_id is missing or malformed")
        now = self.clock()
        with self._db() as db:
            found = db.execute("DELETE FROM devices WHERE id = ?", (device_id,)).rowcount > 0
            db.execute("DELETE FROM datasets WHERE device_id = ?", (device_id,))
            db.execute("DELETE FROM changes WHERE device_id = ? AND state != 'waiting'", (device_id,))
            db.execute("UPDATE changes SET state = 'lost', finished_at = ?, summary = ?, fields = '{}', target = NULL, "
                       "reason = NULL, result = NULL, item_id = NULL, reported = 0, "
                       "note = 'Sharing was turned off on the phone' WHERE device_id = ? AND state = 'waiting'",
                       (now, LOST_SUMMARY, device_id))
        return found

    def pending_for(self, device_id: Any) -> list[dict[str, Any]]:
        """The changes waiting for this device, oldest first; marks them offered."""
        if not isinstance(device_id, str) or not _DEVICE_ID.match(device_id):
            raise PhoneError("invalid", "device is missing or malformed")
        now = self.clock()
        with self._db() as db:
            self._expire(db, now)
            rows = db.execute("SELECT * FROM changes WHERE device_id = ? AND state = 'waiting' ORDER BY created_at, rowid",
                              (device_id,)).fetchall()
            db.execute("UPDATE changes SET offered_at = COALESCE(offered_at, ?) WHERE device_id = ? AND state = 'waiting'",
                       (now, device_id))
        return [self._wire(row) for row in rows]

    def record_outcome(self, payload: Any) -> dict[str, Any]:
        """How a change went, from the phone; the first answer stands.

        Expiry stops the phone starting a change (Neo skips one past ``expires_at``); it doesn't erase what the phone
        did with one it had already fetched. So the rule depends on the deadline and the fetch, never on whether an
        expiry sweep happened to run first: a change the phone fetched takes its outcome even after the deadline
        (and a Bot that was told "expired" hears the real outcome next); one it never fetched is expired. A change
        the Bot withdrew follows the same rule: Neo may already hold one it fetched and apply it from there.

        An outcome that is recorded makes the asking chat's tell due (``tell.py`` starts a turn there), in this same
        write, so a duplicate answer never tells twice."""
        payload = _object(payload, "body")
        device_id, change_id = payload.get("device_id"), payload.get("change_id")
        if not isinstance(device_id, str) or not _DEVICE_ID.match(device_id):
            raise PhoneError("invalid", "device_id is missing or malformed")
        if not isinstance(change_id, str) or not _CHANGE_ID.match(change_id):
            raise PhoneError("invalid", "change_id is missing or malformed")
        outcome = payload.get("outcome")
        if outcome not in OUTCOMES:
            raise PhoneError("invalid", f"outcome is one of {', '.join(OUTCOMES)}")
        note = clean_text(payload.get("note"), "note", MAX_NOTE_CHARS, cap=True)
        result = clean_text(payload.get("result"), "result", MAX_RESULT_CHARS, cap=True)
        item_id = payload.get("item_id") if isinstance(payload.get("item_id"), str) and _ITEM_ID.match(payload["item_id"]) else None
        now = self.clock()
        with self._db() as db:
            row = db.execute("SELECT state, expires_at, offered_at FROM changes WHERE id = ? AND device_id = ?",
                             (change_id, device_id)).fetchone()
            if row is None:
                raise PhoneError("not_found", "No such change for this device", 404)
            fetched = row["offered_at"] is not None
            open_now = row["state"] == "waiting" and (row["expires_at"] > now or fetched)
            late = row["state"] in ("expired", "withdrawn") and fetched
            if not (open_now or late):
                if row["state"] == "waiting":  # past its deadline and never fetched: expired, as a sweep would say
                    db.execute("UPDATE changes SET state = 'expired', finished_at = ? WHERE id = ?", (now, change_id))
                    return {"ok": True, "state": "expired", "duplicate": True}
                # Already answered (a push and a foreground check both delivered it), or lost: that stands.
                return {"ok": True, "state": row["state"], "duplicate": True}
            db.execute("UPDATE changes SET state = ?, note = ?, result = ?, item_id = ?, finished_at = ?, reported = 0, "
                       "tell = CASE WHEN asker_key IS NOT NULL THEN 'due' END, tell_tries = 0, tell_after = ? "
                       "WHERE id = ?", (outcome, note, result, item_id, now, now, change_id))
        return {"ok": True, "state": outcome}

    # --- the Bots' side (tools) -------------------------------------------------------------

    def devices(self) -> list[dict[str, Any]]:
        if not self.exists():
            return []
        with self._db() as db:
            rows = db.execute("SELECT * FROM devices ORDER BY last_seen DESC").fetchall()
        return [{**dict(row), "sharing": json.loads(row["sharing"])} for row in rows]

    def pick(self, need: str, wanted: Any = None) -> dict[str, Any] | None:
        """The device a tool reads or writes: the one named (id or name), else the one that synced
        last among those sharing ``need`` (a sharing key)."""
        sharing = [device for device in self.devices() if device["sharing"].get(need)]
        if isinstance(wanted, str) and wanted.strip():
            text = wanted.strip().casefold()
            named = [device for device in sharing if device["id"] == wanted.strip() or device["name"].casefold() == text]
            if not named:
                raise PhoneError("no_such_device", f"No device called {wanted.strip()} shares this")
            return named[0]
        return sharing[0] if sharing else None

    def dataset(self, device_id: str, kind: str) -> tuple[Any, float | None]:
        with self._db() as db:
            row = db.execute("SELECT body, synced_at FROM datasets WHERE device_id = ? AND kind = ?",
                             (device_id, kind)).fetchone()
        return (json.loads(row["body"]), row["synced_at"]) if row else (None, None)

    def add_change(self, device: dict[str, Any], kind: str, fields: dict[str, Any], target: dict[str, Any] | None,
                   summary: str, reason: Any = None, asker: dict[str, Any] | None = None) -> dict[str, Any]:
        """Queues a change. ``asker`` is the chat that asked (``key``: its gateway route, ``session``, ``profile``),
        told when the phone answers; without a route nobody is told and ``pending`` reports the outcome."""
        if kind not in CHANGE_KINDS:
            raise PhoneError("invalid", "Unknown change")
        now = self.clock()
        auto = bool(device["sharing"].get("auto_add")) and kind in AUTO_KINDS
        ttl = SHORTCUT_TTL_S if kind in SHORTCUT_CHANGE_KINDS else CHANGE_TTL_S
        change = {"id": new_change_id(), "device_id": device["id"], "kind": kind, "fields": fields, "target": target,
                  "reason": clean_text(reason, "reason", MAX_REASON_CHARS, cap=True), "summary": summary,
                  "auto": auto, "created_at": now, "expires_at": now + ttl}
        with self._db() as db:
            self._expire(db, now)
            waiting = db.execute("SELECT COUNT(*) FROM changes WHERE device_id = ? AND state = 'waiting'",
                                 (device["id"],)).fetchone()[0]
            if waiting >= MAX_PENDING:
                raise PhoneError("too_many_pending", f"{MAX_PENDING} changes already wait for the phone; ask the person "
                                                     "to open Neo first", 409)
            asker = asker or {}
            db.execute("INSERT INTO changes (id, device_id, kind, fields, target, reason, summary, auto, state, created_at, "
                       "expires_at, asker_key, asker_session, asker_profile) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'waiting', ?, ?, ?, ?, ?)",
                       (change["id"], device["id"], kind, json.dumps(fields), json.dumps(target) if target else None,
                        change["reason"], summary, int(auto), now, change["expires_at"], _asker_text(asker.get("key")),
                        _asker_text(asker.get("session")), _asker_text(asker.get("profile"))))
        return {**change, "device_name": device["name"]}

    def withdraw(self, change_id: Any, profile: str | None = None) -> dict[str, Any]:
        """A Bot takes back a change still waiting (the chat already settled it). Only the profile that asked can,
        when the change says which one did. The phone stops being offered it; an outcome for it still counts if the
        phone had already fetched it (``record_outcome``)."""
        if not isinstance(change_id, str) or not _CHANGE_ID.match(change_id.strip()):
            raise PhoneError("invalid", "change_id is missing or malformed")
        change_id = change_id.strip()
        now = self.clock()
        with self._db() as db:
            self._expire(db, now)
            row = db.execute("SELECT c.*, d.name AS device_name, d.time_zone AS time_zone FROM changes c "
                             "LEFT JOIN devices d ON d.id = c.device_id WHERE c.id = ?", (change_id,)).fetchone()
            if row is None or (profile and row["asker_profile"] and row["asker_profile"] != profile):
                raise PhoneError("not_found", "No such change from this Bot", 404)
            if row["state"] != "waiting":
                return {**self._report(row, now), "withdrawn": False}
            # The Bot that withdrew it knows: nothing to report or tell.
            db.execute("UPDATE changes SET state = 'withdrawn', finished_at = ?, reported = 1, tell = NULL WHERE id = ?",
                       (now, change_id))
            row = db.execute("SELECT c.*, d.name AS device_name, d.time_zone AS time_zone FROM changes c "
                             "LEFT JOIN devices d ON d.id = c.device_id WHERE c.id = ?", (change_id,)).fetchone()
        return {**self._report(row, now), "withdrawn": True}

    def tells_due(self, profile: str) -> bool:
        """A cheap read for the teller's poll: an outcome waits to be told to a chat of this profile."""
        if not self.exists():
            return False
        db = sqlite3.connect(self.path, timeout=5.0)
        try:
            if db.execute("PRAGMA user_version").fetchone()[0] < 2:
                return False
            return db.execute("SELECT 1 FROM changes WHERE tell = 'due' AND asker_profile = ? AND tell_after <= ? "
                              "LIMIT 1", (profile, self.clock())).fetchone() is not None
        finally:
            db.close()

    def claim_tells(self, profile: str, limit: int = 5) -> list[dict[str, Any]]:
        """The outcomes due to be told to this profile's chats, claimed in one write: each is marked told (and
        reported) before anyone tells it, so two processes, or a crash halfway, never tell twice. An outcome a Bot
        already read (``pending``, ``earlier_changes``) is skipped. ``release_tell`` puts back one nobody took."""
        if not self.exists():
            return []
        now = self.clock()
        with self._db() as db:
            rows = db.execute("SELECT c.*, d.name AS device_name, d.time_zone AS time_zone FROM changes c "
                              "LEFT JOIN devices d ON d.id = c.device_id WHERE c.tell = 'due' AND c.asker_profile = ? "
                              "AND c.tell_after <= ? ORDER BY c.finished_at, c.rowid LIMIT ?",
                              (profile, now, limit)).fetchall()
            claimed = []
            for row in rows:
                if row["reported"]:
                    db.execute("UPDATE changes SET tell = 'skipped' WHERE id = ? AND tell = 'due'", (row["id"],))
                    continue
                if db.execute("UPDATE changes SET tell = 'told', reported = 1 WHERE id = ? AND tell = 'due'",
                              (row["id"],)).rowcount:
                    claimed.append({**self._report(row, now), "session_key": row["asker_key"],
                                    "session_id": row["asker_session"], "tries": row["tell_tries"]})
        return claimed

    def release_tell(self, change_id: str) -> str:
        """No host took the tell: try again later, or after the last wait leave it to ``pending`` (unreported
        again). Answers the tell's new state."""
        now = self.clock()
        with self._db() as db:
            row = db.execute("SELECT tell, tell_tries FROM changes WHERE id = ?", (change_id,)).fetchone()
            if row is None or row["tell"] != "told":
                return row["tell"] if row else "gone"
            tries = row["tell_tries"] + 1
            if tries > len(TELL_RETRY_S):
                db.execute("UPDATE changes SET tell = 'gave_up', tell_tries = ?, reported = 0 WHERE id = ?",
                           (tries, change_id))
                return "gave_up"
            db.execute("UPDATE changes SET tell = 'due', tell_tries = ?, tell_after = ?, reported = 0 WHERE id = ?",
                       (tries, now + TELL_RETRY_S[tries - 1], change_id))
            return "due"

    def changes(self, limit: int = 20) -> list[dict[str, Any]]:
        """Recent changes for the Bots, newest first; marks the finished ones it returns reported (an older
        outcome past ``limit`` still reaches a Bot through ``unreported``)."""
        if not self.exists():
            return []
        now = self.clock()
        with self._db() as db:
            self._expire(db, now)
            rows = db.execute("SELECT c.*, d.name AS device_name, d.time_zone AS time_zone FROM changes c "
                              "LEFT JOIN devices d ON d.id = c.device_id ORDER BY c.created_at DESC, c.rowid DESC LIMIT ?",
                              (limit,)).fetchall()
            db.executemany("UPDATE changes SET reported = 1 WHERE id = ?",
                           ((row["id"],) for row in rows if row["state"] != "waiting"))
        return [self._report(row, now) for row in rows]

    def unreported(self) -> list[dict[str, Any]]:
        """Finished changes no Bot has seen yet; marks them seen."""
        if not self.exists():
            return []
        now = self.clock()
        with self._db() as db:
            self._expire(db, now)
            rows = db.execute("SELECT c.*, d.name AS device_name, d.time_zone AS time_zone FROM changes c "
                              "LEFT JOIN devices d ON d.id = c.device_id WHERE c.state != 'waiting' AND c.reported = 0 "
                              "ORDER BY c.created_at, c.rowid LIMIT 10").fetchall()
            for row in rows:
                db.execute("UPDATE changes SET reported = 1 WHERE id = ?", (row["id"],))
        return [self._report(row, now) for row in rows]

    @staticmethod
    def _expire(db: sqlite3.Connection, now: float) -> None:
        db.execute("UPDATE changes SET state = 'expired', finished_at = ? WHERE state = 'waiting' AND expires_at <= ?",
                   (now, now))
        db.execute("DELETE FROM changes WHERE state != 'waiting' AND finished_at < ?", (now - FINISHED_KEPT_S,))

    @staticmethod
    def _wire(row: sqlite3.Row) -> dict[str, Any]:
        """A change as the phone takes it (Neo's `PhoneChange`)."""
        change = {"id": row["id"], "kind": row["kind"], "fields": json.loads(row["fields"]),
                  "summary": row["summary"], "auto": bool(row["auto"]),
                  "created_at": int(row["created_at"]), "expires_at": int(row["expires_at"])}
        if row["target"]:
            change["target"] = json.loads(row["target"])
        if row["reason"]:
            change["reason"] = row["reason"]
        # The Bot that asked, so Neo shows the change under it in Bots → Needs You (docs/neo-phone.md §2).
        if "asker_profile" in row.keys() and row["asker_profile"]:
            change["profile"] = row["asker_profile"]
        return change

    @staticmethod
    def _report(row: sqlite3.Row, now: float) -> dict[str, Any]:
        entry: dict[str, Any] = {"change_id": row["id"], "kind": row["kind"], "summary": row["summary"],
                                 "state": row["state"], "device": row["device_name"] or "a removed device",
                                 "asked": ago(row["created_at"], now),
                                 "offered_to_phone": row["offered_at"] is not None}
        if row["finished_at"]:
            entry["finished"] = ago(row["finished_at"], now)
        for key in ("note", "result", "item_id"):
            if row[key]:
                entry[key] = row[key]
        if row["auto"]:
            entry["without_asking"] = True
        return entry
