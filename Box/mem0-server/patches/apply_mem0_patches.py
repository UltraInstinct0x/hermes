"""Apply the goku patches to the installed mem0ai 2.2.1 (sync ``Memory`` only).

Run at image build time, after ``pip install`` (see the Dockerfile). Every edit is an exact text
replacement that must match exactly once inside ``Memory._add_to_vector_store`` or at its named
module anchor; anything else fails the build, so a mem0 upgrade can never half-apply it.
``AsyncMemory`` is not patched: this server only uses the sync ``Memory``.

What it changes, and why (each is upstream's intended design, which 2.2.1 does not finish):
1. The add-time lookup of existing memories is user-wide when a ``user_id`` is given. Upstream
   scopes it by ``user_id`` + ``agent_id``, so one Bot never saw another Bot's rows when adding.
   Entity linking keeps the narrower filters.
2. Rows already marked superseded are left out of that lookup: they are history, so a fact that
   comes back (moving back to an old city) is stored again instead of being deduplicated away.
3. ``linked_memory_ids`` from the extraction LLM are kept on the new row, mapped from the prompt's
   index ids back to row ids. 2.2.1 builds the mapping and then throws the links away.
4. An extraction answer that cannot be parsed raises ``ExtractionParseError`` (the server answers
   5xx and the client retries) instead of returning ``[]``, which looked like "nothing to remember".
   It retries the LLM once without ``response_format`` first. A parsed empty list is still ``[]``.

Usage: python apply_mem0_patches.py [path/to/mem0/memory/main.py]
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import sys
from pathlib import Path

EXPECTED_VERSION = "2.2.1"
MARKER = 'GOKU_PATCH = "mem0-2.2.1-goku-1"'

MODULE_ANCHOR = "class Memory(MemoryBase):\n"
MODULE_INSERT = MARKER + '''


class ExtractionParseError(LLMError):
    """goku patch: the extraction LLM answered, but not with the {"memory": [...]} JSON asked for."""


def _goku_parse_extraction(response):
    """The extracted memory list, or raise when the answer is not the JSON the prompt asks for."""
    text = remove_code_blocks(response or "")
    if not text.strip():
        raise ValueError("empty extraction response")
    try:
        parsed = json.loads(text, strict=False)
    except json.JSONDecodeError:
        parsed = json.loads(extract_json(text), strict=False)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("memory"), list):
        raise ValueError("extraction response has no memory list")
    return parsed["memory"]


def _goku_map_links(raw, uuid_mapping):
    """Row ids for the LLM's linked_memory_ids (index ids from the prompt, or row ids it copied)."""
    if not isinstance(raw, list):
        return []
    known = set(uuid_mapping.values())
    out = []
    for item in raw:
        key = str(item).strip()
        row_id = uuid_mapping.get(key) or (key if key in known else None)
        if row_id and row_id not in out:
            out.append(row_id)
    return out


'''

SLICE_START = "    def _add_to_vector_store(self, messages, metadata, filters, infer, prompt=None):\n"
SLICE_END = "    def get(self, memory_id):\n"

EDITS = [
    (
        "user-wide lookup",
        '''        search_filters = {k: v for k, v in filters.items() if k in ("user_id", "agent_id", "run_id") and v}
        query_embedding = self.embedding_model.embed(parsed_messages, "search")
        existing_results = self.vector_store.search(
            query=parsed_messages,
            vectors=query_embedding,
            top_k=10,
            filters=search_filters,
        )
''',
        '''        search_filters = {k: v for k, v in filters.items() if k in ("user_id", "agent_id", "run_id") and v}
        # goku patch: the existing-memory lookup is user-wide when a user_id is given, so dedup and
        # linking see every agent's rows. Entity linking below keeps search_filters.
        lookup_filters = {"user_id": search_filters["user_id"]} if search_filters.get("user_id") else search_filters
        query_embedding = self.embedding_model.embed(parsed_messages, "search")
        existing_results = self.vector_store.search(
            query=parsed_messages,
            vectors=query_embedding,
            top_k=10,
            filters=lookup_filters,
        )
        # goku patch: a superseded row is history, not a current fact. Leaving it out lets a fact
        # that comes back be stored again instead of being deduplicated against the old row.
        existing_results = [
            m for m in existing_results if not ((getattr(m, "payload", None) or {}).get("superseded_by"))
        ]
