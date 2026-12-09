"""Twenty mail and calendar metadata for the S35 native cron feed.

Every request names its fields (``fields=``) at ``depth=0``. The feed never asks Twenty
for a subject, body, title, description, address or display name, so that content stays
in Twenty. Receipts keep opaque hashes, Twenty's own timestamps and a fixed reason enum.
"""
from __future__ import annotations

import json
import os
import re
import stat
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from receipts import TTL, Receipt, opaque

PAGE = 60
MAX_PAGES = 10
REFRESH = 86400  # rewrite an unchanged cursor daily so it outlives the 7-day receipt TTL
BATCH = 50
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
SUBJECT = re.compile(rf"^subject_ref: twenty:(thread|event):({UUID})$", re.MULTILINE)
KEY = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
# Twenty writes millisecond UTC stamps; one fixed width keeps MAX(cursor) chronological.
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# The only fields the feed reads. Tests assert every request stays inside this map.
FIELDS = {
    "messageChannelMessageAssociations": ("id", "createdAt", "direction", "message"),
    "messages": ("id", "messageThread", "receivedAt"),
    "calendarEventParticipants": ("id", "calendarEvent", "responseStatus"),
    "calendarEvents": ("id", "startsAt", "isCanceled"),
}
REASONS = ("email:owner_thread", "email:other", "calendar:needs_response")


def source_account(url: str) -> str:
    """Opaque id of one Twenty instance: receipts, cursors and the wake allowlist are scoped to it,
    so pointing the feed at another instance starts a fresh, silent baseline."""
    return opaque("twenty", url.rstrip("/").lower())


def valid_url(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    if parts.username or parts.password or parts.query or parts.fragment or not parts.hostname:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOOPBACK)


def read_credential(path: Path, key: str) -> str:
    """Read one ``KEY=value`` line from an owner-only env file; the value is never logged."""
    if not KEY.fullmatch(key):
        raise ValueError("credential key must be an environment variable name")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("credential file must be a regular file readable only by its owner")
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.strip().removeprefix("export ").partition("=")
        if sep and name.strip() == key:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if value:
                return value
    raise LookupError("credential key is not set in the credential file")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib would forward the bearer header to a redirect target.
    def redirect_request(self, *args, **kwargs):
        return None


def client(url: str, token: str, timeout: float = 20):
    if not valid_url(url):
        raise ValueError("Twenty URL must be https, or http on loopback")
    base = url.rstrip("/") + "/rest/"
    opener = urllib.request.build_opener(_NoRedirect)

    def fetch(path):
        request = urllib.request.Request(base + path, headers={"Authorization": "Bearer " + token,
                                                               "Accept": "application/json"})
        with opener.open(request, timeout=timeout) as response:
            return json.loads(response.read())
    return fetch


def stamp(value) -> datetime:
    if not isinstance(value, str) or not STAMP.fullmatch(value):
        raise ValueError("unexpected Twenty timestamp")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def when(value) -> float:
    """Epoch seconds for a record timestamp (receivedAt, startsAt); cursors use :func:`stamp`."""
    if not isinstance(value, str):
        raise ValueError("unexpected Twenty timestamp")
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError("Twenty timestamp without a zone")
    return moment.timestamp()


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def query(obj, filters=(), order=None, after=None):
    params = {"fields": ",".join(FIELDS[obj]), "depth": "0", "limit": str(PAGE)}
    if filters:
        params["filter"] = ",".join(filters)
    if order:
        params["order_by"] = order
    if after:
        params["starting_after"] = after
    return obj + "?" + urllib.parse.urlencode(params)


def rows(fetch, obj, filters=(), order=None):
    """All pages of a list, and whether the page cap cut it short."""
    found, after = [], None
    for _ in range(MAX_PAGES):
        body = fetch(query(obj, filters, order, after))
        page = body["data"][obj]
        if not isinstance(page, list):
            raise ValueError("expected a Twenty record list")
        found.extend(page)
        info = body.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            return found, False
        after = info.get("endCursor")
        if not isinstance(after, str) or not after:
            raise ValueError("Twenty reported another page without a cursor")
    return found, True


def among(field, ids):
    for value in ids:
        if not isinstance(value, str) or not re.fullmatch(UUID, value):
            raise ValueError("unexpected Twenty record id")
    return f"{field}[in]:[" + ",".join(f'"{value}"' for value in ids) + "]"


