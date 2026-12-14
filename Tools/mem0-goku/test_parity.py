"""Parity with the official Hermes mem0 plugin, plus the shared-store tools and hooks.
Fixtures are neutral and invented."""

import json
import logging

import httpx

from testkit import FakeMem0, make_provider, settle

LIVE = {"id": "00000000-0000-4000-8000-00000000b001", "memory": "User moved and now lives with their sister", "agent_id": "botB",
        "user_id": "goku", "created_at": "2026-12-01T09:00:00+00:00", "score": 0.7}
STALE = {"id": "00000000-0000-4000-8000-00000000a001", "memory": "User lives in Lyon", "agent_id": "poke", "user_id": "goku",
         "created_at": "2026-07-02T09:00:00+00:00", "score": 0.8, "metadata": {"superseded_by": "00000000-0000-4000-8000-00000000b001"}}


# -- recall --------------------------------------------------------------------------------

def test_first_turn_of_a_fresh_session_gets_recall_for_the_current_message(plugin):
    server = FakeMem0([LIVE])
    provider = make_provider(plugin, server)
    provider.on_turn_start(1, "where do I live")
    block = provider.prefetch("where do I live")
    assert "[recorded 2026-12-01 · botB] User moved and now lives with their sister" in block
    assert server.calls("POST", "/search")[0]["json"]["query"] == "where do I live"
    status = provider.recall_status()
    assert status is not None and status.count == 1


def test_prefetch_without_turn_start_still_recalls_the_current_message(plugin):
    server = FakeMem0([LIVE])
    provider = make_provider(plugin, server)
    assert "lives with their sister" in provider.prefetch("where do I live")
    assert len(server.calls("POST", "/search")) == 1


import pytest


@pytest.mark.parametrize("value", [False, "false", "off", "0"])
def test_auto_recall_off_injects_nothing_and_never_searches(plugin, value):
    server = FakeMem0([LIVE])
    provider = make_provider(plugin, server, auto_recall=value)
    provider.on_turn_start(1, "where do I live")
    settle(provider)
    assert provider.prefetch("where do I live") == ""
    assert server.calls("POST", "/search") == []
    assert provider.recall_status() is None
    assert "Nothing is injected automatically" in provider.system_prompt_block()


def test_auto_recall_off_keeps_the_search_tool(plugin):
    server = FakeMem0([LIVE])
    provider = make_provider(plugin, server, auto_recall="false")
    result = json.loads(provider.handle_tool_call("mem0_search", {"query": "where do I live"}))
    assert "lives with their sister" in json.dumps(result)


@pytest.mark.parametrize("value", [None, "", True, "true"])
def test_auto_recall_defaults_on(plugin, value):
    server = FakeMem0([LIVE])
    provider = make_provider(plugin, server, **({} if value is None else {"auto_recall": value}))
    assert "lives with their sister" in provider.prefetch("where do I live")
    assert "injected automatically" in provider.system_prompt_block()


def test_recall_is_never_for_the_previous_turn(plugin):
    server = FakeMem0([LIVE])
    provider = make_provider(plugin, server)
    provider.on_turn_start(1, "first question")
    settle(provider)
    provider.prefetch("second question")
    queries = [c["json"]["query"] for c in server.calls("POST", "/search")]
    assert queries[-1] == "second question"


def test_superseded_rows_are_never_injected(plugin):
    server = FakeMem0([LIVE])
    # an older server that ignores include_superseded and returns the stale row anyway
    server.rows["00000000-0000-4000-8000-00000000a001"] = dict(STALE)
    real = server.handler

    def leaky(request):
        response = real(request)
        if request.url.path == "/search":
            data = response.json()
            data["results"].append(dict(STALE))
            return httpx.Response(200, json=data)
        return response

    provider = make_provider(plugin, server)
    provider._transport = httpx.MockTransport(leaky)
    block = provider.prefetch("where do I live")
    assert "Lyon" not in block
    assert "sister" in block


def test_trivial_messages_skip_recall(plugin):
    server = FakeMem0([LIVE])
    provider = make_provider(plugin, server)
    assert provider.prefetch("ok") == ""
    assert not server.calls("POST", "/search")


# -- search tool ---------------------------------------------------------------------------

def test_search_results_have_id_absolute_date_and_writer(plugin):
    server = FakeMem0([LIVE])
    provider = make_provider(plugin, server)
    out = json.loads(provider.handle_tool_call("mem0_search", {"query": "where do I live"}))
    item = out["results"][0]
    assert item["id"] == "00000000-0000-4000-8000-00000000b001"
    assert item["created_at"] == "2026-12-01T09:00:00+00:00"
    assert item["recorded"] == "2026-12-01"
    assert item["agent_id"] == "botB"
    assert "superseded" not in item


