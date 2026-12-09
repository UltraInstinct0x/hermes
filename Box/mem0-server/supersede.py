"""Newer facts surface over older ones: the supersede step after an add, and the search filter.

mem0 2.x only ever adds. Upstream's answer to contradictions is to capture the transition in the
extracted text, link the new row to the old one, and rank so the current fact surfaces. The links
are kept by the image's mem0 patch; this module does the ranking part for a self-hosted server,
which has none of the Platform's temporal ranking.

Measured before building it (docs: Box/mem0-server/README.md, "Supersede"): the extraction LLM
links a contradiction to the old row about 9 times in 10, but it also links about 1 in 4
complementary facts ("speaks English and German" + "started Italian"), because upstream links
anything on the same topic. So a link alone never hides a row. After each add, one small LLM
call compares the new rows with their linked rows and nearest user-wide neighbours, and only rows
it says the new fact replaces are marked. Marks are non-destructive and reversible:

- the old row keeps its text and gets ``superseded_by``, ``superseded_at``, ``superseded_reason``
  and ``superseded_by_agent`` in its payload (``updated_at`` is left alone);
- the new row lists them in ``supersedes``;
- history gets a ``SUPERSEDE`` event (``UNSUPERSEDE`` when a mark is cleared).

Search leaves superseded rows out unless ``include_superseded`` is set; then they come last,
flagged. The step fails open: if the judge errors, the add has still landed and is reported as
such.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

SUPERSEDE_FIELDS = ("superseded_by", "superseded_at", "superseded_reason", "superseded_by_agent")
MAX_CANDIDATES = 12
REASON_MAX_CHARS = 200

JUDGE_PROMPT = """You maintain a memory store about one user. New memories were just stored. For each new memory, decide which EXISTING memories it supersedes.

A new memory supersedes an existing one only when both describe the same attribute of the user's CURRENT situation (where they live, who they live with, their job, a measurement, a habit, a schedule, a device, a preference) and the new memory says that attribute has changed, so the existing memory is no longer true now.

Do NOT supersede when:
- the facts can both be true (likes tea and also likes coffee; has a dog and adopted a cat; speaks two languages and is learning a third);
- the new memory adds detail, a follow-up event or context to the existing one;
- the new memory is about the past, a plan, a wish, a hypothetical or something under consideration ("thinking about moving", "lived there in 2019");
- the change is explicitly a short trial or temporary ("trying it for a month");
- the new memory is advice, a suggestion or information from the assistant rather than a change in the user's situation;
- the memories are about different people.

When unsure, do not supersede.

