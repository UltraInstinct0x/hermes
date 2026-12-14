"""mem0-goku: Hermes memory provider for the owner's self-hosted mem0 server (raw HTTP, no SDK).

On par with the official Hermes mem0 plugin (1.3.0), plus what a shared, multi-Bot store needs:

- recall for the CURRENT message: ``on_turn_start`` starts it and ``prefetch`` waits up to 3 s,
  so the first turn of a fresh session gets memory too;
- every recalled item and search hit carries its id, the date it was recorded and the Bot that
  wrote it; rows the server marked superseded are never injected;
- ``mem0_update`` and ``mem0_delete`` work on any of the user's rows, whichever Bot wrote them;
  the server records this Bot as the actor (``X-Mem0-Actor``);
- each synced turn is capped at 450 characters per side at a sentence boundary;
- writes only from the primary agent context (never cron, flush or subagent runs);
- built-in memory (USER.md / MEMORY.md) adds, replacements and removals are mirrored to mem0;
- failed background writes (5xx, timeout, connection error) go to a per-profile retry queue and
  are resent with the same ``Idempotency-Key``, so a write that did land is not stored twice;
- secrets through the profile-scoped ``get_secret``, background work on ``spawn_context_thread``.

Server API (Box/mem0-server): POST /search, POST/GET /memories, GET/PUT/DELETE /memories/{id}.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from agent.memory_provider import MemoryProvider, RecallStatus, is_trivial_prompt, spawn_context_thread
from agent.secret_scope import get_secret
from hermes_constants import get_default_hermes_root, get_hermes_home, profile_name_for_home
from utils import atomic_json_write, read_json_or_empty

try:  # a package when Hermes loads the plugin
    from .retry_queue import DROP, OK, RETRY, RetryQueue
except ImportError:
    # hermes-bot-fleet's provisioning check loads this file as a bare module (no package), so the
    # sibling is loaded by path rather than relying on the plugin folder being on sys.path.
    import importlib.util as _importlib_util
    import sys as _sys

    _spec = _importlib_util.spec_from_file_location(
        f"{__name__}_retry_queue", Path(__file__).resolve().with_name("retry_queue.py"))
    _retry_module = _importlib_util.module_from_spec(_spec)
    _sys.modules[_spec.name] = _retry_module
    _spec.loader.exec_module(_retry_module)
    DROP, OK, RETRY, RetryQueue = (_retry_module.DROP, _retry_module.OK, _retry_module.RETRY,
                                   _retry_module.RetryQueue)

logger = logging.getLogger(__name__)

_BREAKER_THRESHOLD, _BREAKER_COOLDOWN_SECS, _PREFETCH_WAIT_SECS = 5, 120, 3
_SHUTDOWN_JOIN_SECS = 10.0
_DEFAULT_USER_ID, _DEFAULT_AGENT_ID = "hermes-user", "poke"

OWN_AGENT_BOOST = 0.02
DEFAULT_HALF_LIFE_DAYS = 90.0
PREFETCH_MAX_ITEMS = 5
PREFETCH_ITEM_CHARS = 280      # ~70 tokens each, so the injected block stays near 350 tokens
PREFETCH_TOTAL_CHARS = 1200
PROFILE_MAX_ITEMS = 20         # the server's GET /memories returns at most 20 rows

# Same cap and boundary rule as the official plugin: extraction sees whole sentences.
_SYNC_MSG_MAX_CHARS = 450
_SYNC_SENTENCE_ENDS = ("。", "！", "？", ".", "!", "?")

# Transport envelopes and acknowledgements are session history, not facts.
_ENVELOPE_PREFIXES = (
    "[ASYNC DELEGATION BATCH COMPLETE", "[IMPORTANT: Background process",
    "[IMPORTANT: You are running as a scheduled cron job.",
    "[Session was just handed off from CLI",
)

_SEARCH_TIMEOUT = httpx.Timeout(30.0)
_CAPTURE_TIMEOUT = httpx.Timeout(120.0, connect=30.0)  # server-side extraction + supersede judge


def _truncate_for_sync(text: str, max_len: int = _SYNC_MSG_MAX_CHARS) -> str:
    """Cap at the last sentence boundary inside ``max_len`` (hard cut if none past the first third)."""
    text = text or ""
    if len(text) <= max_len:
        return text
    window = text[:max_len]
    cut = max(window.rfind(sep) for sep in _SYNC_SENTENCE_ENDS)
    return text[:cut + 1] if cut > max_len // 3 else text[:max_len]


def _flag(value, *, default: bool) -> bool:
    """A config switch written as a bool or as a string ("false", "off", "0", "no")."""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("false", "off", "0", "no")


def _load_config() -> dict:
    """Profile-scoped secrets and env (``get_secret``) as defaults; ``mem0.json`` overrides."""
    config = {
        "host": get_secret("MEM0_HOST", "") or "",
        "user_id": get_secret("MEM0_USER_ID", "") or "",
        "agent_id": get_secret("MEM0_AGENT_ID", "") or "",
    }
    file_cfg = read_json_or_empty(get_hermes_home() / "mem0.json")
    if file_cfg.get("base_url") and not file_cfg.get("host"):
        file_cfg["host"] = file_cfg["base_url"]
    config.update({k: v for k, v in file_cfg.items() if v is not None and v != ""})
    if not config.get("api_key"):
        config["api_key"] = get_secret("MEM0_API_KEY", "") or ""
    return config


# -- row helpers -------------------------------------------------------------------------------

def _when(row: dict) -> Optional[datetime]:
    raw = row.get("created_at") or row.get("updated_at")
    if not isinstance(raw, str):
        return None
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _recorded(row: dict) -> str:
    """The day the row was recorded (not when the fact became true), e.g. '2026-07-02'."""
    when = _when(row)
    return when.date().isoformat() if when else ""


def _age_days(row: dict, now: Optional[datetime] = None) -> Optional[float]:
    """Age in days from updated_at/created_at, for ranking only."""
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
    """rank = score * exp(-age / half_life). Never zero, so nothing is hidden by age."""
    if age_days is None or half_life_days <= 0:
        return score
    return score * math.exp(-age_days / half_life_days)


def _row_agent(row: dict) -> Optional[str]:
    agent = row.get("agent_id")
    if not agent and isinstance(row.get("metadata"), dict):
        agent = row["metadata"].get("agent_id")
    return agent or None


def _is_superseded(row: dict) -> bool:
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    return bool(row.get("superseded") or row.get("superseded_by") or meta.get("superseded_by"))


def _labelled(row: dict) -> str:
    """Memory text with its recorded date and writer, e.g. '[recorded 2026-07-02 · poke] ...'."""
    parts = [f"recorded {_recorded(row)}" if _recorded(row) else "", _row_agent(row) or ""]
    tag = " · ".join(p for p in parts if p)
    return f"[{tag}] {row.get('memory', '')}" if tag else row.get("memory", "")


def _prefetch_lines(results: list) -> list:
    """At most 5 labelled, truncated current memories, about 1200 characters in total."""
    lines, used = [], 0
    for row in results:
        if not row.get("memory") or _is_superseded(row):
            continue
        line = _labelled(row)
        if len(line) > PREFETCH_ITEM_CHARS:
            line = line[:PREFETCH_ITEM_CHARS].rstrip() + "..."
        if lines and used + len(line) > PREFETCH_TOTAL_CHARS:
            break
        lines.append(f"- {line}")
        used += len(line)
        if len(lines) >= PREFETCH_MAX_ITEMS:
            break
    return lines


def _prefetch_block(results: list) -> str:
    return "\n".join(_prefetch_lines(results))


def _search_item(row: dict) -> dict:
    item = {"id": row.get("id"), "memory": row.get("memory", ""), "score": row.get("score", 0)}
    if row.get("created_at"):
        item["created_at"] = row["created_at"]
        item["recorded"] = _recorded(row)
    agent = _row_agent(row)
    if agent:
        item["agent_id"] = agent
    if _is_superseded(row):
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        item["superseded"] = True
        item["superseded_by"] = meta.get("superseded_by") or row.get("superseded_by")
    return item


def _status(exc: Exception) -> Optional[int]:
    return exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None


def _retryable(exc: Exception) -> bool:
    """5xx, timeouts and connection errors; 409 (the same key still running) and 429 too."""
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return True
    status = _status(exc)
    return status is not None and (status >= 500 or status in (409, 429))


def _norm(text: str) -> str:
    return " ".join((text or "").split())


class Mem0GokuMemoryProvider(MemoryProvider):
    """Self-hosted mem0 over raw HTTP, shared by all of the owner's Bots."""

    def __init__(self):
        self._config: dict = {}
        self._http: Optional[httpx.Client] = None
        self._transport = None  # tests inject an httpx.MockTransport
        self._api_key = ""
        self._host = ""
        self._user_id = _DEFAULT_USER_ID
        self._agent_id = _DEFAULT_AGENT_ID
        self._auto_recall = True
        self._agent_context = "primary"
        self._channel = "cli"
        self._sync_max_chars = _SYNC_MSG_MAX_CHARS
        self._queue: Optional[RetryQueue] = None

        self._consecutive_failures = 0
        self._breaker_open_until = 0.0
        self._breaker_lock = threading.Lock()

        self._prefetch_lock = threading.Lock()
        self._prefetch_query = ""
        self._prefetch_result = ""
        self._prefetch_count = 0
        self._prefetch_done = False
        self._prefetch_thread: Optional[threading.Thread] = None
        self._last_recall: Optional[RecallStatus] = None

        self._sync_lock = threading.Lock()
        self._sync_thread: Optional[threading.Thread] = None
        self._side_threads: list = []

    # -- identity and config --------------------------------------------------------------------

    @property
    def name(self) -> str:
        return "mem0-goku"

    def is_available(self) -> bool:
        cfg = _load_config()
        return bool(cfg.get("api_key") and cfg.get("host"))

    def save_config(self, values: dict, hermes_home: str) -> None:
        config_path = Path(hermes_home) / "mem0.json"
        atomic_json_write(config_path, {**read_json_or_empty(config_path), **values}, mode=0o600)

    def get_config_schema(self):
        return [
            {"key": "api_key", "description": "mem0 server API key", "secret": True,
             "required": True, "env_var": "MEM0_API_KEY"},
            {"key": "host", "description": "Self-hosted mem0 server URL", "required": True, "env_var": "MEM0_HOST"},
            {"key": "user_id", "description": "User identifier (the same for all of the owner's Bots)",
             "default": _DEFAULT_USER_ID},
            {"key": "agent_id", "description": "This Bot's own id; every write is tagged with it",
             "default": _DEFAULT_AGENT_ID},
            {"key": "sync_max_chars", "description": "Cap per synced message", "default": str(_SYNC_MSG_MAX_CHARS)},
            {"key": "auto_recall", "description": "Inject the nearest memories into every message (off: the model "
             "recalls with mem0_search only when it needs to)", "default": "true"},
        ]

    def initialize(self, session_id: str, **kwargs) -> None:
        self._config = cfg = _load_config()
        self._api_key = cfg.get("api_key", "")
        self._host = (cfg.get("host") or "").rstrip("/")
        # An explicitly configured principal is canonical across gateways; the gateway's own
        # sender id is only a fallback.
        configured = cfg.get("user_id")
        self._user_id = (None if configured == _DEFAULT_USER_ID else configured) or kwargs.get("user_id") or _DEFAULT_USER_ID
        self._agent_id = cfg.get("agent_id") or _DEFAULT_AGENT_ID
        context = kwargs.get("agent_context")
        self._agent_context = context if isinstance(context, str) and context.strip() else "primary"
        self._channel = kwargs.get("platform") or "cli"
        try:
            self._sync_max_chars = int(cfg.get("sync_max_chars") or _SYNC_MSG_MAX_CHARS)
        except (TypeError, ValueError):
            self._sync_max_chars = _SYNC_MSG_MAX_CHARS
        self._auto_recall = _flag(cfg.get("auto_recall"), default=True)
        home = Path(kwargs.get("hermes_home") or get_hermes_home())
        profile = profile_name_for_home(home) or "default"
        self._queue = RetryQueue(get_default_hermes_root(home=home) / "mem0-goku" / f"retry-{profile}.jsonl")
        self._reset_breaker()

    def _writes_enabled(self) -> bool:
        """Automatic writes only from a primary agent: never cron, flush or subagent runs."""
        return self._agent_context == "primary"

    def system_prompt_block(self) -> str:
        recall = (
            "Memories relevant to each message are injected automatically, each labelled with the date it was "
            "recorded and the Bot that wrote it. That sample is short and can be off-topic: "
            if self._auto_recall else
            "Nothing is injected automatically; mem0_search results are labelled with the date each memory was "
            "recorded and the Bot that wrote it. ")
        return (
            "# Mem0 Memory\n"
            f"Active. User: {self._user_id}. This Bot: {self._agent_id}. Memory is shared by all of the owner's Bots.\n"
            + recall +
            "A recorded date is when it was written down, not proof it is still true; when a newer memory "
            "contradicts an older one, the newer one wins. "
            "Before answering anything about the owner's history, preferences, people, projects or past decisions, "
            "call mem0_search (all Bots). Store a durable new fact with mem0_conclude. When a memory is wrong or out "
            "of date, fix it with mem0_update or remove it with mem0_delete, using the id from mem0_search; that "
            "works on any Bot's memory."
        )

    # -- breaker -------------------------------------------------------------------------------

    def _is_breaker_open(self) -> bool:
        with self._breaker_lock:
            if self._consecutive_failures >= _BREAKER_THRESHOLD and time.monotonic() < self._breaker_open_until:
                return True
            if self._consecutive_failures >= _BREAKER_THRESHOLD:
                self._consecutive_failures = 0
            return False

    def _record_success(self) -> None:
        with self._breaker_lock:
            self._consecutive_failures = 0

    def _record_failure(self) -> None:
        with self._breaker_lock:
            self._consecutive_failures = count = self._consecutive_failures + 1
            if count >= _BREAKER_THRESHOLD:
                self._breaker_open_until = time.monotonic() + _BREAKER_COOLDOWN_SECS
        if count == _BREAKER_THRESHOLD:
            logger.warning("mem0-goku breaker tripped after %d failures, pausing %ds", count, _BREAKER_COOLDOWN_SECS)

    def _reset_breaker(self) -> None:
        with self._breaker_lock:
            self._consecutive_failures = 0
            self._breaker_open_until = 0.0

    # -- HTTP ----------------------------------------------------------------------------------

    def _http_client(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(
                base_url=self._host,
                headers={"Content-Type": "application/json", "X-API-Key": self._api_key},
                timeout=_SEARCH_TIMEOUT,
                transport=self._transport or httpx.HTTPTransport(retries=2),
            )
        return self._http

    def _request(self, method: str, path: str, *, json_body: Any = None, params: Optional[dict] = None,
                 headers: Optional[dict] = None, timeout: Any = None) -> Any:
        kwargs: dict = {}
        if json_body is not None:
            kwargs["json"] = json_body
        if params:
            kwargs["params"] = params
        if headers:
            kwargs["headers"] = headers
        if timeout is not None:
            kwargs["timeout"] = timeout
        resp = self._http_client().request(method, path, **kwargs)
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    def _actor_headers(self) -> dict:
        return {"X-Mem0-Actor": self._agent_id}

    # -- API calls -----------------------------------------------------------------------------

    def _call_agent_id(self, agent_id: Optional[str]) -> Optional[str]:
        """Explicit per-call partition, or None for the whole user (the default)."""
        if isinstance(agent_id, str) and agent_id.strip():
            return agent_id.strip()
        return None

    def _half_life_days(self) -> float:
        raw = (self._config or {}).get("half_life_days")
        try:
            return float(raw) if raw is not None else DEFAULT_HALF_LIFE_DAYS
        except (TypeError, ValueError):
            return DEFAULT_HALF_LIFE_DAYS

    def _rerank_recent(self, results: list, own_boost: bool = True) -> list:
        """Order by relevance * exp(-age/half_life) (+ a small own-Bot boost). Hides nothing."""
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

    def _search(self, query: str, top_k: int = 10, agent_id: Optional[str] = None,
                include_superseded: bool = False) -> list:
        resolved = self._call_agent_id(agent_id)
        filters: dict = {"user_id": self._user_id}
        if resolved:
            filters["agent_id"] = resolved
        # rerank is not sent: the self-hosted server has no reranker (it was silently dropped).
        payload: dict = {"query": query, "filters": filters, "top_k": top_k}
        if include_superseded:
            payload["include_superseded"] = True
        data = self._request("POST", "/search", json_body=payload)
        results = data.get("results", []) if isinstance(data, dict) else data or []
        if not include_superseded:
            results = [r for r in results if not _is_superseded(r)]  # an older server ignores the flag
        return self._rerank_recent(results, own_boost=not resolved)

    def _get_all(self, agent_id: Optional[str] = None) -> list:
        params: dict = {"user_id": self._user_id}
        resolved = self._call_agent_id(agent_id)
        if resolved:
            params["agent_id"] = resolved
        data = self._request("GET", "/memories", params=params)
        return data if isinstance(data, list) else data.get("results", [])

    def _add_op(self, messages: list, *, infer: bool, metadata: Optional[dict] = None,
                key: Optional[str] = None) -> dict:
        """A replayable POST /memories (what the retry queue stores)."""
        body = {"messages": messages, "user_id": self._user_id, "agent_id": self._agent_id, "infer": bool(infer)}
        meta = {"channel": self._channel, **(metadata or {})}
        body["metadata"] = meta
        return {"kind": "http", "method": "POST", "path": "/memories", "json": body,
                "headers": {"Idempotency-Key": key or f"mem0-goku-{uuid.uuid4().hex}"}}

    def _send_op(self, op: dict) -> Any:
        if op.get("kind") == "mirror":
            return self._apply_mirror(op)
        timeout = _CAPTURE_TIMEOUT if op.get("path") == "/memories" else None
        return self._request(op["method"], op["path"], json_body=op.get("json"),
                             headers=op.get("headers"), timeout=timeout)

    def _add(self, messages: list, infer: bool = True, metadata: Optional[dict] = None) -> Any:
        return self._send_op(self._add_op(messages, infer=infer, metadata=metadata))

    def _owned_row(self, memory_id: str) -> dict:
        """The row, if it belongs to this user (any Bot). Raises LookupError / PermissionError."""
        try:
            uuid.UUID(memory_id)
        except ValueError:
            # Row ids are UUIDs; an older server answers anything else with a 5xx, which would
            # count toward the breaker. A made-up id is simply not found.
            raise LookupError(memory_id) from None
        try:
            row = self._request("GET", f"/memories/{memory_id}")
        except httpx.HTTPStatusError as e:
            if _status(e) in (404, 422):
                raise LookupError(memory_id) from e
            raise
        if not row:
            raise LookupError(memory_id)
        owner = row.get("user_id") if isinstance(row, dict) else None
        if owner and owner != self._user_id:
            raise PermissionError(f"Memory {memory_id} belongs to another user.")
        return row

    # -- background writes and the retry queue -------------------------------------------------

    def _deliver(self, op: dict) -> str:
        """Send one queued or fresh write: OK, RETRY (queue it) or DROP (a request error)."""
        try:
            self._send_op(op)
        except Exception as e:
            if _retryable(e):
                self._record_failure()
                return RETRY
            logger.warning("mem0-goku: memory write refused (%s), not retried", _status(e) or type(e).__name__)
            return DROP
        self._record_success()
        return OK

    def _track(self, thread: threading.Thread, op: Optional[dict]) -> None:
        with self._sync_lock:
            self._side_threads = [(t, o) for t, o in self._side_threads if t.is_alive()] + [(thread, op)]

    def _write_in_background(self, op: dict, name: str) -> threading.Thread:
        """Send ``op`` off the turn's thread; queue it on a retryable failure; then drain a little."""
        queue = self._queue

        def _run():
            if self._is_breaker_open():
                if queue is not None:
                    queue.push(op)
                return
            outcome = self._deliver(op)
            if outcome == RETRY and queue is not None:
                queue.push(op)
            elif outcome == OK and queue is not None and queue.has_due():
                queue.drain(self._deliver, budget=5)

        thread = spawn_context_thread(_run, name=name)
        thread.start()  # started before it is tracked, so shutdown never joins an unstarted thread
        self._track(thread, op)
        return thread

    def _drain_queue_soon(self) -> None:
        queue = self._queue
        if queue is None or self._is_breaker_open() or not queue.has_due():
            return
        thread = spawn_context_thread(lambda: queue.drain(self._deliver, budget=5), name="mem0-retry")
        thread.start()
        self._track(thread, None)

    # -- recall --------------------------------------------------------------------------------

    def on_turn_start(self, turn_number: int, message: str, **kwargs) -> None:
        self._start_prefetch(message)
        if self._writes_enabled():
            self._drain_queue_soon()

    def _start_prefetch(self, query: str) -> None:
        if not self._auto_recall or not query or is_trivial_prompt(query) or not self._host or self._is_breaker_open():
            return

        def _run():
            lines: list = []
            try:
                lines = _prefetch_lines(self._search(query, top_k=PREFETCH_MAX_ITEMS * 2))
                self._record_success()
            except Exception as e:
                self._record_failure()
                logger.debug("mem0-goku prefetch failed: %s", type(e).__name__)
            body = "## Mem0 Memory\n" + "\n".join(lines) if lines else ""
            with self._prefetch_lock:
                if self._prefetch_query == query:
                    self._prefetch_result, self._prefetch_count, self._prefetch_done = body, len(lines), True

        with self._prefetch_lock:
            running = self._prefetch_thread is not None and self._prefetch_thread.is_alive()
            if self._prefetch_query == query and (self._prefetch_done or running):
                return
            self._prefetch_query, self._prefetch_result, self._prefetch_count, self._prefetch_done = query, "", 0, False
            self._prefetch_thread = spawn_context_thread(_run, name="mem0-prefetch")
            self._prefetch_thread.start()

    def _consume_prefetch(self, query: str) -> Optional[str]:
        with self._prefetch_lock:
            if self._prefetch_query != query or not self._prefetch_done:
                return None
            result, count = self._prefetch_result, self._prefetch_count
            self._prefetch_result, self._prefetch_count, self._prefetch_done = "", 0, False
        self._last_recall = RecallStatus(provider_label="mem0", count=count) if result else None
        return result

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        """Recall for the CURRENT message, waiting up to 3 s; mem0_search is the backstop."""
        self._last_recall = None
        if not self._auto_recall:
            return ""
        cached = self._consume_prefetch(query)
        if cached is not None:
            return cached
        self._start_prefetch(query)
        with self._prefetch_lock:
            thread = self._prefetch_thread if self._prefetch_query == query else None
        if thread:
            thread.join(timeout=_PREFETCH_WAIT_SECS)
        return self._consume_prefetch(query) or ""

    def recall_status(self) -> Optional[RecallStatus]:
        return self._last_recall

    # -- capture -------------------------------------------------------------------------------

    def sync_turn(self, user_content: str, assistant_content: str, *, session_id: str = "",
                  messages: Optional[list] = None, turn_author: Optional[dict] = None, **kwargs) -> None:
        if not self._writes_enabled() or not self._host:
            return
        text = (user_content or "").strip()
        if is_trivial_prompt(text) or text.startswith(_ENVELOPE_PREFIXES):
            return
        op = self._add_op([
            {"role": "user", "content": _truncate_for_sync(user_content, self._sync_max_chars)},
            {"role": "assistant", "content": _truncate_for_sync(assistant_content or "", self._sync_max_chars)},
        ], infer=True)
        with self._sync_lock:
            previous = self._sync_thread
        if previous is not None and previous.is_alive():
            previous.join(timeout=5.0)
            if previous.is_alive() and self._queue is not None:
                self._queue.push(op)  # the last sync is still running; send this one later
                return
        thread = self._write_in_background(op, "mem0-sync")
        with self._sync_lock:
            self._sync_thread = thread

    # -- built-in memory mirror ----------------------------------------------------------------

    def on_memory_write(self, action: str, target: str, content: str, metadata: Optional[dict] = None) -> None:
        """Mirror a USER.md / MEMORY.md write. Never raises, never blocks the turn."""
        try:
            if not self._writes_enabled() or not self._host or action not in ("add", "replace", "remove"):
                return
            meta = metadata or {}
            previous = meta.get("previous_content") or (meta.get("old_text") if action == "remove" else None)
            op = {"kind": "mirror", "action": action, "target": str(target or "memory"),
                  "content": content or "", "previous": previous or "",
                  "key": "mem0-goku-mirror-" + hashlib.sha256(
                      f"{self._agent_id}|{action}|{target}|{previous}|{content}".encode()).hexdigest()[:32]}
            self._write_in_background(op, "mem0-mirror")
        except Exception as e:
            logger.warning("mem0-goku: memory mirror skipped: %s", type(e).__name__)

    def _find_exact(self, text: str) -> Optional[dict]:
        """The user's row whose text is exactly ``text`` (whitespace-normalised), if any."""
        wanted = _norm(text)
        if not wanted:
            return None
        for row in self._search(text, top_k=5, include_superseded=True):
            if _norm(row.get("memory", "")) == wanted:
                return row
        return None

    def _apply_mirror(self, op: dict) -> Any:
        action, content, previous = op["action"], op.get("content", ""), op.get("previous", "")
        meta = {"source": "hermes-builtin-memory", "target": op.get("target", "memory")}
        if action == "add" or (action == "replace" and not previous):
            if not content.strip():
                return {}
            add = self._add_op([{"role": "user", "content": content}], infer=False, metadata=meta, key=op.get("key"))
            return self._send_op(add)
        existing = self._find_exact(previous or content)
        if action == "remove":
            if existing is None:
                return {}  # nothing mirrored for that entry; never delete a merely similar row
            return self._request("DELETE", f"/memories/{existing['id']}", headers=self._actor_headers())
        if existing is not None:  # replace
            return self._request("PUT", f"/memories/{existing['id']}", json_body={"text": content},
                                 headers=self._actor_headers())
        add = self._add_op([{"role": "user", "content": content}], infer=False, metadata=meta, key=op.get("key"))
        return self._send_op(add)

    # -- tools ---------------------------------------------------------------------------------

    def get_tool_schemas(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "mem0_profile",
                "description": (
                    "Up to 20 stored memories about the user, newest first, from all Bots unless agent_id is "
                    "set. Each has its id, recorded date and writer. Superseded memories are left out."
                ),
                "parameters": {"type": "object", "properties": {
                    "agent_id": {"type": "string", "description": "Only this Bot's memories. Omit for all."},
                }, "required": []},
            },
            {
                "name": "mem0_search",
                "description": (
                    "Search the user's memories by meaning (all Bots). Each result has its id, the date it was "
                    "recorded (created_at, recorded) and the Bot that wrote it (agent_id). Use the id with "
                    "mem0_update or mem0_delete. Run several searches for multi-part questions."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "What to search for."},
                        "top_k": {"type": "integer", "description": "Max results (default: 10, max: 50)."},
                        "agent_id": {"type": "string",
                                     "description": "Only memories written by this Bot. Omit to search ALL Bots (default)."},
                        "include_superseded": {"type": "boolean",
                                               "description": "Also return memories a newer one replaced, flagged superseded (default: false)."},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "mem0_conclude",
                "description": (
                    "Store a durable fact about the user, verbatim (no LLM extraction). A fact that replaces an "
                    "older one (moved, changed job, new number) is enough on its own: the older memory is marked "
                    "superseded by the server."
                ),
                "parameters": {"type": "object", "properties": {
                    "conclusion": {"type": "string", "description": "The fact to store."},
                }, "required": ["conclusion"]},
            },
            {
                "name": "mem0_update",
                "description": (
                    "Replace the text of a memory by its id (from mem0_search). Works on any Bot's memory. Use "
                    "when a stored fact is wrong or out of date; the change is recorded under this Bot."
                ),
                "parameters": {"type": "object", "properties": {
                    "memory_id": {"type": "string", "description": "Memory id to update."},
                    "text": {"type": "string", "description": "The corrected memory text."},
                }, "required": ["memory_id", "text"]},
            },
            {
                "name": "mem0_delete",
                "description": (
                    "Delete a memory by its id (from mem0_search). Works on any Bot's memory. Use when a memory "
                    "is obsolete, duplicated or wrong; prefer mem0_update when the fact only changed. Recorded "
                    "under this Bot."
                ),
                "parameters": {"type": "object", "properties": {
                    "memory_id": {"type": "string", "description": "Memory id to delete."},
                }, "required": ["memory_id"]},
            },
        ]

    def handle_tool_call(self, tool_name: str, args: dict, **kwargs) -> str:
        from tools.registry import tool_error

        if not isinstance(args, dict):
            return tool_error("Tool arguments must be an object")
        if self._is_breaker_open():
            return json.dumps({"error": "mem0 temporarily unavailable (consecutive failures). Will retry automatically."})
        handlers = {
            "mem0_profile": self._tool_profile, "mem0_search": self._tool_search,
            "mem0_conclude": self._tool_conclude, "mem0_update": self._tool_update, "mem0_delete": self._tool_delete,
        }
        handler = handlers.get(tool_name)
        if handler is None:
            return tool_error(f"Unknown tool: {tool_name}")
        try:
            result = handler(args)
        except ValueError as e:
            return tool_error(str(e))
        except LookupError:
            return tool_error(f"Memory not found: {args.get('memory_id')}")
        except PermissionError as e:
            return tool_error(str(e))
        except Exception as e:
            if _retryable(e):
                self._record_failure()
            return tool_error(f"{tool_name} failed: {_status(e) or type(e).__name__}")
        self._record_success()
        return result

    def _tool_profile(self, args: dict) -> str:
        requested = args.get("agent_id")
        rows = [r for r in self._get_all(requested if isinstance(requested, str) else None)
                if r.get("memory") and not _is_superseded(r)]
        if not rows:
            return json.dumps({"result": "No memories stored yet."})
        rows.sort(key=lambda r: _when(r) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        items = [_search_item(r) for r in rows[:PROFILE_MAX_ITEMS]]
        for item in items:
            item.pop("score", None)
        return json.dumps({"results": items, "count": len(items)})

    def _tool_search(self, args: dict) -> str:
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            raise ValueError("Missing required parameter: query")
        try:
            top_k = max(1, min(int(args.get("top_k", 10)), 50))
        except (TypeError, ValueError):
            raise ValueError("top_k must be an integer")
        requested = args.get("agent_id")
        resolved = self._call_agent_id(requested if isinstance(requested, str) else None)
        include = args.get("include_superseded") in (True, "true", "True", 1)
        results = self._search(query, top_k=top_k, agent_id=resolved, include_superseded=include)
        scope = resolved or "all"
        if not results:
            return json.dumps({"result": "No relevant memories found.", "scope": scope, "count": 0})
        items = [_search_item(r) for r in results]
        return json.dumps({"results": items, "count": len(items), "scope": scope})

    def _tool_conclude(self, args: dict) -> str:
        conclusion = args.get("conclusion")
        if not isinstance(conclusion, str) or not conclusion.strip():
            raise ValueError("Missing required parameter: conclusion")
        data = self._add([{"role": "user", "content": conclusion}], infer=False, metadata={"source": "mem0_conclude"})
        rows = data.get("results", []) if isinstance(data, dict) else []
        out: dict = {"result": "Fact stored.", "ids": [r.get("id") for r in rows if r.get("id")]}
        superseded = [i for r in rows for i in (r.get("supersedes") or [])]
        if superseded:
            out["superseded"] = superseded
        return json.dumps(out)

    def _tool_update(self, args: dict) -> str:
        memory_id, text = args.get("memory_id"), args.get("text")
        if not isinstance(memory_id, str) or not memory_id.strip():
            raise ValueError("Missing required parameter: memory_id")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Missing required parameter: text")
        row = self._owned_row(memory_id.strip())
        self._request("PUT", f"/memories/{memory_id.strip()}", json_body={"text": text}, headers=self._actor_headers())
        return json.dumps({"result": "Memory updated.", "id": memory_id.strip(), "written_by": _row_agent(row),
                           "updated_by": self._agent_id})

    def _tool_delete(self, args: dict) -> str:
        memory_id = args.get("memory_id")
        if not isinstance(memory_id, str) or not memory_id.strip():
            raise ValueError("Missing required parameter: memory_id")
        row = self._owned_row(memory_id.strip())
        self._request("DELETE", f"/memories/{memory_id.strip()}", headers=self._actor_headers())
        return json.dumps({"result": "Memory deleted.", "id": memory_id.strip(), "written_by": _row_agent(row),
                           "deleted_by": self._agent_id})

    # -- lifecycle -----------------------------------------------------------------------------

    def shutdown(self) -> None:
        if self._prefetch_thread is not None and self._prefetch_thread.is_alive():
            self._prefetch_thread.join(timeout=_PREFETCH_WAIT_SECS)
        with self._sync_lock:
            pending = list(self._side_threads)
        deadline = time.monotonic() + _SHUTDOWN_JOIN_SECS
        for thread, op in pending:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
            if thread.is_alive() and op is not None and self._queue is not None:
                # Still sending: queue it with the same Idempotency-Key, so a write that does land
                # is replayed by the server, not stored twice.
                self._queue.push(op)
        if self._http is not None:
            self._http.close()
            self._http = None


def register(ctx) -> None:
    ctx.register_memory_provider(Mem0GokuMemoryProvider())