''',
    ),
    (
        "parse failure raises",
        '''        # Parse response
        try:
            response = remove_code_blocks(response)
            if not response or not response.strip():
                extracted_memories = []
            else:
                try:
                    extracted_memories = json.loads(response, strict=False).get("memory", [])
                except json.JSONDecodeError:
                    extracted_json = extract_json(response)
                    extracted_memories = json.loads(extracted_json, strict=False).get("memory", [])
        except Exception as e:
            logger.error(f"Error parsing extraction response: {e}")
            extracted_memories = []
''',
        '''        # goku patch: an unparseable answer is a failure (the server answers 5xx and the client
        # retries), not "nothing to remember". Retry once without response_format first: gpt-oss
        # sometimes answers json_object mode with a broken '{"final{' followed by newlines.
        try:
            extracted_memories = _goku_parse_extraction(response)
        except Exception as first_error:
            logger.warning(f"Unparseable extraction response, retrying once: {type(first_error).__name__}")
            try:
                response = self.llm.generate_response(
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                )
            except Exception as e:
                logger.error(f"LLM extraction retry failed: {e}")
                raise LLMError(f"LLM extraction failed: {e}") from e
            try:
                extracted_memories = _goku_parse_extraction(response)
            except Exception as e:
                raise ExtractionParseError("LLM extraction output could not be parsed") from e
''',
    ),
    (
        "keep links",
        '''            if mem.get("attributed_to"):
                mem_metadata["attributed_to"] = mem["attributed_to"]
''',
        '''            if mem.get("attributed_to"):
                mem_metadata["attributed_to"] = mem["attributed_to"]
            # goku patch: keep the links the LLM made (upstream's design; 2.2.1 drops them).
            linked_ids = _goku_map_links(mem.get("linked_memory_ids"), uuid_mapping)
            if linked_ids:
                mem_metadata["linked_memory_ids"] = linked_ids
''',
    ),
    (
        "return links",
        '''            {"id": r[0], "memory": r[1], "event": "ADD"}
            for r in persisted_records
''',
        '''            {
                "id": r[0],
                "memory": r[1],
                "event": "ADD",
                **({"linked_memory_ids": r[3]["linked_memory_ids"]} if r[3].get("linked_memory_ids") else {}),
            }
            for r in persisted_records
''',
    ),
]


def _installed_main() -> Path:
    spec = importlib.util.find_spec("mem0")
    if spec is None or not spec.submodule_search_locations:
        raise SystemExit("mem0 is not installed")
    return Path(list(spec.submodule_search_locations)[0]) / "memory" / "main.py"


def patch_source(source: str) -> str:
    """The patched text of mem0/memory/main.py. Raises SystemExit when an anchor does not match."""
    if MARKER in source:
        return source
    if source.count(MODULE_ANCHOR) != 1:
        raise SystemExit("anchor 'class Memory' must occur exactly once")
    source = source.replace(MODULE_ANCHOR, MODULE_INSERT + MODULE_ANCHOR)

    start = source.index(SLICE_START)
    end = source.index(SLICE_END, start)
    body = source[start:end]
    for name, old, new in EDITS:
        count = body.count(old)
        if count != 1:
            raise SystemExit(f"patch '{name}': expected 1 match in Memory._add_to_vector_store, found {count}")
        body = body.replace(old, new)
    return source[:start] + body + source[end:]


def main(argv: list[str]) -> int:
    version = importlib.metadata.version("mem0ai")
    if version != EXPECTED_VERSION:
        raise SystemExit(f"mem0ai {version} installed; these patches are for {EXPECTED_VERSION} only")
    target = Path(argv[1]) if len(argv) > 1 else _installed_main()
    source = target.read_text(encoding="utf-8")
    patched = patch_source(source)
    if patched == source:
        print(f"already patched: {target}")
        return 0
    target.write_text(patched, encoding="utf-8")
    compile(patched, str(target), "exec")
    print(f"patched: {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
