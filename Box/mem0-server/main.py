import asyncio
import json
import logging
import os
import re
import time
import uuid
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, model_validator
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from sqlalchemy import func, select

from auth import ADMIN_API_KEY, AUTH_DISABLED, JWT_SECRET, verify_auth
from errors import (
    UpstreamError,
    install_request_id_logging,
    new_request_id,
    request_id_var,
    upstream_error,
    upstream_error_handler,
)
from rate_limit import limiter
from db import SessionLocal
from models import RequestLog, User
import telemetry
from routers import auth as auth_router
from routers import api_keys as api_keys_router
from routers import entities as entities_router
from routers import requests as requests_router
from schemas import MessageResponse
import supersede
from idempotency import KEY_RE as _IDEMPOTENCY_KEY_RE, IdempotencyStore, request_hash, stored_result
from server_state import get_current_config, get_memory_instance, initialize_state, set_session_factory, update_config

load_dotenv()

install_request_id_logging()
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - [%(request_id)s] %(message)s")

MIN_KEY_LENGTH = 16
SENSITIVE_CONFIG_KEYS = {
    "admin_api_key",
    "api_key",
    "authorization",
    "jwt_secret",
    "password",
    "password_hash",
    "secret",
    "token",
}
SKIPPED_REQUEST_LOG_PATHS = {"/api/health", "/docs", "/redoc", "/openapi.json"}
SKIPPED_REQUEST_LOG_PREFIXES = ("/requests",)

BUNDLED_LLM_PROVIDERS = ("openai", "anthropic", "gemini", "groq")
BUNDLED_EMBEDDER_PROVIDERS = ("openai", "gemini", "huggingface")
_AGENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _warn_if_unconfigured() -> None:
    """Pre-auth deployments upgrading into this build will 401 everywhere until
    an admin key or admin user exists. Surface the fix before the support tickets."""
    try:
        with SessionLocal() as session:
            if session.scalar(select(func.count(User.id))) > 0:
                return
    except Exception:
        return

    logging.warning(
        "\n%s\n"
        "  Auth is enabled by default and this server has no admin configured.\n"
        "  Protected endpoints will return 401 until you either:\n"
        "    1. Set ADMIN_API_KEY=<long-random-value>  (fastest, no client changes)\n"
        "    2. Register an admin at http://<host>:3000/setup\n"
        "    3. Set AUTH_DISABLED=true                 (local development only)\n"
        "  Docs: https://docs.mem0.ai/open-source/features/rest-api#authentication\n"
        "%s",
        "=" * 72,
        "=" * 72,
    )


if not AUTH_DISABLED and not JWT_SECRET:
    raise RuntimeError(
        "JWT_SECRET is required. Set it in .env (generate with `openssl rand -base64 48`) "
        "or set AUTH_DISABLED=true for local development only."
    )

if AUTH_DISABLED:
    logging.warning("AUTH_DISABLED is enabled. Protected endpoints are open for local development only.")
elif ADMIN_API_KEY and len(ADMIN_API_KEY) < MIN_KEY_LENGTH:
    logging.warning(
        "ADMIN_API_KEY is shorter than %d characters - consider using a longer key for production.",
        MIN_KEY_LENGTH,
    )
elif not ADMIN_API_KEY:
    _warn_if_unconfigured()

telemetry.log_status()

POSTGRES_HOST = os.environ.get("POSTGRES_HOST", "postgres")
POSTGRES_PORT = os.environ.get("POSTGRES_PORT", "5432")
POSTGRES_DB = os.environ.get("POSTGRES_DB", "postgres")
POSTGRES_USER = os.environ.get("POSTGRES_USER", "postgres")
POSTGRES_PASSWORD = os.environ.get("POSTGRES_PASSWORD", "postgres")
POSTGRES_COLLECTION_NAME = os.environ.get("POSTGRES_COLLECTION_NAME", "memories")

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY")
HISTORY_DB_PATH = os.environ.get("HISTORY_DB_PATH", "/app/history/history.db")