def batched(fetch, obj, field, ids, *filters, complete=None):
    """Rows for ids in chunks; ``complete`` (a list) gets False appended if any chunk was cut short."""
    ids = sorted(set(ids))
    found = []
    for start in range(0, len(ids), BATCH):
        chunk, truncated = rows(fetch, obj, (among(field, ids[start:start + BATCH]), *filters))
        found.extend(chunk)
        if truncated and complete is not None:
            complete.append(False)
    return found


def cursor_state(store, account, name, now):
    """(highest live cursor, when the newest cursor row was written), or (None, None)."""
    with closing(store.open()) as db:
        return db.execute("SELECT MAX(cursor), MAX(created_at) FROM receipts WHERE source='twenty_cursor' "
                          "AND account=? AND expires_at>?", (opaque(account, name), now)).fetchone()


def latest_cursor(store, account, name, now):
    return cursor_state(store, account, name, now)[0]


def mark(store, account, name, cursor, now):
    """Write a cursor row only when it moves or the last one is a day old.

    A row per 5-minute run would fill the shared receipts table (MAX_ROWS) and evict the
    dedupe rows that keep a reply or an invite from waking twice."""
    current, written = cursor_state(store, account, name, now)
    if current is not None and cursor <= current and written is not None and written > now - REFRESH:
        return
    store.add(Receipt("twenty_cursor", opaque(account, name), cursor,
                      opaque("twenty_cursor", account, name, str(now)), "twenty:cursor", 0, now, now + TTL))


def owner_threads(fetch, threads):
    """Threads in which the owner's mailbox has sent at least one message."""
    if not threads:
        return set()
    messages = batched(fetch, "messages", "messageThreadId", threads)
    thread_of = {row["id"]: row.get("messageThreadId") for row in messages}
    sent = batched(fetch, "messageChannelMessageAssociations", "messageId", thread_of, "direction[eq]:OUTGOING")
    return {thread_of[row["messageId"]] for row in sent if thread_of.get(row.get("messageId"))}


def scan_mail(store, fetch, now, account):
    cursor = latest_cursor(store, account, "mail", now)
    if cursor is None:
        # First sight: start from now without reading history.
        mark(store, account, "mail", iso(now), now)
        return
    stamp(cursor)
    found, truncated = rows(fetch, "messageChannelMessageAssociations", (f'createdAt[gte]:"{cursor}"',),
                            "createdAt[AscNullsFirst]")
    for row in found:
        stamp(row.get("createdAt"))
    incoming = [row for row in found if row.get("direction") == "INCOMING" and row.get("messageId")]
    messages = {row["id"]: row for row in batched(fetch, "messages", "id", [row["messageId"] for row in incoming])}
    owned = owner_threads(fetch, {row.get("messageThreadId") for row in messages.values()} - {None})
    for row in incoming:
        message = messages.get(row["messageId"]) or {}
        received = message.get("receivedAt")
        fresh = received is not None and when(received) > now - TTL
        reason = "email:owner_thread" if message.get("messageThreadId") in owned else "email:other"
        store.add(Receipt("email", account, row["createdAt"], opaque("email", account, row["id"]),
                          reason, 3 if reason == "email:owner_thread" and fresh else 0, now, now + TTL))
    # Rows arrive oldest first, so a page-capped run still advances without a gap.
    high_water = max([cursor, *(row["createdAt"] for row in found)])
    if truncated:
        store.add(Receipt("twenty_scan", account, cursor, opaque("twenty_scan", account, "mail", str(now)),
                          "twenty:mail_truncated", 0, now, now + TTL))
    mark(store, account, "mail", high_water, now)


def scan_calendar(store, fetch, now, account):
    baseline = latest_cursor(store, account, "calendar", now) is None
    pending, truncated = rows(fetch, "calendarEventParticipants",
                              ("workspaceMemberId[is]:NOT_NULL", "responseStatus[eq]:NEEDS_ACTION"))
    complete = [not truncated]
    events = {row["id"]: row for row in batched(
        fetch, "calendarEvents", "id", [row["calendarEventId"] for row in pending if row.get("calendarEventId")],
        "isCanceled[eq]:false", f'startsAt[gt]:"{iso(now)}"', complete=complete)}
    live = set()
    for row in pending:
        event = events.get(row.get("calendarEventId"))
        if event is None or event.get("isCanceled") is not False:
            continue
        starts = event["startsAt"]
        when(starts)
        # A rescheduled event is a new receipt; an unanswered one re-raises when the receipt expires.
        key = opaque("calendar", account, row["id"], starts)
        live.add(key)
        store.add(Receipt("calendar", account, starts, key,
                          "calendar:needs_response", 0 if baseline else 3, now, now + TTL))
    if all(complete):
        retire(store, account, live)
    mark(store, account, "calendar", "baselined", now)  # presence only: the calendar is read whole each run


