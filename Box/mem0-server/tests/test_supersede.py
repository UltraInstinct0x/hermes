"""The newer fact surfaces over the older one, across Bots, through the real routes.

A real (patched) mem0 Memory with a scripted LLM, a bag-of-words embedder and an in-memory vector
store. Fixtures are neutral and invented.
"""

import importlib
import json
import re
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

with patch("server_state.initialize_state"):
    main = importlib.import_module("main")

import supersede  # noqa: E402
from fakes import ScriptedLLM, build_memory  # noqa: E402

OLD_FACT = "User lives in Lyon"
NEW_FACT = "User moved and now lives with their sister in another city"


def _extract(new_text, existing):
    """Scripted extraction: one fact per message, linked to existing rows about living."""
    if "Lyon" in new_text:
        return [{"id": "0", "text": OLD_FACT, "attributed_to": "user"}]
    if "moved" in new_text:
        links = [e["id"] for e in existing if "lives" in e["text"]]
        return [{"id": "0", "text": NEW_FACT, "attributed_to": "user", "linked_memory_ids": links}]
    if "tea" in new_text:
        return [{"id": "0", "text": "User likes green tea", "attributed_to": "user"}]
    if "coffee" in new_text:
        links = [e["id"] for e in existing if "tea" in e["text"]]
        return [{"id": "0", "text": "User also likes coffee", "attributed_to": "user", "linked_memory_ids": links}]
    if "trivial" in new_text:
        return []
    raise AssertionError(new_text)


def _judge(new, existing):
    """Scripted judge: a move supersedes a living fact; nothing else supersedes."""
    out = []
    for n in new:
        if "moved" in n["text"]:
            out += [{"new_id": n["id"], "old_id": e["id"], "reason": "moved"} for e in existing if "lives in" in e["text"]]
    return out


@pytest.fixture
def world(tmp_path):
    llm = ScriptedLLM(extract=_extract, judge=_judge)
    memory = build_memory(tmp_path, llm)
    with patch.object(main, "get_memory_instance", return_value=memory), \
            patch.object(main, "_persist_request_log", return_value=None), \
            patch.object(main, "_idempotency") as store:
        store.claim.side_effect = AssertionError("no Idempotency-Key in these tests")
        with TestClient(main.app) as client:
            yield client, memory, llm


def _say(client, agent, text):
    response = client.post("/memories", json={
        "messages": [{"role": "user", "content": text}], "user_id": "goku", "agent_id": agent, "infer": True,
    })
    assert response.status_code == 200, response.text
    return response.json()["results"]


def _history_events(memory, memory_id):
    return [h["event"] for h in memory.db.get_history(memory_id)]


def test_cross_bot_contradiction_new_row_ranks_first_and_old_is_superseded(world):
    client, memory, llm = world
    [old] = _say(client, "botA", "I live in Lyon")

    # Without the supersede step the old row wins this query (the bag-of-words scores 0.25 vs 0.17),
    # which is the failure seen on the box.
    raw = memory.search("where do I live", filters={"user_id": "goku"})["results"]
    assert raw[0]["id"] == old["id"]

    [new] = _say(client, "botB", "I moved; I now live with my sister elsewhere")

    # Bot B's add saw Bot A's row (user-wide lookup) and linked to it.
    assert OLD_FACT in llm.extraction_prompts[-1]
    new_payload = memory.vector_store.get(new["id"]).payload
    assert new_payload["linked_memory_ids"] == [old["id"]]
    assert new_payload["supersedes"] == [old["id"]]
    assert new["supersedes"] == [old["id"]]

    old_payload = memory.vector_store.get(old["id"]).payload
    assert old_payload["superseded_by"] == new["id"]
    assert old_payload["superseded_by_agent"] == "botB"
    assert old_payload["superseded_reason"] == "moved"
    assert old_payload["superseded_at"]
    assert old_payload["data"] == OLD_FACT  # non-destructive
    assert old_payload["updated_at"] == old_payload["created_at"]  # recency ranking is not disturbed
    assert "SUPERSEDE" in _history_events(memory, old["id"])

    results = client.post("/search", json={"query": "where do I live", "user_id": "goku"}).json()["results"]
    assert results[0]["id"] == new["id"]
    assert old["id"] not in [r["id"] for r in results]

    both = client.post("/search", json={"query": "where do I live", "user_id": "goku", "include_superseded": True}).json()["results"]
    assert [r["id"] for r in both] == [new["id"], old["id"]]
    assert both[1]["superseded"] is True and both[0]["superseded"] is False