# Provider selection (extend BUNDLED_*_PROVIDERS above when adding new ones)
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "openai")
EMBEDDER_PROVIDER = os.environ.get("EMBEDDER_PROVIDER", "openai")
DEFAULT_LLM_MODEL = os.environ.get("MEM0_DEFAULT_LLM_MODEL", "gpt-4.1-nano-2025-04-14")
DEFAULT_EMBEDDER_MODEL = os.environ.get("MEM0_DEFAULT_EMBEDDER_MODEL", "text-embedding-3-small")
# Optional (WP-M2, 2026-10-17): extra SentenceTransformer kwargs as JSON and a fixed vector size.
# Unset means the previous behaviour exactly.
EMBEDDER_MODEL_KWARGS = json.loads(os.environ.get("MEM0_EMBEDDER_MODEL_KWARGS") or "{}")
EMBEDDING_DIMS = int(os.environ["MEM0_EMBEDDING_DIMS"]) if os.environ.get("MEM0_EMBEDDING_DIMS") else None

# Build LLM config based on provider
_llm_configs = {
    "openai": {"api_key": OPENAI_API_KEY, "temperature": 0.2, "model": DEFAULT_LLM_MODEL},
    "anthropic": {"api_key": os.environ.get("ANTHROPIC_API_KEY"), "temperature": 0.2, "model": DEFAULT_LLM_MODEL},
    "gemini": {"api_key": os.environ.get("GOOGLE_API_KEY"), "temperature": 0.2, "model": DEFAULT_LLM_MODEL},
    "groq": {"api_key": GROQ_API_KEY, "temperature": 0.1, "model": DEFAULT_LLM_MODEL},
}

# Build embedder config based on provider
_embedder_configs = {
    "openai": {"api_key": OPENAI_API_KEY, "model": DEFAULT_EMBEDDER_MODEL},
    "gemini": {"api_key": os.environ.get("GOOGLE_API_KEY"), "model": DEFAULT_EMBEDDER_MODEL},
    "huggingface": {"model": DEFAULT_EMBEDDER_MODEL},
}
if EMBEDDER_MODEL_KWARGS:
    _embedder_configs["huggingface"]["model_kwargs"] = EMBEDDER_MODEL_KWARGS
if EMBEDDING_DIMS:
    _embedder_configs["huggingface"]["embedding_dims"] = EMBEDDING_DIMS

DEFAULT_CONFIG = {
    "version": "v1.1",
    "vector_store": {
        "provider": "pgvector",
        "config": {
            "host": POSTGRES_HOST,
            "port": int(POSTGRES_PORT),
            "dbname": POSTGRES_DB,
            "user": POSTGRES_USER,
            "password": POSTGRES_PASSWORD,
            "collection_name": POSTGRES_COLLECTION_NAME,
            **({"embedding_model_dims": EMBEDDING_DIMS} if EMBEDDING_DIMS else {}),
        },
    },
    "llm": {
        "provider": LLM_PROVIDER,
        "config": _llm_configs.get(LLM_PROVIDER, _llm_configs["openai"]),
    },
    "embedder": {
        "provider": EMBEDDER_PROVIDER,
        "config": _embedder_configs.get(EMBEDDER_PROVIDER, _embedder_configs["openai"]),
    },
    "history_db_path": HISTORY_DB_PATH,
}


set_session_factory(SessionLocal)
initialize_state(DEFAULT_CONFIG)


app = FastAPI(
    title="Mem0 REST APIs",
    description=(
        "A REST API for managing and searching memories for your AI Agents and Apps.\n\n"
        "## Authentication\n"
        "Supports Bearer JWT tokens, per-user API keys via `X-API-Key` header, "
        "or the legacy `ADMIN_API_KEY` environment variable. Set `AUTH_DISABLED=true` for local development only."
    ),
    version="1.0.0",
    redirect_slashes=False,
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_exception_handler(UpstreamError, upstream_error_handler)
DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "http://localhost:3000")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[DASHBOARD_URL],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router.router)
app.include_router(api_keys_router.router)
app.include_router(entities_router.router)
app.include_router(requests_router.router)


