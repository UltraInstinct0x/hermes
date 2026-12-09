"""mem0-goku: self-hosted mem0 provider using raw HTTP.

No SDK dependency. Talks directly to the self-hosted mem0 REST API.
Lives in the profile plugins dir (untracked by git) so it survives pulls.
Single source of truth: ~/.hermes/mem0.json (or profile-local mem0.json).

API surface (self-hosted OSS v1):
  POST /search   — search memories (query, user_id, top_k, rerank)
  POST /memories — add memory (messages, user_id, agent_id, infer)
  GET  /memories — list all (user_id query param)
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

import httpx

from agent.memory_provider import MemoryProvider
from hermes_constants import get_hermes_home

logger = logging.getLogger(__name__)

# Circuit breaker
_BREAKER_THRESHOLD = 5
_BREAKER_COOLDOWN_SECS = 120


def _load_config() -> dict:
    """Load config: env vars as defaults, mem0.json overrides."""
    config = {
        "api_key": os.environ.get("MEM0_API_KEY", ""),
        "user_id": os.environ.get("MEM0_USER_ID", "hermes-user"),
        "agent_id": os.environ.get("MEM0_AGENT_ID", "poke"),
        "host": os.environ.get("MEM0_HOST", ""),
        "rerank": True,
    }

    config_path = get_hermes_home() / "mem0.json"
    if config_path.exists():
        try:
            file_cfg = json.loads(config_path.read_text(encoding="utf-8"))
            # Accept both base_url and host keys
            if "base_url" in file_cfg and file_cfg["base_url"]:
                file_cfg.setdefault("host", file_cfg.pop("base_url"))
            config.update({k: v for k, v in file_cfg.items() if v is not None and v != ""})
        except Exception:
            pass

    return config


OWN_AGENT_BOOST = 0.02
DEFAULT_HALF_LIFE_DAYS = 90.0
PREFETCH_MAX_ITEMS = 5
PREFETCH_ITEM_CHARS = 280      # ~70 tokens each, so the injected block stays near 350 tokens
PREFETCH_TOTAL_CHARS = 1200


def _age_days(row: dict, now: Optional[datetime] = None) -> Optional[float]:
    """Age of a memory in days from updated_at/created_at (None if unknown)."""
    raw = row.get("updated_at") or row.get("created_at")
    if not isinstance(raw, str):
        return None
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, ((now or datetime.now(timezone.utc)) - when).total_seconds() / 86400.0)


def _decayed(score: float, age_days: Optional[float], half_life_days: float) -> float:
    """rank = score * exp(-age / half_life). Never zero, so nothing is ever hidden."""
    if age_days is None or half_life_days <= 0:
        return score
    return score * math.exp(-age_days / half_life_days)


def _age_label(age_days: Optional[float]) -> str:
    if age_days is None:
        return ""
    if age_days < 1:
        return "today"
    if age_days < 60:
        return f"{int(age_days)}d"
    if age_days < 730:
        return f"{int(age_days // 30)}mo"
    return f"{int(age_days // 365)}y"


def _row_agent(row: dict) -> Optional[str]:
    """agent_id of the agent that wrote a memory row (top level or metadata)."""
    agent = row.get("agent_id")
    if not agent and isinstance(row.get("metadata"), dict):
        agent = row["metadata"].get("agent_id")
    return agent or None


def _labelled(row: dict) -> str:
    """Memory text prefixed with writer and age, e.g. '[clawd, 3mo] ...'."""
    tag = ", ".join(t for t in (_row_agent(row), _age_label(_age_days(row))) if t)
    return f"[{tag}] {row.get('memory', '')}" if tag else row.get("memory", "")


def _prefetch_block(results: list) -> str:
    """Bounded recall block: at most 5 labelled, truncated memories, ~1200 chars in total."""
    lines, used = [], 0
    for r in results:
        if not r.get("memory"):
            continue
        line = _labelled(r)
        if len(line) > PREFETCH_ITEM_CHARS:
            line = line[:PREFETCH_ITEM_CHARS].rstrip() + "..."
        if lines and used + len(line) > PREFETCH_TOTAL_CHARS:
            break
        lines.append(f"- {line}")
        used += len(line)
        if len(lines) >= PREFETCH_MAX_ITEMS:
            break
    return "\n".join(lines)


def _default_host() -> str:
    """Return the default host for the self-hosted API: MEM0_HOST, else none (set host in mem0.json)."""
    return os.environ.get("MEM0_HOST", "")


class Mem0GokuMemoryProvider(MemoryProvider):
    """Self-hosted mem0 via raw HTTP. No SDK dependency."""

    def __init__(self):
        self._config = None
        self._http: Optional[httpx.Client] = None
        self._api_key = ""
        self._host = _default_host()
        self._user_id = "hermes-user"
        self._agent_id = "poke"
        self._rerank = True

        # Circuit breaker state
        self._consecutive_failures = 0
        self._breaker_open_until = 0.0

        # Prefetch/sync threads
        self._prefetch_result = ""
        self._prefetch_lock = threading.Lock()
        self._prefetch_thread: Optional[threading.Thread] = None
        self._sync_thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------
    # MemoryProvider interface
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return "mem0-goku"

    def is_available(self) -> bool:
        cfg = _load_config()
        return bool(cfg.get("api_key"))

    def save_config(self, values: dict, hermes_home: str) -> None:
        from pathlib import Path
        config_path = Path(hermes_home) / "mem0.json"
        existing = {}
        if config_path.exists():
            try:
                existing = json.loads(config_path.read_text())
            except Exception:
                pass
        existing.update(values)
        from utils import atomic_json_write
        atomic_json_write(config_path, existing, mode=0o600)

    def get_config_schema(self):
        return [
            {"key": "api_key", "description": "Mem0 API key", "secret": True,
             "required": True, "env_var": "MEM0_API_KEY"},
            {"key": "host", "description": "Self-hosted API base URL",
             "default": _default_host()},
            {"key": "user_id", "description": "User identifier", "default": "hermes-user"},
            {"key": "agent_id", "description": "Agent identifier", "default": "poke"},
            {"key": "rerank", "description": "Enable reranking",
             "default": "true", "choices": ["true", "false"]},
        ]

    def initialize(self, session_id: str, **kwargs) -> None:
        self._config = _load_config()
        self._api_key = self._config.get("api_key", "")
        self._host = self._config.get("host", _default_host())
        # An explicitly configured principal is canonical across gateways.
        # Gateway-native sender IDs are only a fallback for multi-user setups.
        self._user_id = self._config.get("user_id") or kwargs.get("user_id") or "hermes-user"
        self._agent_id = self._config.get("agent_id", "poke")
        self._rerank = self._config.get("rerank", True)
        self._reset_breaker()

    def system_prompt_block(self) -> str:
        return (
            "# Mem0 Memory\n"
            f"Active. User: {self._user_id}. Memory is shared by all of the owner's agents.\n"
            "Memories most relevant to each message are injected automatically as recalled "
            "context, labelled [agent, age]. That is only a short sample: before answering "
            "anything about the owner's history, preferences, people, projects or past "
            "decisions, call mem0_search (all agents, newest and most relevant first). "
            "Store durable new facts with mem0_conclude; mem0_profile gives an overview."
        )

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------

    def _http_client(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(
                base_url=self._host.rstrip("/"),
                headers={
                    "Content-Type": "application/json",
                    "X-API-Key": self._api_key,
                },
                timeout=30.0,
            )
        return self._http

    def _is_breaker_open(self) -> bool:
        if self._consecutive_failures < _BREAKER_THRESHOLD:
            return False
        if time.monotonic() >= self._breaker_open_until:
            self._consecutive_failures = 0
            return False
        return True

    def _record_success(self):
        self._consecutive_failures = 0

    def _record_failure(self):
        self._consecutive_failures += 1
        if self._consecutive_failures >= _BREAKER_THRESHOLD:
            self._breaker_open_until = time.monotonic() + _BREAKER_COOLDOWN_SECS
            logger.warning(
                "mem0-goku breaker tripped after %d failures, pausing %ds",
                self._consecutive_failures, _BREAKER_COOLDOWN_SECS,
            )

    def _reset_breaker(self):
        self._consecutive_failures = 0
        self._breaker_open_until = 0.0

    # ------------------------------------------------------------------
    # API calls
    # ------------------------------------------------------------------

    def _call_agent_id(self, agent_id: Optional[str]) -> Optional[str]:
        """Explicit per-call partition, or None for the whole user (the default).

        Reads are user-wide so an agent sees what poke, clawd, hermes... stored.
        Writes (`_add`) always use this agent's own mem0.json agent_id.
        """
        if isinstance(agent_id, str) and agent_id.strip():
            return agent_id.strip()
        return None

    def _half_life_days(self) -> float:
        raw = (self._config or {}).get("half_life_days", os.environ.get("MEM0_HALF_LIFE_DAYS"))
        try:
            return float(raw) if raw is not None else DEFAULT_HALF_LIFE_DAYS
        except (TypeError, ValueError):
            return DEFAULT_HALF_LIFE_DAYS

    def _rerank_recent(self, results: list, own_boost: bool = True) -> list:
        """Order by relevance * exp(-age/half_life) (+ small own-agent boost). Hides nothing."""
        half_life = self._half_life_days()

        def rank(r: dict) -> float:
            try:
                score = float(r.get("score") or 0)
            except (TypeError, ValueError):
                score = 0.0
            ranked = _decayed(score, _age_days(r), half_life)
            if own_boost and _row_agent(r) == self._agent_id:
                ranked += OWN_AGENT_BOOST
            return ranked
        return sorted(results, key=rank, reverse=True)

    def _search(self, query: str, top_k: int = 10, rerank: bool = None, agent_id: Optional[str] = None) -> list:
        client = self._http_client()
        resolved = self._call_agent_id(agent_id)
        filters: dict = {"user_id": self._user_id}
        if resolved:
            filters["agent_id"] = resolved
        payload: dict = {"query": query, "filters": filters}
        if top_k:
            payload["top_k"] = top_k
        if rerank is not None:
            payload["rerank"] = rerank
        elif self._rerank:
            payload["rerank"] = True

        resp = client.post(urljoin(self._host.rstrip("/") + "/", "search"), json=payload)
        resp.raise_for_status()
        data = resp.json()
        results = data.get("results", [])
        return self._rerank_recent(results, own_boost=not resolved)

    def _get_all(self, agent_id: Optional[str] = None) -> list:
        """Get all memories for the current user (one agent only if agent_id is given)."""
        client = self._http_client()
        params: dict = {"user_id": self._user_id}
        resolved = self._call_agent_id(agent_id)
        if resolved:
            params["agent_id"] = resolved
        resp = client.get(urljoin(self._host.rstrip("/") + "/", "memories"), params=params)
        resp.raise_for_status()
        data = resp.json()
        # Can be a list directly or {"results": [...]}
        if isinstance(data, list):
            return data
        return data.get("results", [])

    def _add(self, messages: list, infer: bool = True) -> dict:
        client = self._http_client()
        payload = {
            "messages": messages,
            "user_id": self._user_id,
            "agent_id": self._agent_id,
            "infer": bool(infer),
        }
        resp = client.post(urljoin(self._host.rstrip("/") + "/", "memories"), json=payload)
        resp.raise_for_status()
        return resp.json()

    # ------------------------------------------------------------------
    # Prefetch / Sync
    # ------------------------------------------------------------------

    def queue_prefetch(self, query: str, *, session_id: str = "") -> None:
        if self._is_breaker_open():
            return

        def _run():
            try:
                results = self._search(query, top_k=PREFETCH_MAX_ITEMS * 2)
                block = _prefetch_block(results) if results else ""
                if block:
                    with self._prefetch_lock:
                        self._prefetch_result = block
                self._record_success()
            except Exception as e:
                self._record_failure()
                logger.debug("mem0-goku prefetch failed: %s", e)

        if self._prefetch_thread and self._prefetch_thread.is_alive():
            self._prefetch_thread.join(timeout=3.0)
        self._prefetch_thread = threading.Thread(target=_run, daemon=True, name="mem0-prefetch")
        self._prefetch_thread.start()

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        if self._prefetch_thread and self._prefetch_thread.is_alive():
            self._prefetch_thread.join(timeout=3.0)
        with self._prefetch_lock:
            result = self._prefetch_result
            self._prefetch_result = ""
        if not result:
            return ""
        return f"## Mem0 Memory\n{result}"

    def sync_turn(self, user_content: str, assistant_content: str, *, session_id: str = "") -> None:
        from agent.memory_provider import is_trivial_prompt

        # Transport envelopes and acknowledgements are session history, not facts.
        text = (user_content or "").strip()
        if is_trivial_prompt(text) or text.startswith((
            "[ASYNC DELEGATION BATCH COMPLETE", "[IMPORTANT: Background process",
            "[IMPORTANT: You are running as a scheduled cron job.",
            "[Session was just handed off from CLI",
        )):
            return
        if self._is_breaker_open():
            return

        def _sync():
            try:
                messages = [
                    {"role": "user", "content": user_content},
                    {"role": "assistant", "content": assistant_content},
                ]
                self._add(messages, infer=True)
                self._record_success()
            except Exception as e:
                self._record_failure()
                logger.warning("mem0-goku sync failed: %s", e)

        if self._sync_thread and self._sync_thread.is_alive():
            self._sync_thread.join(timeout=5.0)
        self._sync_thread = threading.Thread(target=_sync, daemon=True, name="mem0-sync")
        self._sync_thread.start()

    # ------------------------------------------------------------------
    # Tool schemas & dispatch
    # ------------------------------------------------------------------

    def get_tool_schemas(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "mem0_profile",
                "description": (
                    "Retrieve all stored memories about the user (all agents unless agent_id is set). "
                    "Fast, no reranking. Use at conversation start."
                ),
                "parameters": {"type": "object", "properties": {
                    "agent_id": {"type": "string", "description": "Only this agent's memories. Omit for all."},
                }, "required": []},
            },
            {
                "name": "mem0_search",
                "description": (
                    "Search memories by meaning. Returns relevant facts "
                    "ranked by similarity. Set rerank=true for higher accuracy."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "What to search for."},
                        "rerank": {"type": "boolean",
                                   "description": "Enable reranking (default: false)."},
                        "top_k": {"type": "integer",
                                  "description": "Max results (default: 10, max: 50)."},
                        "agent_id": {"type": "string",
                                     "description": "Only memories written by this agent (hermes, poke, clawd, ...). Omit to search ALL agents (default); each hit says which agent wrote it."},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "mem0_conclude",
                "description": (
                    "Store a durable fact about the user. "
                    "Stored verbatim (no LLM extraction)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "conclusion": {
                            "type": "string",
                            "description": "The fact to store.",
                        },
                    },
                    "required": ["conclusion"],
                },
            },
        ]

    def handle_tool_call(self, tool_name: str, args: dict, **kwargs) -> str:
        from tools.registry import tool_error

        if self._is_breaker_open():
            return json.dumps({
                "error": "mem0 temporarily unavailable (consecutive failures). "
                         "Will retry automatically."
            })

        try:
            client = self._http_client()
            _ = client  # verify client creation
        except Exception as e:
            return tool_error(str(e))

        if tool_name == "mem0_profile":
            try:
                req = args.get("agent_id")
                memories = self._get_all(req if isinstance(req, str) else None)
                self._record_success()
                if not memories:
                    return json.dumps({"result": "No memories stored yet."})
                lines = [_labelled(m) for m in memories if m.get("memory")]
                return json.dumps({"result": "\n".join(lines), "count": len(lines)})
            except Exception as e:
                self._record_failure()
                return tool_error(f"Failed to fetch profile: {e}")

        elif tool_name == "mem0_search":
            query = args.get("query", "")
            if not query:
                return tool_error("Missing required parameter: query")
            rerank = args.get("rerank", False)
            top_k = min(int(args.get("top_k", 10)), 50)
            requested = args.get("agent_id")
            resolved_agent = self._call_agent_id(requested if isinstance(requested, str) else None)
            scope = resolved_agent or "all"
            try:
                results = self._search(query, top_k=top_k, rerank=rerank, agent_id=resolved_agent)
                self._record_success()
                if not results:
                    return json.dumps({"result": "No relevant memories found.", "scope": scope, "count": 0})
                items = []
                for r in results:
                    item = {"memory": r.get("memory", ""), "score": r.get("score", 0)}
                    age = _age_days(r)
                    if age is not None:
                        item["age_days"] = round(age, 1)
                    row_agent = _row_agent(r)
                    if row_agent:
                        item["agent_id"] = row_agent
                    items.append(item)
                return json.dumps({"results": items, "count": len(items), "scope": scope})
            except Exception as e:
                self._record_failure()
                return tool_error(f"Search failed: {e}")

        elif tool_name == "mem0_conclude":
            conclusion = args.get("conclusion", "")
            if not conclusion:
                return tool_error("Missing required parameter: conclusion")
            try:
                self._add(
                    messages=[{"role": "user", "content": conclusion}],
                    infer=False,
                )
                self._record_success()
                return json.dumps({"result": "Fact stored."})
            except Exception as e:
                self._record_failure()
                return tool_error(f"Failed to store: {e}")

        return tool_error(f"Unknown tool: {tool_name}")

    def shutdown(self) -> None:
        for t in (self._prefetch_thread, self._sync_thread):
            if t and t.is_alive():
                t.join(timeout=5.0)
        if self._http:
            self._http.close()
            self._http = None


def register(ctx) -> None:
    ctx.register_memory_provider(Mem0GokuMemoryProvider())