def test_complementary_facts_do_not_supersede_each_other(world):
    client, memory, llm = world
    [tea] = _say(client, "botA", "I like tea")
    [coffee] = _say(client, "botB", "I also like coffee")

    assert llm.judge_inputs, "the judge was asked"
    assert memory.vector_store.get(coffee["id"]).payload["linked_memory_ids"] == [tea["id"]]
    for row in (tea, coffee):
        assert not memory.vector_store.get(row["id"]).payload.get("superseded_by")
    results = client.post("/search", json={"query": "tea coffee", "user_id": "goku"}).json()["results"]
    assert {tea["id"], coffee["id"]} <= {r["id"] for r in results}


def test_a_link_alone_never_supersedes(world):
    client, memory, llm = world
    llm.judge = lambda new, existing: []
    [old] = _say(client, "botA", "I live in Lyon")
    [new] = _say(client, "botB", "I moved; I now live with my sister elsewhere")
    assert memory.vector_store.get(new["id"]).payload["linked_memory_ids"] == [old["id"]]
    assert not memory.vector_store.get(old["id"]).payload.get("superseded_by")


def test_judge_failure_keeps_the_add(world):
    client, memory, llm = world
    [old] = _say(client, "botA", "I live in Lyon")
    llm.judge = lambda new, existing: '{"final{"\n\n\n'
    [new] = _say(client, "botB", "I moved; I now live with my sister elsewhere")
    assert memory.vector_store.get(new["id"]) is not None
    assert not memory.vector_store.get(old["id"]).payload.get("superseded_by")
    assert sum(1 for c in llm.calls if c["system"] == supersede.JUDGE_PROMPT[:40]) == 2  # one retry
    assert all(c["response_format"] is None for c in llm.calls if c["system"] == supersede.JUDGE_PROMPT[:40])


def test_judge_ids_outside_the_candidates_are_ignored(world):
    client, memory, llm = world
    [old] = _say(client, "botA", "I live in Lyon")
    llm.judge = lambda new, existing: [{"new_id": "n0", "old_id": "99"}, {"new_id": "n5", "old_id": "0"},
                                       {"new_id": "n0", "old_id": old["id"]}]
    _say(client, "botB", "I moved; I now live with my sister elsewhere")
    assert not memory.vector_store.get(old["id"]).payload.get("superseded_by")


def test_superseded_rows_are_not_dedup_targets(world):
    """A fact that comes back is stored again instead of being matched to its superseded row."""
    client, memory, llm = world
    [old] = _say(client, "botA", "I live in Lyon")
    _say(client, "botB", "I moved; I now live with my sister elsewhere")
    llm.judge = lambda new, existing: []
    [again] = _say(client, "botA", "I live in Lyon again")
    assert again["id"] != old["id"]
    assert OLD_FACT not in llm.extraction_prompts[-1]


def test_deleting_the_newer_row_restores_the_older(world):
    client, memory, llm = world
    [old] = _say(client, "botA", "I live in Lyon")
    [new] = _say(client, "botB", "I moved; I now live with my sister elsewhere")
    response = client.delete(f"/memories/{new['id']}", headers={"X-Mem0-Actor": "hermesbot"})
    assert response.status_code == 200
    assert not memory.vector_store.get(old["id"]).payload.get("superseded_by")
    assert "UNSUPERSEDE" in _history_events(memory, old["id"])
    events = memory.db.get_history(new["id"])
    assert any(h["event"] == "DELETE_BY" and h["actor_id"] == "hermesbot" for h in events)


def test_any_agent_can_update_and_delete_any_row_and_is_recorded(world):
    client, memory, llm = world
    [row] = _say(client, "botA", "I live in Lyon")
    response = client.put(f"/memories/{row['id']}", json={"text": "User lived in Lyon until 2026"},
                          headers={"X-Mem0-Actor": "botC"})
    assert response.status_code == 200, response.text
    payload = memory.vector_store.get(row["id"]).payload
    assert payload["data"] == "User lived in Lyon until 2026"
    assert payload["updated_by"] == "botC"
    assert payload["agent_id"] == "botA"  # the writer stays the writer
    assert any(h["event"] == "UPDATE_BY" and h["actor_id"] == "botC" for h in memory.db.get_history(row["id"]))

    assert client.delete(f"/memories/{row['id']}", headers={"X-Mem0-Actor": "botC"}).status_code == 200
    assert memory.vector_store.get(row["id"]) is None


