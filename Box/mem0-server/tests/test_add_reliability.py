"""Lost writes: 5xx on LLM failure, 200 [] on nothing to remember, and idempotent adds.

Idempotency keys live in a throwaway SQLite database here (Postgres on the box). Neutral fixtures.
"""

import importlib
import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

with patch("server_state.initialize_state"):
    main = importlib.import_module("main")

import idempotency  # noqa: E402
from fakes import ScriptedLLM, build_memory  # noqa: E402
from models import IdempotencyKey  # noqa: E402

BROKEN = '{"final{"\n\n\n\n\n\n'  # the shape gpt-oss gave in json_object mode on the box


class Clock:
    def __init__(self):
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


@pytest.fixture
def store(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    IdempotencyKey.__table__.create(engine)
    clock = Clock()
    s = idempotency.IdempotencyStore(sessionmaker(bind=engine, expire_on_commit=False), clock=clock)
    s.clock = clock
    return s


@pytest.fixture
def world(tmp_path, store):
    llm = ScriptedLLM(extract=lambda new, existing: [{"id": "0", "text": "User likes green tea", "attributed_to": "user"}])
    memory = build_memory(tmp_path, llm)
    with patch.object(main, "get_memory_instance", return_value=memory), \
            patch.object(main, "_persist_request_log", return_value=None), \
            patch.object(main, "_idempotency", store):
        with TestClient(main.app) as client:
            yield client, memory, llm


def _body(text="I like green tea", agent="botA"):
    return {"messages": [{"role": "user", "content": text}], "user_id": "goku", "agent_id": agent, "infer": True}


def _extractions(llm):
    return len(llm.extraction_prompts)


# --- 5xx vs 200 [] -----------------------------------------------------------------------------

def test_unparseable_extraction_is_a_5xx_after_one_retry(world):
    client, memory, llm = world
    llm.extract = lambda new, existing: BROKEN
    response = client.post("/memories", json=_body())
    assert response.status_code == 502
    assert response.json()["code"] == "provider_bad_output"
    assert _extractions(llm) == 2
    assert [c["response_format"] for c in llm.calls] == [{"type": "json_object"}, None]
    assert memory.vector_store.rows == {}


def test_the_retry_without_response_format_can_rescue_the_add(world):
    client, memory, llm = world
    answers = iter([BROKEN, [{"id": "0", "text": "User likes green tea"}]])
    llm.extract = lambda new, existing: next(answers)
    response = client.post("/memories", json=_body())
    assert response.status_code == 200
    assert [r["memory"] for r in response.json()["results"]] == ["User likes green tea"]


@pytest.mark.parametrize("answer", ["", "   ", '{"facts": []}', "[]"])
def test_empty_or_wrong_shape_is_a_failure_too(world, answer):
    client, memory, llm = world
    llm.extract = lambda new, existing: answer
    assert client.post("/memories", json=_body()).status_code == 502


def test_nothing_to_remember_stays_200_empty(world):
    client, memory, llm = world
    llm.extract = lambda new, existing: []
    response = client.post("/memories", json=_body("ok thanks"))
    assert response.status_code == 200
    assert response.json() == {"results": []}
    assert _extractions(llm) == 1


def test_llm_error_is_a_5xx(world):
    client, memory, llm = world

    def boom(new, existing):
        raise TimeoutError("provider timed out")

    llm.extract = boom
    response = client.post("/memories", json=_body())
    assert response.status_code == 502
    assert response.json()["code"] == "provider_timeout"


# --- idempotency --------------------------------------------------------------------------------

def test_same_key_twice_adds_once_and_replays_ids(world):
    client, memory, llm = world
    headers = {"Idempotency-Key": "sync-0001-abcdef"}
    first = client.post("/memories", json=_body(), headers=headers)
    second = client.post("/memories", json=_body(), headers=headers)
    assert first.status_code == second.status_code == 200
    assert _extractions(llm) == 1
    assert len(memory.vector_store.rows) == 1
    assert second.headers["Idempotent-Replayed"] == "true"
    assert [r["id"] for r in second.json()["results"]] == [r["id"] for r in first.json()["results"]]
    assert "memory" not in second.json()["results"][0]  # no memory text is stored with the key


def test_retry_while_the_first_is_still_running_gets_409(world, store):
    client, memory, llm = world
    started, release = threading.Event(), threading.Event()

    def slow(new, existing):
        started.set()
        release.wait(5)
        return [{"id": "0", "text": "User likes green tea"}]

    llm.extract = slow
    headers = {"Idempotency-Key": "sync-0002-abcdef"}
    out = {}
    worker = threading.Thread(target=lambda: out.setdefault("r", client.post("/memories", json=_body(), headers=headers)))
    worker.start()
    assert started.wait(5)
    retry = client.post("/memories", json=_body(), headers=headers)
    release.set()
    worker.join(5)
    assert retry.status_code == 409
    assert retry.json()["code"] == "idempotency_in_progress"
    assert out["r"].status_code == 200
    assert len(memory.vector_store.rows) == 1


def test_a_failed_add_releases_the_key_so_the_retry_runs(world):
    client, memory, llm = world
    answers = iter([BROKEN, BROKEN, [{"id": "0", "text": "User likes green tea"}]])
    llm.extract = lambda new, existing: next(answers)
    headers = {"Idempotency-Key": "sync-0003-abcdef"}
    assert client.post("/memories", json=_body(), headers=headers).status_code == 502
    retry = client.post("/memories", json=_body(), headers=headers)
    assert retry.status_code == 200
    assert len(memory.vector_store.rows) == 1


def test_same_key_with_a_different_body_is_refused(world):
    client, memory, llm = world
    headers = {"Idempotency-Key": "sync-0004-abcdef"}
    assert client.post("/memories", json=_body("I like green tea"), headers=headers).status_code == 200
    other = client.post("/memories", json=_body("I like black tea"), headers=headers)
    assert other.status_code == 422
    assert other.json()["code"] == "idempotency_key_reused"


def test_keys_expire_after_a_day(world, store):
    client, memory, llm = world
    headers = {"Idempotency-Key": "sync-0005-abcdef"}
    client.post("/memories", json=_body(), headers=headers)
    store.clock.now += timedelta(hours=25)
    llm.extract = lambda new, existing: [{"id": "0", "text": "User likes green tea a lot"}]
    again = client.post("/memories", json=_body(), headers=headers)
    assert again.status_code == 200
    assert "Idempotent-Replayed" not in again.headers
    assert _extractions(llm) == 2


def test_an_abandoned_claim_can_be_taken_over(store):
    assert store.claim("sync-0006-abcdef", "h").kind == "new"
    assert store.claim("sync-0006-abcdef", "h").kind == "in_progress"
    store.clock.now += idempotency.LEASE + timedelta(seconds=1)
    assert store.claim("sync-0006-abcdef", "h").kind == "new"


def test_malformed_key_is_refused(world):
    client, memory, llm = world
    response = client.post("/memories", json=_body(), headers={"Idempotency-Key": "short"})
    assert response.status_code == 422
    assert _extractions(llm) == 0


def test_store_outage_does_not_block_the_add(world):
    client, memory, llm = world
    with patch.object(main._idempotency, "claim", side_effect=RuntimeError("db down")):
        response = client.post("/memories", json=_body(), headers={"Idempotency-Key": "sync-0007-abcdef"})
    assert response.status_code == 200
    assert len(memory.vector_store.rows) == 1
