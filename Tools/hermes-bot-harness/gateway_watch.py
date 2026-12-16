"""Run on a separate host; alert directly to an independent HTTPS receiver."""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import time
import uuid
from contextlib import closing
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def gateway_reachable(url):
    try:
        with build_opener(NoRedirect()).open(url, timeout=5) as response:
            data = json.loads(response.read(4096))
            return response.status == 200 and isinstance(data, dict) and data.get("status") == "ok"
    except (OSError, ValueError, HTTPException):
        return False


def dispatcher_fresh(tick_file, now, max_age):
    try:
        with tick_file.open("rb") as stream:
            data = json.loads(stream.read(4096))
        tick = data.get("last_dispatch_tick") if isinstance(data, dict) else None
    except (OSError, ValueError):
        return False
    return type(tick) in (int, float) and 0 <= now - tick <= max_age


def supervisor_fresh(tick_file, now, max_age):
    """None for a legacy tick file without the key; otherwise the timestamp must be fresh."""
    try:
        with tick_file.open("rb") as stream:
            data = json.loads(stream.read(4096))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or "last_supervisor_run" not in data:
        return None
    tick = data.get("last_supervisor_run")
    return type(tick) in (int, float) and 0 <= now - tick <= max_age


def send_alert(url, token, alert):
    body = json.dumps(alert).encode()
    headers = {"Content-Type": "application/json", "Idempotency-Key": alert["id"]}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, data=body, headers=headers, method="POST")
    with build_opener(NoRedirect()).open(request, timeout=5) as response:
        if not 200 <= response.status < 300:
            raise OSError("alert receiver refused the notification")


def update(state_file, observations, send):
    state_file.touch(mode=0o600, exist_ok=True)
    with closing(sqlite3.connect(state_file, timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS health (signal TEXT PRIMARY KEY, healthy INTEGER NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS alerts (id TEXT PRIMARY KEY, signal TEXT, status TEXT)")
        for signal, healthy in observations.items():
            prior = db.execute("SELECT healthy FROM health WHERE signal=?", (signal,)).fetchone()
            if (prior is None and not healthy) or (prior is not None and bool(prior[0]) != healthy):
                db.execute("INSERT INTO alerts VALUES (?, ?, ?)", (uuid.uuid4().hex, signal,
                           "recovered" if healthy else "down"))
            db.execute("INSERT INTO health VALUES (?, ?) ON CONFLICT(signal) "
                       "DO UPDATE SET healthy=excluded.healthy", (signal, healthy))
    with closing(sqlite3.connect(state_file, timeout=30)) as db:
        while True:
            with db:
                db.execute("BEGIN IMMEDIATE")
                alert = db.execute("SELECT id, signal, status FROM alerts ORDER BY rowid LIMIT 1").fetchone()
                if alert is None:
                    return
                send(dict(zip(("id", "signal", "status"), alert)))
                db.execute("DELETE FROM alerts WHERE id=?", (alert[0],))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--health-url", required=True)
    parser.add_argument("--tick-file", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--max-tick-age", default=180, type=float)
    args = parser.parse_args()
    alert_url, alert_token = os.environ.get("NEO_WATCH_ALERT_URL", ""), os.environ.get("NEO_WATCH_ALERT_TOKEN")
    health, receiver = urlsplit(args.health_url), urlsplit(alert_url)
    if health.scheme not in {"https", "http"} or not health.hostname or health.username is not None:
        parser.error("health URL must be HTTP(S) without embedded credentials")
    if (receiver.scheme != "https" or not receiver.hostname or receiver.hostname == health.hostname
            or receiver.username is not None):
        parser.error("NEO_WATCH_ALERT_URL must be HTTPS on an independent host without embedded credentials")
    if not math.isfinite(args.max_tick_age) or args.max_tick_age <= 0:
        parser.error("--max-tick-age must be finite and positive")
    now = time.time()
    observations = {
        "gateway": gateway_reachable(args.health_url),
        "dispatcher": dispatcher_fresh(args.tick_file, now, args.max_tick_age),
    }
    supervisor_health = supervisor_fresh(args.tick_file, now, args.max_tick_age)
    if supervisor_health is not None:
        observations["supervisor"] = supervisor_health
    try:
        update(args.state, observations, lambda alert: send_alert(alert_url, alert_token, alert))
    except (OSError, ValueError, HTTPException, sqlite3.Error):
        parser.exit(1, "gateway watcher could not persist or deliver; retry on the next run\n")


if __name__ == "__main__":
    main()