def test_update_clears_a_supersede_mark(world):
    client, memory, llm = world
    [old] = _say(client, "botA", "I live in Lyon")
    _say(client, "botB", "I moved; I now live with my sister elsewhere")
    client.put(f"/memories/{old['id']}", json={"text": "User lived in Lyon before moving"}, headers={"X-Mem0-Actor": "botB"})
    assert not memory.vector_store.get(old["id"]).payload.get("superseded_by")


def test_manual_mark_and_clear(world):
    client, memory, llm = world
    [row] = _say(client, "botA", "I live in Lyon")
    assert client.post(f"/memories/{row['id']}/supersede", json={"reason": "outdated"},
                       headers={"X-Mem0-Actor": "botC"}).status_code == 200
    assert memory.vector_store.get(row["id"]).payload["superseded_by"] == "manual"
    assert client.post("/search", json={"query": "where do I live", "user_id": "goku"}).json()["results"] == []
    assert client.delete(f"/memories/{row['id']}/supersede", headers={"X-Mem0-Actor": "botC"}).status_code == 200
    assert client.post("/search", json={"query": "where do I live", "user_id": "goku"}).json()["results"]


def test_unknown_row_is_404_and_bad_actor_is_422(world):
    client, memory, llm = world
    assert client.delete("/memories/00000000-0000-0000-0000-000000000000").status_code == 404
    assert client.put("/memories/00000000-0000-0000-0000-000000000000", json={"text": "x"}).status_code == 404
    [row] = _say(client, "botA", "I live in Lyon")
    assert client.delete(f"/memories/{row['id']}", headers={"X-Mem0-Actor": "not ok!"}).status_code == 422


def test_a_malformed_id_is_404_not_a_server_error(world):
    """pgvector's id column is a UUID; a non-UUID id must not reach Postgres and come back as a 5xx."""
    client, _, _ = world
    for bad in ("old-1", "1; drop", "x" * 40):
        assert client.get(f"/memories/{bad}").status_code == 404
        assert client.get(f"/memories/{bad}/history").status_code == 404
        assert client.put(f"/memories/{bad}", json={"text": "x"}).status_code == 404
        assert client.delete(f"/memories/{bad}").status_code == 404
        assert client.post(f"/memories/{bad}/supersede", json={}).status_code == 404


def test_supersede_can_be_switched_off(world, monkeypatch):
    client, memory, llm = world
    monkeypatch.setenv("MEM0_SUPERSEDE", "false")
    [old] = _say(client, "botA", "I live in Lyon")
    _say(client, "botB", "I moved; I now live with my sister elsewhere")
    assert not llm.judge_inputs
    assert not memory.vector_store.get(old["id"]).payload.get("superseded_by")


def test_verbatim_adds_also_supersede(world):
    """A fact stored verbatim (infer=false, the Bots' conclude tool) supersedes too."""
    client, memory, llm = world
    [old] = _say(client, "botA", "I live in Lyon")
    response = client.post("/memories", json={
        "messages": [{"role": "user", "content": NEW_FACT}], "user_id": "goku", "agent_id": "botB", "infer": False,
    })
    assert response.status_code == 200
    assert memory.vector_store.get(old["id"]).payload["superseded_by"] == response.json()["results"][0]["id"]


# -- carrying the still-true rest of a compound row --------------------------------------------------

COMPOUND = "User lives in Lyon and works as a nurse at the city hospital"
REST = "User works as a nurse at the city hospital"


def _compound_world(world, still_true=REST):
    client, memory, llm = world
    base_extract = llm.extract

    def extract(new_text, existing):
        if "nurse" in new_text:
            return [{"id": "0", "text": COMPOUND, "attributed_to": "user"}]
        return base_extract(new_text, existing)

    def judge(new, existing):
        return [{"new_id": n["id"], "old_id": e["id"], "reason": "moved", "still_true": still_true}
                for n in new if "moved" in n["text"] for e in existing if "lives in" in e["text"]]

    llm.extract, llm.judge = extract, judge
    return client, memory, llm