class Message(BaseModel):
    role: str = Field(..., description="Role of the message (user or assistant).")
    content: str = Field(..., description="Message content.")


class MemoryCreate(BaseModel):
    messages: List[Message] = Field(..., description="List of messages to store.")
    user_id: Optional[str] = None
    agent_id: Optional[str] = None
    run_id: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    infer: Optional[bool] = Field(None, description="Whether to extract facts from messages. Defaults to True.")
    memory_type: Optional[str] = Field(None, description="Type of memory to store (e.g. 'core').")
    prompt: Optional[str] = Field(None, description="Custom prompt to use for fact extraction.")

    @model_validator(mode="after")
    def validate_goku_agent_id(self):
        # Per-bot partition. Existing rows stay where they are.
        if self.user_id == "goku" and (not isinstance(self.agent_id, str) or not _AGENT_ID_RE.fullmatch(self.agent_id)):
            raise ValueError(
                "agent_id is required for user goku and must be that bot's own id "
                "(letters, numbers, underscore, hyphen)"
            )
        return self


class MemoryUpdate(BaseModel):
    text: str = Field(..., description="New content to update the memory with.")
    metadata: Optional[Dict[str, Any]] = Field(None, description="Metadata to update.")


class SupersedeMark(BaseModel):
    superseded_by: Optional[str] = Field(None, description="Id of the row that replaces this one, if any.")
    reason: Optional[str] = Field(None, description="Why the row is no longer current.")


class SearchRequest(BaseModel):
    query: str = Field(..., description="Search query.")
    user_id: Optional[str] = None
    run_id: Optional[str] = None
    agent_id: Optional[str] = None
    filters: Optional[Dict[str, Any]] = None
    top_k: Optional[int] = Field(None, description="Maximum number of results to return.")
    threshold: Optional[float] = Field(None, description="Minimum similarity score for results.")
    include_superseded: bool = Field(
        False, description="Also return rows a newer fact superseded (flagged, after current rows)."
    )


class GenerateInstructionsRequest(BaseModel):
    use_case: str = Field(..., description="Description of what the user will use Mem0 for.")


def _redact_config(value: Any, key: str | None = None) -> Any:
    if isinstance(value, dict):
        return {item_key: _redact_config(item_value, item_key) for item_key, item_value in value.items()}
    if isinstance(value, list):
        return [_redact_config(item_value, key) for item_value in value]
    if key is not None and key.lower() in SENSITIVE_CONFIG_KEYS:
        return "[redacted]" if value else value
    return value


def _validate_bundled_providers(config: Dict[str, Any]) -> None:
    llm = config.get("llm")
    if isinstance(llm, dict) and (provider := llm.get("provider")) and provider not in BUNDLED_LLM_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"LLM provider '{provider}' is not bundled in this image. "
                f"Bundled providers: {', '.join(BUNDLED_LLM_PROVIDERS)}. "
                "To use another provider, install its Python package, rebuild the container, "
                "and extend BUNDLED_LLM_PROVIDERS in server/main.py."
            ),
        )

    embedder = config.get("embedder")
    if (
        isinstance(embedder, dict)
        and (provider := embedder.get("provider"))
        and provider not in BUNDLED_EMBEDDER_PROVIDERS
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                f"Embedder provider '{provider}' is not bundled in this image. "
                f"Bundled providers: {', '.join(BUNDLED_EMBEDDER_PROVIDERS)}. "
                "To use another provider, install its Python package, rebuild the container, "
                "and extend BUNDLED_EMBEDDER_PROVIDERS in server/main.py."
            ),
        )


def _should_log_request(request: Request) -> bool:
    if request.method == "OPTIONS":
        return False
    path = request.url.path
    if path in SKIPPED_REQUEST_LOG_PATHS:
        return False
    return not path.startswith(SKIPPED_REQUEST_LOG_PREFIXES)