def test_search_can_include_superseded_rows_flagged(plugin):
    server = FakeMem0([LIVE, STALE])
    provider = make_provider(plugin, server)
    out = json.loads(provider.handle_tool_call("mem0_search", {"query": "live", "include_superseded": True}))
    stale = next(i for i in out["results"] if i["id"] == "00000000-0000-4000-8000-00000000a001")
    assert stale["superseded"] is True and stale["superseded_by"] == "00000000-0000-4000-8000-00000000b001"
    assert server.calls("POST", "/search")[0]["json"]["include_superseded"] is True


# -- update / delete on any Bot's row --------------------------------------------------------

def test_update_and_delete_work_on_another_bots_row_and_name_the_actor(plugin):
    server = FakeMem0([dict(STALE, metadata={})])
    provider = make_provider(plugin, server, agent_id="hermesbot")
    out = json.loads(provider.handle_tool_call("mem0_update", {"memory_id": "00000000-0000-4000-8000-00000000a001", "text": "User lived in Lyon until 2026"}))
    assert out["written_by"] == "poke" and out["updated_by"] == "hermesbot"
    put = server.calls("PUT", "/memories/00000000-0000-4000-8000-00000000a001")[0]
    assert put["headers"]["x-mem0-actor"] == "hermesbot"
    assert server.rows["00000000-0000-4000-8000-00000000a001"]["memory"] == "User lived in Lyon until 2026"

    out = json.loads(provider.handle_tool_call("mem0_delete", {"memory_id": "00000000-0000-4000-8000-00000000a001"}))
    assert out["deleted_by"] == "hermesbot"
    assert server.calls("DELETE", "/memories/00000000-0000-4000-8000-00000000a001")[0]["headers"]["x-mem0-actor"] == "hermesbot"
    assert "00000000-0000-4000-8000-00000000a001" not in server.rows


def test_update_refuses_another_users_row_and_reports_missing_ones(plugin):
    server = FakeMem0([{"id": "00000000-0000-4000-8000-00000000c001", "memory": "m", "user_id": "someone-else", "agent_id": "a"}])
    provider = make_provider(plugin, server)
    assert "another user" in provider.handle_tool_call("mem0_delete", {"memory_id": "00000000-0000-4000-8000-00000000c001"})
    assert not server.calls("DELETE", "/memories/")
    assert "Memory not found" in provider.handle_tool_call(
        "mem0_update", {"memory_id": "00000000-0000-4000-8000-0000000000ff", "text": "t"})


def test_a_malformed_id_is_not_found_without_a_server_call(plugin):
    server = FakeMem0()
    provider = make_provider(plugin, server)
    for bad in ("old-1", "1; drop", ""):
        out = provider.handle_tool_call("mem0_delete", {"memory_id": bad})
        assert "Memory not found" in out or "Missing required parameter" in out
    assert server.requests == []
    assert provider._consecutive_failures == 0


def test_tool_writes_work_in_any_context(plugin):
    server = FakeMem0([dict(STALE, metadata={})])
    provider = make_provider(plugin, server, agent_context="cron")
    assert "deleted" in provider.handle_tool_call("mem0_delete", {"memory_id": "00000000-0000-4000-8000-00000000a001"})


def test_conclude_reports_what_it_superseded(plugin):
    server = FakeMem0()
    real = server.handler

    def with_supersede(request):
        response = real(request)
        if request.method == "POST" and request.url.path == "/memories":
            data = response.json()
            data["results"][0]["supersedes"] = ["00000000-0000-4000-8000-00000000a001"]
            return httpx.Response(200, json=data)
        return response

    provider = make_provider(plugin, server)
    provider._transport = httpx.MockTransport(with_supersede)
    out = json.loads(provider.handle_tool_call("mem0_conclude", {"conclusion": "User now lives in Porto"}))
    assert out["superseded"] == ["00000000-0000-4000-8000-00000000a001"]
    body = server.calls("POST", "/memories")[0]
    assert body["json"]["infer"] is False
    assert body["headers"]["idempotency-key"]


def test_profile_is_bounded_newest_first_and_hides_superseded(plugin):
    rows = [dict(LIVE), dict(STALE)] + [
        {"id": f"r{i}", "memory": f"m{i}", "user_id": "goku", "agent_id": "poke",
         "created_at": f"2026-11-{i + 1:02d}T00:00:00+00:00"} for i in range(25)]
    provider = make_provider(plugin, FakeMem0(rows))
    out = json.loads(provider.handle_tool_call("mem0_profile", {}))
    ids = [r["id"] for r in out["results"]]
    assert len(ids) == 20 and ids[0] == "00000000-0000-4000-8000-00000000b001" and "00000000-0000-4000-8000-00000000a001" not in ids
    assert all(r.get("recorded") for r in out["results"])