def test_a_compound_row_keeps_its_other_facts_current(world):
    client, memory, _ = _compound_world(world)
    [old] = _say(client, "botA", "I live in Lyon and I'm a nurse at the city hospital")
    old_payload = memory.vector_store.get(old["id"]).payload
    [new] = _say(client, "botB", "I moved; I now live with my sister elsewhere")

    [carried_id] = new["carried"]
    carried = memory.vector_store.get(carried_id).payload
    assert carried["data"] == REST
    assert carried["agent_id"] == "botA" and carried["user_id"] == "goku"
    assert carried["carried_from"] == old["id"] and carried["carried_by"] == "botB"
    # the facts were recorded when the old row was, so they rank (and are labelled) by that date
    assert carried["created_at"] == old_payload["created_at"]
    assert carried["updated_at"] == old_payload["created_at"]
    assert not carried.get("superseded_by")

    marked = memory.vector_store.get(old["id"]).payload
    assert marked["superseded_by"] == new["id"] and marked["superseded_carry"] == carried_id

    results = client.post("/search", json={"query": "nurse hospital", "user_id": "goku"}).json()["results"]
    ids = [r["id"] for r in results]
    assert carried_id in ids and old["id"] not in ids


def test_deleting_the_newer_row_restores_the_old_one_and_removes_the_carry(world):
    client, memory, _ = _compound_world(world)
    [old] = _say(client, "botA", "I live in Lyon and I'm a nurse at the city hospital")
    [new] = _say(client, "botB", "I moved; I now live with my sister elsewhere")
    [carried_id] = new["carried"]
    assert client.delete(f"/memories/{new['id']}", headers={"X-Mem0-Actor": "botC"}).status_code == 200
    assert not memory.vector_store.get(old["id"]).payload.get("superseded_by")
    assert memory.vector_store.get(carried_id) is None


def test_an_edited_carry_survives_a_restore(world):
    client, memory, _ = _compound_world(world)
    [old] = _say(client, "botA", "I live in Lyon and I'm a nurse at the city hospital")
    [new] = _say(client, "botB", "I moved; I now live with my sister elsewhere")
    [carried_id] = new["carried"]
    client.put(f"/memories/{carried_id}", json={"text": "User works as a head nurse"}, headers={"X-Mem0-Actor": "botA"})
    assert client.delete(f"/memories/{old['id']}/supersede", headers={"X-Mem0-Actor": "botC"}).status_code == 200
    assert memory.vector_store.get(carried_id) is not None


def test_an_invented_remainder_is_not_kept_but_the_old_row_is_still_marked(world):
    client, memory, _ = _compound_world(world, still_true="User works as a pilot for a Danish airline")
    [old] = _say(client, "botA", "I live in Lyon and I'm a nurse at the city hospital")
    [new] = _say(client, "botB", "I moved; I now live with my sister elsewhere")
    assert "carried" not in new
    assert memory.vector_store.get(old["id"]).payload["superseded_by"] == new["id"]
    assert "CARRY_REJECTED" in _history_events(memory, old["id"])


def test_a_failed_carry_still_marks_the_old_row(world, monkeypatch):
    client, memory, _ = _compound_world(world)
    [old] = _say(client, "botA", "I live in Lyon and I'm a nurse at the city hospital")
    monkeypatch.setattr(supersede, "_carry", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("store down")))
    [new] = _say(client, "botB", "I moved; I now live with my sister elsewhere")
    assert "carried" not in new
    assert memory.vector_store.get(old["id"]).payload["superseded_by"] == new["id"]
    assert "CARRY_FAILED" in _history_events(memory, old["id"])


def test_carry_can_be_switched_off(world, monkeypatch):
    monkeypatch.setenv("MEM0_SUPERSEDE_CARRY", "false")
    client, memory, _ = _compound_world(world)
    [old] = _say(client, "botA", "I live in Lyon and I'm a nurse at the city hospital")
    [new] = _say(client, "botB", "I moved; I now live with my sister elsewhere")
    assert "carried" not in new
    assert memory.vector_store.get(old["id"]).payload["superseded_by"] == new["id"]


def test_grounding_check():
    old = "User weighs 82 kg, is 180 cm tall and trains at the gym three times a week"
    assert supersede.carry_is_grounded("User is 180 cm tall and trains at the gym three times a week", old)
    assert supersede.carry_is_grounded("User runs marathons on weekends",
                                       "User works as a nurse at the city hospital and runs marathons on weekends")
    assert not supersede.carry_is_grounded("User is 180 cm tall and plays tennis on Sundays", old)
    assert not supersede.carry_is_grounded(old, old)
    assert not supersede.carry_is_grounded("", old)