def _persist_request_log(method: str, path: str, status_code: int, latency_ms: float, auth_type: str) -> None:
    session = SessionLocal()

    try:
        session.add(
            RequestLog(
                method=method,
                path=path,
                status_code=status_code,
                latency_ms=latency_ms,
                auth_type=auth_type,
            )
        )
        session.commit()
    except Exception:
        session.rollback()
        logging.exception("Failed to persist request log")
    finally:
        session.close()


@app.middleware("http")
async def log_requests(request: Request, call_next):
    request.state.auth_type = getattr(request.state, "auth_type", "none")
    rid = new_request_id()
    token = request_id_var.set(rid)
    start = time.perf_counter()
    status_code = 500

    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = rid
        return response
    except Exception:
        status_code = 500
        raise
    finally:
        request_id_var.reset(token)
        if _should_log_request(request):
            asyncio.get_running_loop().run_in_executor(
                None,
                _persist_request_log,
                request.method,
                request.url.path,
                status_code,
                round((time.perf_counter() - start) * 1000, 2),
                getattr(request.state, "auth_type", "none"),
            )


@app.get("/configure", summary="Get current Mem0 configuration")
def get_config(_auth=Depends(verify_auth)):
    return _redact_config(get_current_config())


@app.get("/configure/providers", summary="List bundled LLM and embedder providers")
def list_bundled_providers(_auth=Depends(verify_auth)):
    return {"llm": list(BUNDLED_LLM_PROVIDERS), "embedder": list(BUNDLED_EMBEDDER_PROVIDERS)}


_idempotency = IdempotencyStore(SessionLocal)
_IDEMPOTENCY_HEADERS = {"Idempotent-Replayed": "true"}


def _validated_actor(actor: Optional[str]) -> Optional[str]:
    if actor is None:
        return None
    if not _AGENT_ID_RE.fullmatch(actor):
        raise HTTPException(status_code=422, detail="X-Mem0-Actor must be an agent id (letters, numbers, _ or -).")
    return actor


def _claim_idempotency_key(key: str, body: Dict[str, Any]):
    """The claim for this key, or None when the store is unreachable (the add then runs without it)."""
    if not _IDEMPOTENCY_KEY_RE.fullmatch(key):
        raise HTTPException(status_code=422, detail="Idempotency-Key must be 8-200 characters of A-Z a-z 0-9 . _ : -")
    try:
        return _idempotency.claim(key, request_hash(body))
    except Exception:
        logging.warning("Idempotency store unavailable; adding without it", exc_info=True)
        return None


def _release_idempotency_key(key: Optional[str]) -> None:
    if not key:
        return
    try:
        _idempotency.release(key)
    except Exception:
        logging.warning("Could not release an idempotency claim", exc_info=True)


@app.post("/memories", summary="Create memories")
def add_memory(
    memory_create: MemoryCreate,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    _auth=Depends(verify_auth),
):
    """Store new memories.

    With an ``Idempotency-Key`` header the add runs at most once per key for 24 hours: a repeat gets
    the first result's ids (header ``Idempotent-Replayed: true``), or 409 while the first is still
    running. An LLM error or unparseable extraction is a 5xx; "nothing worth remembering" is 200
    with an empty ``results``. After the add, rows the new facts replace are marked superseded.
    """
    payload = memory_create.model_dump()
    claimed_key = None
    if idempotency_key:
        claim = _claim_idempotency_key(idempotency_key, payload)
        if claim is not None:
            if claim.kind == "replay":
                return JSONResponse({**(claim.result or {}), "idempotent_replay": True}, headers=_IDEMPOTENCY_HEADERS)
            if claim.kind == "in_progress":
                return JSONResponse(
                    status_code=409,
                    content={"detail": "A request with this Idempotency-Key is still running.", "code": "idempotency_in_progress"},
                    headers={"Retry-After": "5"},
                )
            if claim.kind == "mismatch":
                return JSONResponse(
                    status_code=422,
                    content={"detail": "This Idempotency-Key was used for a different request.", "code": "idempotency_key_reused"},
                )
            claimed_key = idempotency_key
    try:
        messages = payload.pop("messages")
        entity_kwargs = {k: payload.pop(k) for k in ("user_id", "agent_id", "run_id") if payload.get(k) is not None}
        memory = get_memory_instance()
        result = memory.add(messages, **entity_kwargs, **payload)
    except Exception:
        _release_idempotency_key(claimed_key)
        raise upstream_error()
    result = supersede.after_add(
        memory, result, user_id=entity_kwargs.get("user_id"), actor=entity_kwargs.get("agent_id"),
    )
    if claimed_key:
        try:
            _idempotency.complete(claimed_key, stored_result(result))
        except Exception:
            logging.warning("Could not record an idempotency result", exc_info=True)
    return result


