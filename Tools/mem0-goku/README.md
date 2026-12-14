# mem0-goku (Hermes memory provider plugin)

Moved from hermes-bot-app@c2862193 on 2026-12-09.

The memory provider for every Hermes profile of the owner, on the box and on the Mac, all writing
to one self-hosted mem0 server ([Box/mem0-server](../../Box/mem0-server/README.md)) under one
`user_id`, each Bot with its own `agent_id`. Each profile loads only its own copy:
`~/.hermes/plugins/mem0-goku/` (default profile) and `~/.hermes/profiles/<profile>/plugins/mem0-goku/`,
selected with `memory.provider: mem0-goku` in that profile's `config.yaml`.

## Config

`mem0.json` in the profile's home (`host`, `api_key`, `user_id`, `agent_id`, optional
`half_life_days`, `sync_max_chars`); `base_url` is read as `host`. Missing values come from the
profile's secrets through `get_secret` (`MEM0_HOST`, `MEM0_API_KEY`, `MEM0_USER_ID`,
`MEM0_AGENT_ID`). `rerank` is ignored: the self-hosted server has no reranker.

`auto_recall` (default `true`) injects the nearest memories into every message. With `false`
nothing is injected and nothing is searched per turn; the model recalls with `mem0_search` when
it needs to, and writes are unchanged. The search has no relevance cut-off and the scores of the
current embedder barely separate related from unrelated memories, so the injected five are often
off-topic: that is why it can be switched off.

## Behaviour

Compared with the official Hermes mem0 plugin (1.3.0), which it now matches:

| | Official 1.3.0 | mem0-goku |
| --- | --- | --- |
| Recall for the current message (`on_turn_start` + `prefetch` waiting 3 s) | yes | yes, and the recall indicator count (`recall_status`) |
| Recall formatting | `- memory` | `- [recorded 2026-07-02 · poke] memory`, at most 5 items / ~1200 characters, superseded rows never injected |
| Search results | `id`, `memory`, `score` | also `created_at`, `recorded`, `agent_id`; `include_superseded` shows replaced rows, flagged |
| Search scope and ranking | user-wide | user-wide (or one Bot with `agent_id`), relevance × age decay (`half_life_days`, default 90) + a small own-Bot boost |
| Add | `mem0_add` | `mem0_conclude` (same thing; name kept for existing prompts and skills) |
| Update / delete | own `user_id` only | any of the user's rows, whichever Bot wrote them; the server records this Bot as the actor |
| Sync | user + assistant, 450 characters each at a sentence boundary | the same, plus envelope and trivial-turn filters |
| `agent_context` | ignored | writes (sync, mirror) only from a primary agent, never cron, flush or subagent runs; explicit tool calls work everywhere |
| Built-in memory mirror (`on_memory_write`) | none | USER.md / MEMORY.md add → verbatim add, replace → update of the mirrored row (or add), remove → delete of the exactly matching row only |
| Failed background writes | logged | retried from a per-profile queue (below) |
| Secrets, threads | `get_secret`, `spawn_context_thread` | the same |

Not implemented, on purpose: `on_session_end` and `on_pre_compress` would re-extract turns
`sync_turn` already sent (duplicates, and the assistant-echo channel), and a long-lived session may
never end; `on_delegation` results are a subagent's work, not facts about the user.

### Retry queue

A background write that fails with a 5xx, 409 (the same write still running), 429, a timeout or a
connection error is queued in `<hermes root>/mem0-goku/retry-<profile>.jsonl` (0600, folder 0700)
and resent with the same `Idempotency-Key`, so a write that did land the first time is replayed by
the server, not stored twice. It drains at the start of the next turn and after each successful
write. At most 200 entries, 7 days, 12 attempts (backoff from 30 s up to 1 h). Other 4xx are dropped. Log
lines carry counts and status codes only, never memory text. Tool calls are not queued: their
error goes back to the model.

### Superseded rows

The server marks a row superseded when a newer fact (from any Bot) replaces it. Search leaves
those out by default, recall never shows them, and `mem0_conclude` reports what a new fact
superseded. `mem0_update` on a superseded row makes it current again; deleting the newer row
restores the older one.

`mem0_gardener.py` is a read-only report of duplicate and stale candidates for owner review. It
never deletes and is not scheduled.

## Test

```sh
PYTHONPATH=<hermes-agent checkout at the gateway pin> <python with pytest, httpx, pyyaml, ruamel.yaml> \
  -m pytest Tools/mem0-goku -q
```

The tests use a throwaway `HERMES_HOME`, drop `MEM0_*` from the environment and talk to a fake
server on `httpx.MockTransport`; they never reach a network, a gateway or `~/.hermes`.

## Deploy

Copy this folder over every profile's copy (back the old ones up first), then start new sessions.
The full runbook, with the server change it pairs with, is in the PR that added the retry queue.
