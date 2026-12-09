# mem0 server (box)

The self-hosted mem0 server every Hermes profile, `poke-mac` and the hermes-mcp clients write to:
upstream mem0's FastAPI `server/` (its own README is [README.upstream.md](README.upstream.md)) on
mem0ai 2.2.1, pgvector in the box's Postgres, a local embedder and `history.db` in a volume. It
runs as compose service `mem0` (container `mem0-new`, image `mem0-server-goku`) from a compose
folder on the box. This folder is its source; the box keeps the real `.env`, the compose file
([example](docker-compose.example.yml)) and the dashboard (upstream `server/dashboard`).

## What differs from upstream

| Change | Where |
| --- | --- |
| `user_id=goku` writes must name the writing Bot (`agent_id`, letters, digits, `_`, `-`). | `main.py` `MemoryCreate` |
| The add-time lookup of existing memories is user-wide, so dedup and links see every Bot's rows. | mem0 patch 1 |
| Superseded rows are not dedup or link targets, so a fact that comes back is stored again. | mem0 patch 2 |
| The extraction LLM's `linked_memory_ids` are kept on the new row (2.2.1 dropped them). | mem0 patch 3 |
| Unparseable extraction output is a 502 (`provider_bad_output`), after one retry without `response_format`; a parsed empty list is still 200 `[]`. | mem0 patch 4, `errors.py` |
| After each add, a judge marks rows the new facts replace as superseded; search leaves them out. | `supersede.py` |
| `Idempotency-Key` on `POST /memories`. | `idempotency.py`, migration 007 |
| `X-Mem0-Actor` on update and delete records the acting Bot; any Bot may change any row. | `main.py`, `supersede.py` |
| Torch CPU wheels and the HF embedder options. | `Dockerfile`, `requirements.txt`, `main.py` |

The mem0 patches are applied to the installed package at image build time by
[`patches/apply_mem0_patches.py`](patches/apply_mem0_patches.py). It is pinned to 2.2.1 and fails
the build when an anchor no longer matches, so a mem0 upgrade means re-checking it. Only the sync
`Memory` is patched; the server never uses `AsyncMemory`.

## Supersede

mem0 2.x only adds. Upstream's design for a changed fact is: capture the transition in the
extracted text, link the new row to the old one, and rank so the current fact surfaces. The
ranking part (temporal ranking) is Platform-only, so this server adds a step after each add.

**Measured first** (2026-12-10, the box's extraction model, mem0's own prompt, LLM calls only,
neutral fixtures; `scripts/probe_supersede.py` reruns it):

| With the shipped prompt (3 repeats) | Contradiction pairs | Pairs that must stay |
| --- | --- | --- |
| Extraction links the new fact to the old row | 14/15 | 8/21 |
| Judge marks the old row superseded | 15/15 | 0/21 |
| Judge returns a non-empty `still_true` | 0/15 (single-fact rows) | – |
| Compound old rows (one fact changes): marked | 12/12 | 1/6 |
| Compound: remainder kept, without the changed value | 12/12 (all 13 remainders pass the grounding check, 0 contain the old value) | – |
| Parse failures (judge / extraction) | 0 / 0 | |

Earlier rounds with the first prompt wording: links 22/24 and 13/15 for contradictions, 2/8 and
5/21 for pairs that must stay; judge 18/19 and 14/15 marked, 0/8 and 0/21 wrongly marked. Before
the `still_true` clause, the judge marked 12/12 compound rows whole, so every still-true part of
them (a partner, a job, a height) left recall. The one compound false mark ("learning Spanish" +
"teacher says B1") kept "User works as a data analyst" current through the carry.

The links are reliable for contradictions but not specific: upstream links anything on the same
topic, so "speaks English and German" + "started learning Italian" gets linked. A link alone
therefore never hides a row. The judge (one LLM call per add that has candidates) looks at the new
rows' linked rows plus their 5 nearest user-wide neighbours and names only rows the new fact makes
untrue now. It is asked for plain JSON: with `response_format=json_object` the model broke 8 of 20
replies (`{"final{"` then newlines), without it 0 of 20.

What a supersede does, all reversible:

- old row: `superseded_by`, `superseded_at`, `superseded_reason`, `superseded_by_agent` in its
  payload; text and `updated_at` unchanged;
- new row: `supersedes: [ids]`; the add's result lists them too;
- `history.db`: `SUPERSEDE` on the old row (`UNSUPERSEDE` when cleared);
- a compound old row's other facts (`still_true`) become a current row: same user and writing
  agent, the old row's `created_at`/`updated_at`, `carried_from`, `carried_by` and `carried_for`
  in its payload, listed as `superseded_carry` on the old row and as `carried` in the add's
  result. It is kept only when nearly all its words come from the old row (no invented facts);
  otherwise, or if storing it fails, the old row is still marked and its history gets
  `CARRY_REJECTED` or `CARRY_FAILED`. Clearing the mark (or deleting the newer row) removes the
  carried row again unless it has been edited or superseded since. `MEM0_SUPERSEDE_CARRY=false`
  turns this part off.

`POST /search` leaves superseded rows out; `"include_superseded": true` returns them after the
current rows with `"superseded": true`. `GET /memories` lists everything (the marks are in each
row's `metadata`). Deleting the newer row makes the rows it superseded current again, and
rewriting a row's text clears its own mark. `POST /memories/{id}/supersede` marks a row by hand,
`DELETE /memories/{id}/supersede` clears a wrong mark. The judge fails open: if it errors, the add
still succeeds. `MEM0_SUPERSEDE=false` turns the step off.

## Lost writes

- An LLM error or unparseable extraction answers 5xx, so clients retry. "Nothing to remember"
  stays 200 with empty `results`, so trivial turns are not retried.
- `Idempotency-Key: <8-200 of A-Z a-z 0-9 . _ : ->` makes an add run at most once per key for 24
  hours: a repeat after success replays the first result's ids (`Idempotent-Replayed: true`, no
  memory text), a repeat while the first is still running gets 409 `idempotency_in_progress` with
  `Retry-After`, a failed add releases the key, and a different body with the same key is 422.
  Keys are in the app database (`idempotency_keys`), so they survive a restart.

## Test

```sh
python3.12 -m venv /tmp/mem0-server-venv
/tmp/mem0-server-venv/bin/pip install "mem0ai==2.2.1" "fastapi==0.115.8" "pydantic[email]==2.10.4" \
  python-dotenv "psycopg[binary]" sqlalchemy alembic "passlib[bcrypt]" "bcrypt==4.0.1" \
  "python-jose[cryptography]" posthog slowapi httpx pytest
cd Box/mem0-server && /tmp/mem0-server-venv/bin/python -m pytest tests -q
```

No torch is needed. The tests apply the same mem0 patch to a temporary copy of the installed
package and run a real `Memory` with a scripted LLM, a bag-of-words embedder and an in-memory
vector store. Nothing reaches a network or the box.

## Deploy

The deploy runbook (backups, image build, migration 007, restart, checks) is in the plugin PR
that goes with this change. In short: copy this folder over the box's compose folder without
touching `.env`, the compose file or `dashboard/`, build only `mem0`, run `alembic upgrade head`,
then recreate only `mem0`.