@app.get("/memories", summary="Get memories")
def get_all_memories(
    user_id: Optional[str] = None,
    run_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    _auth=Depends(verify_auth),
):
    """Retrieve stored memories. Lists all memories when no identifier is provided."""
    try:
        if not any([user_id, run_id, agent_id]):
            return _list_all_memories()
        filters = {
            k: v for k, v in {"user_id": user_id, "run_id": run_id, "agent_id": agent_id}.items() if v is not None
        }
        return get_memory_instance().get_all(filters=filters)
    except Exception:
        raise upstream_error()


@app.get("/memories/{memory_id}", summary="Get a memory")
def get_memory(memory_id: str, _auth=Depends(verify_auth)):
    """Retrieve a specific memory by ID."""
    _check_memory_id(memory_id)
    try:
        return get_memory_instance().get(memory_id)
    except Exception:
        raise upstream_error()


@app.post("/search", summary="Search memories")
def search_memories(search_req: SearchRequest, _auth=Depends(verify_auth)):
    """Search for memories based on a query."""
    try:
        payload = search_req.model_dump()
        filters = dict(payload.get("filters") or {})
        for key in ("user_id", "run_id", "agent_id"):
            value = payload.get(key)
            if value is not None:
                filters[key] = value
        params = {
            k: v
            for k, v in payload.items()
            if v is not None and k not in {"query", "user_id", "run_id", "agent_id", "filters", "include_superseded"}
        }
        if filters:
            params["filters"] = filters
        # Over-fetch so dropping superseded rows still leaves top_k current ones.
        top_k = search_req.top_k or 20
        params["top_k"] = min(top_k * 3 + 10, 200)
        result = get_memory_instance().search(query=search_req.query, **params)
        return supersede.filter_search(result, top_k=top_k, include_superseded=search_req.include_superseded)
    except Exception:
        raise upstream_error()


def _check_memory_id(memory_id: str) -> None:
    """Row ids are UUIDs (pgvector's id column is UUID). Anything else is answered 404 here, because
    Postgres would reject it with an error the route reports as a 5xx, and clients count 5xx toward
    their circuit breakers and retry queues."""
    try:
        uuid.UUID(memory_id)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=404, detail=f"Memory not found: {memory_id}")


def _require_row(memory, memory_id: str) -> None:
    _check_memory_id(memory_id)
    if memory.vector_store.get(vector_id=memory_id) is None:
        raise HTTPException(status_code=404, detail=f"Memory not found: {memory_id}")


@app.put("/memories/{memory_id}", summary="Update a memory")
def update_memory(
    memory_id: str,
    updated_memory: MemoryUpdate,
    actor: Optional[str] = Header(None, alias="X-Mem0-Actor"),
    _auth=Depends(verify_auth),
):
    """Update an existing memory. ``X-Mem0-Actor`` (the acting agent) is kept in metadata and history.
    A rewritten row is current again, so any supersede mark on it is cleared."""
    actor = _validated_actor(actor)
    try:
        memory = get_memory_instance()
        _require_row(memory, memory_id)
        return supersede.update_row(
            memory, memory_id, text=updated_memory.text, metadata=updated_memory.metadata, actor=actor
        )
    except HTTPException:
        raise
    except Exception:
        raise upstream_error()


