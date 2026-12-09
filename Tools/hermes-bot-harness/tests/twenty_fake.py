"""In-memory fake of Twenty's REST list API for the S35 feed tests (no pytest import)."""
import importlib
import json
import re
import urllib.error
import urllib.parse

FORBIDDEN = {"subject", "text", "title", "description", "handle", "displayName", "location", "conferenceLink"}


def uid(n):
    return f"00000000-0000-4000-8000-{n:012d}"


def stamp(epoch):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def split_filters(text):
    parts, depth, quoted, current = [], 0, False, ""
    for char in text:
        if char == '"':
            quoted = not quoted
        elif not quoted and char == "[":
            depth += 1
        elif not quoted and char == "]":
            depth -= 1
        if char == "," and not depth and not quoted:
            parts.append(current)
            current = ""
        else:
            current += char
    return [part for part in (*parts, current) if part]


def matches(row, clause):
    field, op, value = re.fullmatch(r"(\w+)\[(\w+)\]:(.*)", clause).groups()
    have = row.get(field)
    if op == "in":
        return have in json.loads(value)
    if op == "is":
        return have is not None if value == "NOT_NULL" else have is None
    if value.startswith('"'):
        value = json.loads(value)
    else:
        value = {"true": True, "false": False}.get(value, value)  # bare enums stay strings
    return {"eq": have == value, "gt": have is not None and have > value,
            "gte": have is not None and have >= value}[op]


class FakeTwenty:
    """Serves the REST list shapes the live API returned, and records every request."""

    def __init__(self, page=60):
        self.tables = {name: [] for name in ("messageChannelMessageAssociations", "messages",
                                             "calendarEventParticipants", "calendarEvents")}
        self.requests = []
        self.page = page

    def __call__(self, path):
        self.requests.append(path)
        obj, _, raw = path.partition("?")
        params = dict(urllib.parse.parse_qsl(raw))
        fields = params["fields"].split(",")
        assert params["depth"] == "0" and not FORBIDDEN & set(fields), path
        source = importlib.import_module("twenty_source")
        name = obj.split("/")[0]
        assert set(fields) <= set(source.FIELDS[name]), path
        if "/" in obj:
            record = next((row for row in self.tables[name] if row["id"] == obj.split("/")[1]), None)
            if record is None:
                raise urllib.error.HTTPError(path, 404, "Not Found", {}, None)
            return {"data": {"calendarEvent": record}}
        found = [row for row in self.tables[name]
                 if all(matches(row, clause) for clause in split_filters(params.get("filter", "")))]
        if params.get("order_by", "").startswith("createdAt"):
            found.sort(key=lambda row: row["createdAt"])
        start = int(params.get("starting_after", 0))
        page = found[start:start + self.page]
        return {"data": {name: page}, "totalCount": len(found),
                "pageInfo": {"hasNextPage": start + self.page < len(found),
                             "endCursor": str(start + self.page)}}

    def mail(self, n, thread, direction, created, received=None):
        self.tables["messages"].append({"id": uid(1000 + n), "messageThreadId": thread,
                                        "receivedAt": stamp(received if received is not None else created)})
        self.tables["messageChannelMessageAssociations"].append(
            {"id": uid(2000 + n), "messageId": uid(1000 + n), "direction": direction, "createdAt": stamp(created)})
