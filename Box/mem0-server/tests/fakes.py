"""A real (patched) mem0 ``Memory`` with fake LLM, embedder and vector store.

Fixtures are neutral and invented. The fake LLM is scripted: it answers mem0's extraction prompt
and the supersede judge from rules a test sets, and records every prompt it saw.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from types import SimpleNamespace
from typing import Callable, Optional

from mem0.configs.prompts import ADDITIVE_EXTRACTION_PROMPT
from mem0.memory.main import Memory
from mem0.memory.storage import SQLiteManager

import supersede

DIMS = 64


def embed_text(text: str) -> list:
    vec = [0.0] * DIMS
    for word in re.findall(r"[a-z]+", text.lower()):
        word = word[:-1] if len(word) > 3 and word.endswith("s") else word  # "lives" ~ "live"
        vec[int(hashlib.md5(word.encode()).hexdigest(), 16) % DIMS] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class FakeEmbedder:
    def embed(self, text, memory_action=None):
        return embed_text(text if isinstance(text, str) else json.dumps(text))

    def embed_batch(self, texts, memory_action=None):
        return [self.embed(t) for t in texts]


class FakeVectorStore:
    """In-memory store with pgvector's result shape (score = 1 - cosine distance)."""

    def __init__(self):
        self.rows: dict[str, dict] = {}

    def insert(self, vectors, ids=None, payloads=None):
        for vec, rid, payload in zip(vectors, ids, payloads):
            self.rows[rid] = {"vector": vec, "payload": dict(payload)}

    def _matches(self, payload, filters):
        return all(payload.get(k) == v for k, v in (filters or {}).items() if k in ("user_id", "agent_id", "run_id"))

    def search(self, query, vectors, top_k=5, filters=None):
        hits = []
        for rid, row in self.rows.items():
            if not self._matches(row["payload"], filters):
                continue
            score = sum(a * b for a, b in zip(vectors, row["vector"]))
            hits.append(SimpleNamespace(id=rid, score=max(0.0, score), payload=dict(row["payload"])))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:top_k]

    def keyword_search(self, query, top_k=5, filters=None):
        return None

    def get(self, vector_id):
        row = self.rows.get(vector_id)
        return SimpleNamespace(id=vector_id, score=None, payload=dict(row["payload"])) if row else None

    def update(self, vector_id, vector=None, payload=None):
        if vector is not None:
            self.rows[vector_id]["vector"] = vector
        if payload is not None:
            self.rows[vector_id]["payload"] = dict(payload)

    def delete(self, vector_id):
        self.rows.pop(vector_id, None)

    def list(self, filters=None, top_k=None):
        return [[SimpleNamespace(id=rid, score=None, payload=dict(r["payload"])) for rid, r in self.rows.items()
                 if self._matches(r["payload"], filters)]]


class ScriptedLLM:
    """``extract(new_text, existing) -> list | str`` answers extraction; ``judge(new, existing) -> list``
    answers the supersede judge. A str from ``extract`` is returned raw (to fake broken output)."""

    def __init__(self, extract: Optional[Callable] = None, judge: Optional[Callable] = None):
        self.extract = extract or (lambda new_text, existing: [])
        self.judge = judge or (lambda new, existing: [])
        self.extraction_prompts: list[str] = []
        self.judge_inputs: list[dict] = []
        self.calls: list[dict] = []

    def generate_response(self, messages, response_format=None, **kwargs):
        system, user = messages[0]["content"], messages[-1]["content"]
        self.calls.append({"system": system[:40], "response_format": response_format})
        if system == ADDITIVE_EXTRACTION_PROMPT or system.startswith(ADDITIVE_EXTRACTION_PROMPT):
            self.extraction_prompts.append(user)
            existing = json.loads(_section(user, "Existing Memories") or "[]")
            new_text = _section(user, "New Messages") or ""
            out = self.extract(new_text, existing)
            return out if isinstance(out, str) else json.dumps({"memory": out})
        if system == supersede.JUDGE_PROMPT:
            data = json.loads(user)
            self.judge_inputs.append(data)
            out = self.judge(data["new_memories"], data["existing_memories"])
            return out if isinstance(out, str) else json.dumps({"supersedes": out})
        raise AssertionError(f"unexpected prompt: {system[:60]}")


def _section(prompt: str, title: str) -> Optional[str]:
    match = re.search(rf"## {re.escape(title)}\n(.*?)(?:\n\n## |\n\n# Output|\Z)", prompt, re.S)
    return match.group(1).strip() if match else None


def build_memory(tmp_path, llm: ScriptedLLM) -> Memory:
    memory = Memory.__new__(Memory)
    memory.config = SimpleNamespace(llm=SimpleNamespace(config={}))
    memory.embedding_model = FakeEmbedder()
    memory.vector_store = FakeVectorStore()
    memory._entity_store = FakeVectorStore()
    memory.llm = llm
    memory.db = SQLiteManager(str(tmp_path / "history.db"))
    memory.custom_instructions = None
    memory.reranker = None
    memory.api_version = "v1.1"
    memory.enable_graph = False
    return memory