def retire(store, account, live):
    """Drop wake candidates a complete scan no longer finds pending (answered, canceled, moved, started).

    Only raised rows go; silent baseline rows stay so pre-existing invites never wake. Answered
    and canceled invites are not pending, so they are never re-added. An invite that becomes
    pending again (moved back to an earlier time) is a fresh receipt and can wake."""
    with closing(store.open()) as db, db:
        raised = db.execute("SELECT id, dedupe_key FROM receipts WHERE source='calendar' AND account=? "
                            "AND importance>0", (account,)).fetchall()
        db.executemany("DELETE FROM receipts WHERE id=?", [(row_id,) for row_id, key in raised if key not in live])


def thread_note(fetch, thread, since):
    # receivedAt, not the association's import time: a late import of an old reply is not news.
    messages = rows(fetch, "messages", (f'messageThreadId[eq]:"{thread}"', f'receivedAt[gt]:"{iso(since)}"'))[0]
    if not messages:
        return None
    found = batched(fetch, "messageChannelMessageAssociations", "messageId", [row["id"] for row in messages])
    directions = sorted({row.get("direction") for row in found} & {"INCOMING", "OUTGOING"})
    if not directions:
        return None
    labels = {"INCOMING": "a reply arrived", "OUTGOING": "the owner replied"}
    return ("External update on the referenced Twenty email thread: "
            + " and ".join(labels[value] for value in directions) + ".")


def event_note(fetch, event, now):
    try:
        record = fetch(f"calendarEvents/{event}?" + urllib.parse.urlencode(
            {"fields": ",".join(FIELDS["calendarEvents"]), "depth": "0"}))["data"]["calendarEvent"]
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if record.get("isCanceled") is True:
        return "External update: the referenced Twenty calendar event was canceled."
    answers = {row.get("responseStatus") for row in rows(
        fetch, "calendarEventParticipants", (f'calendarEventId[eq]:"{event}"', "workspaceMemberId[is]:NOT_NULL"))[0]}
    answered = sorted(answers & {"ACCEPTED", "DECLINED", "TENTATIVE"})
    if answered:
        return f"External update: the owner answered the referenced calendar invite ({answered[0].lower()})."
    if when(record["startsAt"]) <= now:
        return "External update: the referenced Twenty calendar event has started."
    return None


def reconcile_cards(board, fetch, now, assignee="hermesbot"):
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect

    path = kb.kanban_db_path(board=board)
    if not path.is_file():
        return
    with closing(connect(path, board=board)) as db:
        for task in kb.list_tasks(db, assignee=assignee, status="blocked"):
            body = task.body or ""
            lines = body.splitlines()
            refs = SUBJECT.findall(body)
            if (task.block_kind != "needs_input" or "type: needs_input" not in lines or len(refs) != 1
                    or sum(line.startswith("subject_ref:") for line in lines) != 1):
                continue
            blocked = [event.created_at for event in kb.list_events(db, task.id)
                       if event.kind == "blocked" and isinstance(event.created_at, int)]
            if not blocked:
                continue
            kind, ident = refs[0]
            note = thread_note(fetch, ident, max(blocked)) if kind == "thread" else event_note(fetch, ident, now)
            if note is None:
                continue
            current = kb.get_task(db, task.id)
            if not current or (current.status, current.block_kind, current.assignee, current.body) != (
                    "blocked", "needs_input", assignee, task.body):
                continue
            if not any(comment.author == "s35-twenty" and comment.body == note
                       for comment in kb.list_comments(db, task.id)):
                kb.add_comment(db, task.id, "s35-twenty", note)
            kb.unblock_task(db, task.id)


def reconcile(store, settings, now, fetch=None):
    twenty = settings["twenty"]
    account = source_account(twenty["url"])
    if fetch is None:
        fetch = client(twenty["url"], read_credential(Path(twenty["credential_file"]), twenty["credential_key"]))
    try:
        reconcile_cards(settings["board"], fetch, now)
    finally:
        try:
            scan_mail(store, fetch, now, account)
        finally:
            scan_calendar(store, fetch, now, account)