@app.get("/memories/{memory_id}/history", summary="Get memory history")
def memory_history(memory_id: str, _auth=Depends(verify_auth)):
    """Retrieve memory history."""
    _check_memory_id(memory_id)
    try:
        return get_memory_instance().history(memory_id=memory_id)
    except Exception:
        raise upstream_error()


@app.delete("/memories/{memory_id}", summary="Delete a memory", response_model=MessageResponse)
def delete_memory(
    memory_id: str,
    actor: Optional[str] = Header(None, alias="X-Mem0-Actor"),
    _auth=Depends(verify_auth),
):
    """Delete a specific memory by ID. Rows it had superseded become current again.
    ``X-Mem0-Actor`` (the acting agent) is recorded in history."""
    actor = _validated_actor(actor)
    try:
        memory = get_memory_instance()
        _require_row(memory, memory_id)
        supersede.delete_row(memory, memory_id, actor=actor)
        return MessageResponse(message="Memory deleted successfully")
    except HTTPException:
        raise
    except Exception:
        raise upstream_error()


@app.post("/memories/{memory_id}/supersede", summary="Mark a memory superseded", response_model=MessageResponse)
def mark_superseded(
    memory_id: str,
    mark: SupersedeMark,
    actor: Optional[str] = Header(None, alias="X-Mem0-Actor"),
    _auth=Depends(verify_auth),
):
    """Mark a row as no longer current, without deleting it. Search then leaves it out."""
    actor = _validated_actor(actor)
    try:
        memory = get_memory_instance()
        _require_row(memory, memory_id)
        changed = supersede.mark(memory, memory_id, new_id=mark.superseded_by, reason=mark.reason or "marked by an agent", actor=actor)
        return MessageResponse(message="Memory marked superseded" if changed else "Memory was already superseded")
    except HTTPException:
        raise
    except Exception:
        raise upstream_error()


@app.delete("/memories/{memory_id}/supersede", summary="Clear a supersede mark", response_model=MessageResponse)
def clear_superseded(
    memory_id: str,
    actor: Optional[str] = Header(None, alias="X-Mem0-Actor"),
    _auth=Depends(verify_auth),
):
    """Make a superseded row current again (for a wrong supersede)."""
    actor = _validated_actor(actor)
    try:
        memory = get_memory_instance()
        _require_row(memory, memory_id)
        changed = supersede.clear(memory, memory_id, actor=actor)
        return MessageResponse(message="Supersede mark cleared" if changed else "Memory was not superseded")
    except HTTPException:
        raise
    except Exception:
        raise upstream_error()


@app.delete("/memories", summary="Delete all memories", response_model=MessageResponse)
def delete_all_memories(
    user_id: Optional[str] = None,
    run_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    _auth=Depends(verify_auth),
):
    """Delete all memories for a given identifier."""
    if not any([user_id, run_id, agent_id]):
        raise HTTPException(status_code=400, detail="At least one identifier is required.")
    try:
        params = {
            k: v for k, v in {"user_id": user_id, "run_id": run_id, "agent_id": agent_id}.items() if v is not None
        }
        get_memory_instance().delete_all(**params)
        return MessageResponse(message="All relevant memories deleted")
    except Exception:
        raise upstream_error()


@app.post("/reset", summary="Reset all memories")
def reset_memory(_auth=Depends(verify_auth)):
    """Completely reset stored memories."""
    try:
        get_memory_instance().reset()
        return {"message": "All memories reset"}
    except Exception:
        raise upstream_error()


@app.get("/", summary="Redirect to the OpenAPI documentation", include_in_schema=False)
def home():
    """Redirect to the OpenAPI documentation."""
    return RedirectResponse(url="/docs")