Return only JSON: {"supersedes": [{"new_id": "<new memory id>", "old_id": "<existing memory id>", "reason": "<a few words>"}]}. Return {"supersedes": []} when nothing is superseded."""


def enabled() -> bool:
    return os.environ.get("MEM0_SUPERSEDE", "true").strip().lower() not in ("0", "false", "no", "off")


def neighbour_count() -> int:
    try:
        return max(1, min(int(os.environ.get("MEM0_SUPERSEDE_TOP_K", "5")), 10))
    except ValueError:
        return 5


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _payload(record: Any) -> dict:
    return dict(getattr(record, "payload", None) or {})


def is_superseded(item: dict) -> bool:
    """True for a search/get result (mem0's dict shape) whose row is marked superseded."""
    meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    return bool(item.get("superseded_by") or meta.get("superseded_by"))


def _parse_judge(raw: str) -> list:
    from mem0.memory.utils import extract_json, remove_code_blocks

    text = remove_code_blocks(raw or "")
    if not text.strip():
        raise ValueError("empty judge response")
    try:
        parsed = json.loads(text, strict=False)
    except json.JSONDecodeError:
        parsed = json.loads(extract_json(text), strict=False)
    pairs = parsed.get("supersedes") if isinstance(parsed, dict) else None
    if not isinstance(pairs, list):
        raise ValueError("judge response has no supersedes list")
    return pairs


def _ask_judge(llm: Any, new_items: list, candidates: list) -> list:
    """The judge's pairs. Plain JSON, no response_format: json_object mode broke 8 of 20 replies
    from the configured model in the step 0 probe, plain JSON none of 20. One retry on bad output."""
    user = json.dumps({"new_memories": new_items, "existing_memories": candidates}, ensure_ascii=False)
    messages = [{"role": "system", "content": JUDGE_PROMPT}, {"role": "user", "content": user}]
    last_error: Optional[Exception] = None
    for _ in range(2):
        raw = llm.generate_response(messages=messages)
        try:
            return _parse_judge(raw)
        except Exception as e:  # malformed output: try once more
            last_error = e
    raise ValueError(f"judge output could not be parsed: {type(last_error).__name__}")


def _candidates_for(memory: Any, new_rows: list, user_id: str, new_ids: set) -> dict:
    """Linked rows plus the nearest user-wide neighbours of each new row, current rows only."""
    found: dict[str, dict] = {}

    def consider(row_id: str, payload: dict) -> None:
        if row_id in new_ids or row_id in found or not payload.get("data"):
            return
        if payload.get("superseded_by") or payload.get("user_id") != user_id:
            return
        found[row_id] = payload

    for row in new_rows:
        for linked in row.get("linked_memory_ids") or []:
            try:
                record = memory.vector_store.get(vector_id=linked)
            except Exception:
                record = None
            if record is not None:
                consider(str(linked), _payload(record))
        vector = memory.embedding_model.embed(row["memory"], "search")
        hits = memory.vector_store.search(
            query=row["memory"], vectors=vector, top_k=neighbour_count() + len(new_ids), filters={"user_id": user_id},
        )
        for hit in hits:
            consider(str(hit.id), _payload(hit))
        if len(found) >= MAX_CANDIDATES:
            break
    return dict(list(found.items())[:MAX_CANDIDATES])


def _history(memory: Any, memory_id: str, text: Optional[str], event: str, actor: Optional[str], created_at=None) -> None:
    try:
        memory.db.add_history(
            memory_id, text, text, event, created_at=created_at, updated_at=_now(), actor_id=actor, role="agent",
        )
    except Exception as e:
        logger.warning("history %s for %s failed: %s", event, memory_id, type(e).__name__)


def mark(memory: Any, old_id: str, *, new_id: Optional[str], reason: str, actor: Optional[str]) -> bool:
    """Mark one row superseded. False when it does not exist or is already marked."""
    record = memory.vector_store.get(vector_id=old_id)
    if record is None:
        return False
    payload = _payload(record)
    if payload.get("superseded_by"):
        return False
    payload.update({
        "superseded_by": new_id or "manual",
        "superseded_at": _now(),
        "superseded_reason": (reason or "newer fact")[:REASON_MAX_CHARS],
        "superseded_by_agent": actor,
    })
    memory.vector_store.update(vector_id=old_id, vector=None, payload=payload)
    _history(memory, old_id, payload.get("data"), "SUPERSEDE", actor, payload.get("created_at"))
    return True


def clear(memory: Any, row_id: str, *, actor: Optional[str], only_if_by: Optional[str] = None) -> bool:
    """Clear a row's supersede mark (all of it). With ``only_if_by``, only when that row set it."""
    record = memory.vector_store.get(vector_id=row_id)
    if record is None:
        return False
    payload = _payload(record)
    if not payload.get("superseded_by"):
        return False
    if only_if_by is not None and payload.get("superseded_by") != only_if_by:
        return False
    for key in SUPERSEDE_FIELDS:
        payload.pop(key, None)
    memory.vector_store.update(vector_id=row_id, vector=None, payload=payload)
    _history(memory, row_id, payload.get("data"), "UNSUPERSEDE", actor, payload.get("created_at"))
    return True


def _record_supersedes(memory: Any, new_id: str, old_ids: Iterable[str]) -> None:
    record = memory.vector_store.get(vector_id=new_id)
    if record is None:
        return
    payload = _payload(record)
    merged = list(dict.fromkeys([*(payload.get("supersedes") or []), *old_ids]))
    payload["supersedes"] = merged
    memory.vector_store.update(vector_id=new_id, vector=None, payload=payload)


def after_add(memory: Any, result: Any, *, user_id: Optional[str], actor: Optional[str]) -> Any:
    """Run the supersede step for an add's result and note what each new row superseded.

    Never raises: the add has landed whatever happens here.
    """
    try:
        rows = result.get("results") if isinstance(result, dict) else None
        new_rows = [r for r in rows or [] if r.get("event") == "ADD" and r.get("id") and r.get("memory")]
        if not (enabled() and user_id and new_rows):
            return result
        new_ids = {str(r["id"]) for r in new_rows}
        candidates = _candidates_for(memory, new_rows, user_id, new_ids)
        if not candidates:
            return result

        new_items = [{"id": f"n{i}", "text": r["memory"]} for i, r in enumerate(new_rows)]
        cand_ids = list(candidates)
        cand_items = [
            {"id": str(i), "text": candidates[cid]["data"], "recorded": str(candidates[cid].get("created_at") or "")[:10]}
            for i, cid in enumerate(cand_ids)
        ]
        pairs = _ask_judge(memory.llm, new_items, cand_items)

        by_new: dict[str, list[str]] = {}
        for pair in pairs:
            if not isinstance(pair, dict):
                continue
            new_key, old_key = str(pair.get("new_id", "")), str(pair.get("old_id", ""))
            if not (new_key.startswith("n") and new_key[1:].isdigit() and old_key.isdigit()):
                continue
            ni, oi = int(new_key[1:]), int(old_key)
            if ni >= len(new_rows) or oi >= len(cand_ids):
                continue
            new_id, old_id = str(new_rows[ni]["id"]), cand_ids[oi]
            if mark(memory, old_id, new_id=new_id, reason=str(pair.get("reason") or "newer fact"), actor=actor):
                by_new.setdefault(new_id, []).append(old_id)

        for new_id, old_ids in by_new.items():
            _record_supersedes(memory, new_id, old_ids)
        for row in new_rows:
            if by_new.get(str(row["id"])):
                row["supersedes"] = by_new[str(row["id"])]
    except Exception as e:
        logger.warning("supersede step skipped: %s", type(e).__name__)
    return result


def filter_search(result: Any, *, top_k: int, include_superseded: bool) -> Any:
    """Drop superseded rows from a search result, or flag them and put them last."""
    if not isinstance(result, dict) or not isinstance(result.get("results"), list):
        return result
    current, old = [], []
    for item in result["results"]:
        flagged = is_superseded(item)
        item["superseded"] = flagged
        (old if flagged else current).append(item)
    kept = current + old if include_superseded else current
    return {**result, "results": kept[:top_k]}


def delete_row(memory: Any, memory_id: str, *, actor: Optional[str]) -> None:
    """Delete a row; rows it superseded become current again. History records who deleted it."""
    record = memory.vector_store.get(vector_id=memory_id)
    payload = _payload(record) if record is not None else {}
    memory.delete(memory_id=memory_id)
    for old_id in payload.get("supersedes") or []:
        try:
            clear(memory, str(old_id), actor=actor, only_if_by=memory_id)
        except Exception as e:
            logger.warning("restoring %s after delete failed: %s", old_id, type(e).__name__)
    if actor:
        _history(memory, memory_id, None, "DELETE_BY", actor, payload.get("created_at"))


def update_row(memory: Any, memory_id: str, *, text: str, metadata: Optional[dict], actor: Optional[str]) -> Any:
    """Update a row's text, recording who did it. A rewritten row is current again."""
    extra = dict(metadata or {})
    if actor:
        extra.update({"updated_by": actor, "updated_by_at": _now()})
    result = memory.update(memory_id=memory_id, text=text, metadata=extra or None)
    try:
        clear(memory, memory_id, actor=actor)
    except Exception as e:
        logger.warning("clearing supersede on %s failed: %s", memory_id, type(e).__name__)
    if actor:
        _history(memory, memory_id, None, "UPDATE_BY", actor)
    return result