# -- capture -------------------------------------------------------------------------------

def test_sync_caps_each_side_at_a_sentence_boundary_and_keeps_the_assistant(plugin):
    server = FakeMem0()
    provider = make_provider(plugin, server)
    user = "I moved to a new flat. " * 40
    assistant = "Congratulations on the move. " * 40
    provider.sync_turn(user, assistant)
    settle(provider)
    body = server.calls("POST", "/memories")[0]["json"]
    sent_user, sent_assistant = body["messages"][0]["content"], body["messages"][1]["content"]
    assert len(sent_user) <= 450 and sent_user.endswith(".")
    assert len(sent_assistant) <= 450 and sent_assistant.endswith(".")
    assert body["infer"] is True and body["metadata"]["channel"] == "cli"
    assert server.calls("POST", "/memories")[0]["headers"]["idempotency-key"].startswith("mem0-goku-")


def test_no_automatic_writes_in_cron_flush_or_subagent_contexts(plugin):
    for context in ("cron", "flush", "subagent"):
        server = FakeMem0()
        provider = make_provider(plugin, server, agent_context=context)
        provider.sync_turn("I moved to a new flat last week.", "Nice.")
        provider.on_memory_write("add", "user", "Prefers short answers")
        settle(provider)
        assert not server.calls("POST", "/memories"), context


def test_trivial_turns_and_envelopes_are_not_synced(plugin):
    server = FakeMem0()
    provider = make_provider(plugin, server)
    provider.sync_turn("thanks", "You're welcome")
    provider.sync_turn("[IMPORTANT: You are running as a scheduled cron job. ...]", "done")
    settle(provider)
    assert not server.calls("POST", "/memories")


def test_background_work_runs_on_context_threads(plugin, monkeypatch):
    spawned = []
    real = plugin.spawn_context_thread

    def recording(target, *, name, **kwargs):
        spawned.append(name)
        return real(target, name=name, **kwargs)

    monkeypatch.setattr(plugin, "spawn_context_thread", recording)
    server = FakeMem0([LIVE])
    provider = make_provider(plugin, server)
    provider.on_turn_start(1, "where do I live")
    provider.sync_turn("I moved to a new flat last week.", "Nice.")
    settle(provider)
    assert {"mem0-prefetch", "mem0-sync"} <= set(spawned)


# -- built-in memory mirror ----------------------------------------------------------------

def test_memory_write_add_replace_remove_are_mirrored(plugin):
    server = FakeMem0()
    provider = make_provider(plugin, server)
    provider.on_memory_write("add", "user", "Prefers short answers", {"write_origin": "tool"})
    settle(provider)
    [row_id] = list(server.rows)
    assert server.rows[row_id]["metadata"]["source"] == "hermes-builtin-memory"
    assert server.calls("POST", "/memories")[0]["json"]["infer"] is False

    provider.on_memory_write("replace", "user", "Prefers detailed answers",
                             {"previous_content": "Prefers short answers"})
    settle(provider)
    assert server.rows[row_id]["memory"] == "Prefers detailed answers"
    assert server.calls("PUT", f"/memories/{row_id}")[0]["headers"]["x-mem0-actor"] == "hermesbot"

    provider.on_memory_write("remove", "user", "", {"previous_content": "Prefers detailed answers"})
    settle(provider)
    assert row_id not in server.rows


def test_remove_never_deletes_a_merely_similar_row(plugin):
    server = FakeMem0([{"id": "00000000-0000-4000-8000-00000000d001", "memory": "Prefers short answers on weekdays", "user_id": "goku", "agent_id": "poke"}])
    provider = make_provider(plugin, server)
    provider.on_memory_write("remove", "user", "", {"previous_content": "Prefers short answers"})
    settle(provider)
    assert "00000000-0000-4000-8000-00000000d001" in server.rows


def test_replace_without_a_mirrored_row_adds_the_new_entry(plugin):
    server = FakeMem0()
    provider = make_provider(plugin, server)
    provider.on_memory_write("replace", "memory", "Deploys go through the staging box first",
                             {"previous_content": "Deploys go straight to production"})
    settle(provider)
    assert [r["memory"] for r in server.rows.values()] == ["Deploys go through the staging box first"]


def test_hooks_never_raise(plugin, caplog):
    server = FakeMem0()
    provider = make_provider(plugin, server)
    provider._transport = httpx.MockTransport(lambda request: (_ for _ in ()).throw(RuntimeError("boom")))
    provider._http = None
    with caplog.at_level(logging.DEBUG):
        provider.on_turn_start(1, "where do I live")
        assert provider.prefetch("where do I live") == ""
        provider.on_memory_write("add", "user", "Prefers short answers")
        settle(provider)
