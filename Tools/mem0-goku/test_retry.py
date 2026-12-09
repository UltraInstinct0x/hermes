"""Failed background writes are queued and resent with the same Idempotency-Key.
Neutral fixtures; the queue lives in the test's throwaway Hermes home."""

import json
import logging
import os
import stat

import httpx

from testkit import FakeMem0, make_provider, settle

SECRET_TEXT = "I moved to a new flat on Elm Street last week."


def _queued(provider):
    path = provider._queue.path
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _sync(provider):
    provider.sync_turn(SECRET_TEXT, "Congratulations on the move.")
    settle(provider)


def test_a_502_is_queued_with_its_key_and_resent_with_the_same_key(plugin):
    server = FakeMem0()
    server.fail_next = [502]
    provider = make_provider(plugin, server)
    _sync(provider)
    [entry] = _queued(provider)
    first_key = server.calls("POST", "/memories")[0]["headers"]["idempotency-key"]
    assert entry["op"]["headers"]["Idempotency-Key"] == first_key

    entry_due = dict(entry, next_at=0)
    provider._queue.path.write_text(json.dumps(entry_due) + "\n")
    provider._queue.drain(provider._deliver)
    resent = server.calls("POST", "/memories")[-1]
    assert resent["headers"]["idempotency-key"] == first_key
    assert _queued(provider) == []
    assert len(server.rows) == 1


def test_timeouts_and_connection_errors_are_queued(plugin):
    for failure in (httpx.ReadTimeout, httpx.ConnectError):
        server = FakeMem0()
        server.fail_next = [failure]
        provider = make_provider(plugin, server)
        _sync(provider)
        assert len(_queued(provider)) == 1, failure.__name__


def test_in_progress_409_and_429_are_queued(plugin):
    for status in (409, 429):
        server = FakeMem0()
        server.fail_next = [status]
        provider = make_provider(plugin, server)
        _sync(provider)
        assert len(_queued(provider)) == 1, status


def test_other_4xx_are_dropped_not_queued(plugin):
    server = FakeMem0()
    server.fail_next = [422]
    provider = make_provider(plugin, server)
    _sync(provider)
    assert _queued(provider) == []


def test_nothing_to_remember_is_not_retried(plugin):
    server = FakeMem0()
    provider = make_provider(plugin, server)
    provider._transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"results": []}))
    _sync(provider)
    assert _queued(provider) == []


def test_queue_file_is_private_per_profile_and_in_the_hermes_root(plugin):
    server = FakeMem0()
    server.fail_next = [503]
    provider = make_provider(plugin, server)
    _sync(provider)
    path = provider._queue.path
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
    assert path.parent.name == "mem0-goku" and path.name.startswith("retry-")


def test_queue_is_bounded_by_count_and_age(plugin):
    server = FakeMem0()
    provider = make_provider(plugin, server)
    queue = provider._queue
    queue.max_entries = 3
    now = [1_000_000.0]
    queue._clock = lambda: now[0]
    for i in range(5):
        queue.push({"kind": "http", "method": "POST", "path": "/memories", "json": {"n": i}, "headers": {}})
    assert [e["op"]["json"]["n"] for e in _queued(provider)] == [2, 3, 4]

    queue.push({"kind": "http", "method": "POST", "path": "/memories", "json": {"n": 9}, "headers": {}})
    now[0] += queue.max_age_secs + 1
    queue.push({"kind": "http", "method": "POST", "path": "/memories", "json": {"n": 10}, "headers": {}})
    assert [e["op"]["json"]["n"] for e in _queued(provider)] == [10]


def test_an_entry_gives_up_after_max_attempts(plugin):
    server = FakeMem0()
    provider = make_provider(plugin, server)
    queue = provider._queue
    queue.max_attempts = 2
    queue.push({"kind": "http", "method": "POST", "path": "/memories", "json": {}, "headers": {}})
    for _ in range(2):
        entries = _queued(provider)
        entries[0]["next_at"] = 0
        queue.path.write_text("".join(json.dumps(e) + "\n" for e in entries))
        queue.drain(lambda op: "retry")
    assert _queued(provider) == []


def test_queued_writes_drain_on_the_next_turn(plugin):
    server = FakeMem0()
    server.fail_next = [502]
    provider = make_provider(plugin, server)
    _sync(provider)
    entries = _queued(provider)
    entries[0]["next_at"] = 0
    provider._queue.path.write_text(json.dumps(entries[0]) + "\n")
    provider.on_turn_start(2, "hello there, how are things")
    settle(provider)
    assert _queued(provider) == []
    assert len(server.rows) == 1


def test_an_unfinished_write_at_shutdown_is_queued(plugin, monkeypatch):
    import threading

    gate = threading.Event()
    server = FakeMem0()
    real = server.handler

    def slow(request):
        if request.method == "POST":
            gate.wait(3)
        return real(request)

    provider = make_provider(plugin, server)
    provider._transport = httpx.MockTransport(slow)
    monkeypatch.setattr(plugin, "_SHUTDOWN_JOIN_SECS", 0.05)
    provider.sync_turn(SECRET_TEXT, "ok.")
    provider.shutdown()
    gate.set()
    settle(provider)
    assert len(_queued(provider)) == 1


def test_no_memory_content_in_logs(plugin, caplog):
    server = FakeMem0()
    server.fail_next = [502, 502]
    provider = make_provider(plugin, server)
    with caplog.at_level(logging.DEBUG):
        _sync(provider)
        provider.on_memory_write("add", "user", SECRET_TEXT)
        settle(provider)
        provider._queue.drain(provider._deliver)
    text = caplog.text
    assert "Elm Street" not in text and "Congratulations" not in text
