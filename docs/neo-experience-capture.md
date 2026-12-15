# Neo experience capture · v1.1 (2026-12-16)

An extension of [neo-autonomy.md](neo-autonomy.md) v5.3. It keeps that plan's architecture, rollout order and gates, and
adds one thing: today's runs leave enough evidence to study tomorrow what the bots and Goku did and why. Cards: PR 1b
implementation and Box acceptance on the `neo` Board, plus an EXPERIENCE LINEAGE section on PR 2a–5 and the Goal.

## 1 · Why

Two later questions need evidence that is gone if it is not kept now.

- **Personal distillation.** Can Goku's reviews, corrections, decisions and preferences be condensed into a compact
  model of his judgment (evidence standards, risk tolerance, likely review objections, missing context)? Concrete
  facts stay retrievable and correctable on their own; only the pattern is distilled.
- **Capability distillation.** Can behaviour that skills, prompts, critics, retrieval and harness rules supply today
  (decomposition, tool choice, verification, recovery, knowing when to ask) be learned by a model or adapter, so
  runs need less context and orchestration at the same reliability?

Authorization, access control and irreversible-action guards stay outside any model unless a separate decision says
otherwise.

## 2 · Non-goals

This work does **not** train, fine-tune, build adapters, steer activations, proxy-tune, run a personal model, add a
memory provider or an orchestration framework, start a self-training loop, export anything, or retire a harness
feature. It is passive capture plus documentation.

## 3 · Scope of the cross-profile decision (t_036165e0)

The Box showed that an unattended `hermesbot` Kanban worker can read `default` profile sessions through
`session_search`. Goku judged this not a vulnerability: reading the open tasks on the Board while searching is fine.
The first record of that decision on the card was broader than what he said; a correction comment (2026-12-16) keeps
the scopes apart:

| Scope | Status (Goku, 2026-12-16) |
|---|---|
| 1. Reading visible tasks on an authorized Board | Allowed |
| 2. Reading execution sessions of authorized tasks | Allowed |
| 3. Reading personal sessions of another profile at runtime | Allowed, knowingly: workers may search Goku's personal chats; access stays as is |
| 4. Copying personal chat content into the learning store | Not now. Deferred, not excluded by design (§6) |
| 5. Training or evaluation on personal chats | Not now. Personal distillation is planned; a later, separate decision opens it |

PR 1 acceptance stays as recorded: no Agent patch, no harness confinement, no upstream PR. Runtime readability is not
learning authorization: capture v1 covers authorized Board tasks and their execution records only, and when a worker
does use a cross-profile source, capture keeps its source class and provenance, never its content (§6).

## 4 · What exists and what is lost (summary)

The full matrix with file:line evidence, retention and hook list is in the appendix. Status words: available,
partial, absent, unverified. Measured read-only on the Box on 2026-12-16 (schemas, counts, payload keys; no content).

**Reuse as is (reference, do not copy):** `tasks.id` and `task_links`; `task_runs` (one row per attempt, never
garbage-collected); run → worker session through the `owner_admitted` event (7/7 on `neo`, 6/6 on `neo-pilot`);
`sessions.parent_session_id` and delegations; `messages.tool_call_uid`; session model, provider, token totals and
`runtime_revision`; `system_prompt_hash`; compaction soft-archive (old rows stay searchable); `human_requests`, which
keeps deny, timed out and withdrawn apart; the Curator skill ledger with content hashes; the PR 1 capability manifest
receipt.

**Lost today and impossible to rebuild later:**

1. The goal judge's verdict per turn (only the last one is kept).
2. Earlier task bodies, so the initial acceptance criteria (an `edit` logs field names only).
3. Token and context size per API call (only session totals; the harness does not register `post_api_request`).
4. Which plugin or memory context went into a given call.
5. Whether a tool result was truncated or transformed.
6. Tool result class beyond `ok`/`error` (empty, denied, unavailable, partial, timeout, no match all collapse).
7. The run → session pair after `kanban gc` (manual today) deletes the events.
8. Harness receipts after 7 days, and receipts dropped when the write queue is full (not counted).
9. Any later invalidation of a result (no native relation).

**Native tool-result persistence (decision item 7; pre-check 2026-12-16, metadata only).** `messages.content` keeps
each tool result as the model saw it: after the tool's own cap, and over the size threshold (100 000 characters,
50 000 for MCP tools) a 1 500-character preview plus a path, with the full text in `cache/spillover/` for the session
retention window. `hermesbot`, last 7 days: 1712 tool rows, none empty, mean about 3 000 and max about 76 000
characters; 8 spillover files. So personal content a worker retrieved already sits natively in that worker's session
for 90 days. Capture must not copy it, and anything that later reads native rows applies the taint rule (§6.3).
PR 1b confirms this with counts in its audit.

**Found on the way:**

- The harness watches only the `neo-pilot` Board. `neo` Board workers run as `hermesbot`, so their tool and rule
  receipts are written but their autonomy-run receipts and turn view are not. PR 2a's live stall table and PR 1b
  must account for this (capture is scoped by profile, with the Board list in config).
- Harness opaque ids are unkeyed `sha256` of native ids: good for joins, but anyone holding the native ids can confirm
  them, and short inputs are guessable. Treat them as sensitive.
- The harness receipt queue (256) drops silently on overflow.

## 5 · Design

```
native sessions ─┐
Kanban events ───┤
harness hooks ───┼── experience log (per profile, ids + hashes + counts) ── offline dataset builder (later)
human decisions ─┤
verification ────┘
```

### 5.1 Principles

- **Reference, don't copy.** Native records stay authoritative. The log holds ids, hashes, counts, classes and
  timestamps, and only what native storage loses (§4 list).
- **No new authority.** No work state, no Kanban state machine, no Recovery budget, no approval semantics, no
  dispatcher change. The operational receipt store keeps its 7-day TTL and 10k cap.
- **Passive and cheap.** Plugin hooks only (no core patch). No LLM call, no synchronous remote call in the inference
  path. Keep capture out of `pre_tool_call` (it fails closed on timeout). Feature flag, off by default.
- **Fail open, but visibly.** A capture failure never stops a task. Drops, write failures and queue saturation are
  counted and shown in health.
- **Honest lineage.** A link that cannot be established is written as unknown. Never infer it from timing.

### 5.2 Event contract (adapt to the code; illustrative)

```yaml
schema_version: 1
event_id:            # uuid
event_type:          # run.started, tool.observed, intervention, goal.verdict, verification, decision, invalidation, ...
observed_at:         # when capture saw it
occurred_at:         # when it happened, if known
source:              # hook or table that produced it
source_event_ref:    # native id (task_events.id, human_requests.id, api_request_id, ...) — the idempotency key
profile_ref / board_ref / task_ref / run_ref / session_ref / turn_ref / tool_call_ref
parent_event_ref:
related_event_refs: []
revision_refs:       # agent git sha, harness version, rule revision, skill revision, manifest hash, config fingerprint
evidence_refs: []
metadata:            # counts, classes, durations, flags — never content
visibility_scope:    # profile
learning_eligibility: excluded   # default; see §6
```

- **Idempotency:** `(source, source_event_ref)` is unique. Re-ingest adds nothing; two genuine attempts have two
  native ids and stay two events.
- **Fingerprints:** keyed HMAC with a per-profile local key, not bare `sha256`. A fingerprint proves identity, it
  cannot rebuild content; deleting the key makes all fingerprints of that profile unjoinable (crypto-shred). Exact
  replay would need a content snapshot: that is a separate, separately authorized decision, not part of v1.
- **Typed evidence (§5.5 of the request):** self-report, tool success, automated test, independent verification,
  Box acceptance, device verification, human acceptance, invalidation, unknown — each its own event, never collapsed
  into one success flag.
- **Human feedback:** accepted, rejected, corrected, redirected, missing_context_supplied, assumption_challenged,
  unnecessary_work, insufficient_verification, preference_changed, scope_changed, expired, unanswered. Capture stores
  the observable reference (actor, target event, task/run, decision ref, resulting change, explicit or inferred);
  semantic labels are applied offline later. Silence is never acceptance; expiry is never rejection; approving one
  operation never approves the strategy.
- **Interventions:** shadow and enforce firings are different event types. A shadow firing is never a prevention.
- **Belief revision:** `invalidation` / `superseded` events reference the original event; the original is never
  edited. A run judged a success at T can become a negative example at T+30 d through a derived label.

### 5.3 What v1 captures first (the §4 losses)

| Loss | Hook / source | Stored |
|---|---|---|
| Per-turn goal verdict | pilot-turn view / goal state after each turn | verdict, turns_used (no reason text) |
| Task body revisions | `on_kanban_task_updated`, create | body hash at create and each edit |
| Per-call tokens and context | `post_api_request` | usage buckets, context_length, message_count, finish_reason, duration |
| Injected context | `pre_llm_call` contributions | source id + hash + size per contribution |
| Truncation / transformation | `transform_tool_result`, `post_tool_call` | flag + before/after length |
| Result class | `post_tool_call` `error_type` + result shape | class only |
| Run → session pair | `owner_admitted` | the id pair, before GC |
| Revisions | process start | agent git sha, harness version, config fingerprint |
| Capture health | capture itself | written, deduped, dropped, failed counters |

## 6 · Privacy and learning eligibility

### 6.1 Independent permissions

Runtime access, capture, evaluation, capability training, personal training and export are separate permissions;
granting one never grants another. Runtime access is the native runtime's and is not changed here. Every captured
record carries the other five as its own fields, and unknown means denied:

```yaml
source_class:        # board_task | task_execution | cross_profile_session | personal_chat | third_party | corporate
derived_from_classes: []   # taint, §6.3
permissions:
  capture: allowed
  evaluation: unknown
  training_capability: unknown
  training_personal: unknown
  export: denied
```

Capability distillation and personal distillation are judged separately: a run can be a fine capability example and
still be closed to personal training, and the reverse.

### 6.2 What v1 captures

- Authorized Board tasks and their execution records (runs, worker sessions, tool calls, interventions, verification,
  decisions) as ids, hashes, counts and classes.
- Personal chat content: **not captured now**. It is deferred, not excluded by design: the source class exists in the
  schema, so a later decision can open personal distillation, selectively and in a controlled way, without a migration.
- Cross-profile use: when a worker uses another profile's session (for example a `session_search` hit), capture
  records a source-used event with the source class, keyed provenance refs (profile, session, tool call) and sizes,
  never content. Later this answers which context a decision was exposed to.

### 6.3 Indirect entry (taint)

Personal content can reach a dataset without anyone copying a chat: through a tool result, a task summary, an
artifact, a card comment or another derived record. Every record derived from a turn or run that touched a personal or
cross-profile source carries that source class in `derived_from_classes`. Attribution finer than the run is used only
when it is proven; otherwise the whole run is tainted. A taint is never dropped without an explicit review, and the
dataset builder filters on the permission of every class a record carries.

### 6.4 Always

- Storage is per profile. No credentials, tokens, secrets, prompt bodies, hidden reasoning or third-party
  communications. Corporate data is never eligible for personal training.
- Every event carries provenance; fingerprints and metadata are treated as sensitive.
- Deletion and revocation: delete events by profile, task or time range; rotate or delete the key.
- No training, no personal chat ingestion and no export is authorized now. The option to do them later, controlled and
  selective, is what this schema keeps open.

## 7 · Retention

Measured volume for `hermesbot`: about 455 messages/day (209 tool rows) and about 550 harness receipts/day. An
ids-and-counts log at about 1 KB per event stays under 1 MB/day per profile. Proposal: keep 180 days with a 200 MB
cap per profile, oldest first, counted in health; Goku decides the number. Indefinite retention is not assumed.

## 8 · Rollout, verification, rollback

1. This document and the card changes (no code).
2. PR 1b implementation card: code behind the flag, synthetic fixtures, tests (card body has the DONE WHEN list).
3. Goku reviews and merges; Goku turns the flag on for the pilot profile.
4. PR 1b Box acceptance card: reconstruction, isolation, idempotency, failure, retention, overhead.

PR 1b is not on the PR 2a chain; PR 2a does not wait for it. Autonomy completion (the Goal card) does not depend on
learning readiness; learning readiness is an optional milestone.

**Rollback:** flag off; delete the profile's capture store and key. PR 1 observation, receipts and all Board state
are untouched.

## 9 · Later questions the data should support

What was available, what was supplied, what was missing at a decision; which assumptions were contradicted; which
intervention changed behaviour; what evidence established success and whether it was independent; whether a later
event invalidated it; what Goku corrected; which behaviours recur; which harness features can shrink; which preferences
generalize; which failures stay invisible without Goku. "Would it have succeeded without the intervention?" needs
controlled replays, never a single trajectory. Chronological holdouts must stay possible (no future information in
past examples). No evaluation platform is built here.

## 10 · Decisions

Decided (Goku, 2026-12-16): the scopes in §3, the v1 capture scope, independent permissions, separate capability and
personal eligibility, provenance without content for cross-profile sources, taint for derived records, and the
tool-result persistence audit.

Open:
1. Turning the capture flag on, and for which profiles and Boards (`neo` and `neo-pilot`).
2. Retention: 180 days / 200 MB per profile, or another number.
3. Assigning the PR 1b implementation card.

## Appendix · Native inventory (2026-12-16)

Read-only on the Box: schemas, counts, payload keys and config flags. `A:` paths are in Hermes Agent at the installed
revision `eb729a56`; `N:` paths are in this repo at `origin/neo` `cdd0a602`. "source only" means read in code, not
observed at runtime. Provenance codes: **U** upstream source, **I** installed revision, **C** enabled in config,
**R** observed at runtime, **E** verified end to end.

### A.1 Capability matrix

| Capability (request §) | Native source | Runtime verification | Retention | Joinability | Gap | Proposed action |
|---|---|---|---|---|---|---|
| Task, parent/child links (5.1) | `tasks.id`, `task_links(parent_id, child_id)` | **available**, U I C R. 23 tasks on `neo`, links in use | Rows stay until the task is deleted | `tasks.id` is stable and joins everything | No link reason (a prerequisite and a grouping edge look the same) | Reference natively; no copy |
| Run, claim, attempt (5.1) | `task_runs(id, task_id, profile, status, outcome, started_at, ended_at, summary, metadata, error)`; `claimed`, `spawned`, `worker_bound`, `worker_result`, `gave_up`, `timed_out`, `spawn_failed`, `protocol_violation` events | **available**, U I C R. 11 runs on `neo`, 6 on `neo-pilot` | `task_runs` is never GC'd by `kanban gc` (only events are) | `task_runs.id` per task; each attempt is its own run (distinct attempts are preserved) | No parent-run or recovery-of relation | PR 2b writes a recovery link (event or comment ref); capture references the run ids |
| Run ↔ worker session (5.1) | `owner_admitted` event payload has `session_id`, `request_id`; `task_events.run_id` | **available**, U I C R **E**: 7/7 on `neo` and 6/6 on `neo-pilot` resolve to a `sessions` row with `source=kanban` in `hermesbot` `state.db` | Event deleted by `kanban gc` (done/archived, >30 d, manual) | Exact run→session join | Lost after GC | Capture copies the (run, session) pair (ids only) before GC can remove it |
| Originating chat session (5.1) | `tasks.session_id`: set only when `kanban_create` runs inside an agent loop with `HERMES_SESSION_ID` and the session exists in that profile | **partial**, U I R. 2/23 `neo` tasks, 0/6 `neo-pilot` | With the task | Exact when set | Missing for CLI/dashboard creates and cross-profile creates | PR 2a stamps the operation key and source session ref in the body/metadata it controls |
| Delegated/child session (5.1) | `sessions.parent_session_id`; `async_delegations(origin_session, parent_session_id, ...)`; `subagent_start/stop` hooks | **available**, U I R. 71 sessions with a parent | 90 d session prune | Exact | none known | Reference |
| Turn / tool call ids (5.1, 5.3) | `messages.tool_call_id`, `tool_call_uid`; hook kwargs `turn_id`, `tool_call_id`, `api_request_id` (`A:tools/calls.py:113-118`) | **available**, U I R. 1460/1460 tool rows in 7 d carry `tool_call_uid` | Message rows 90 d (session prune) | Exact in `state.db`; harness receipts store `sha256` of them | No `turn_id` column in `messages` | Reference |
| Execution conditions: model, provider, tokens, cost (5.1) | `sessions.model`, `billing_provider`, `*_tokens`, `estimated_cost_usd`, `runtime_revision`; `session_model_usage` | **available**, U I R. `runtime_revision` on 1724/1724 sessions in 7 d | 90 d | Per session | Agent revision is not a git SHA in the harness | Capture records the Agent git SHA + harness version once per process start |
| Capability manifest (5.1, 5.2) | Harness `autonomy-manifest` receipt: profile, board, provider, model, `sha256` per tool schema, reviewed inventory (`N:.../autonomy.py:98-124`) | **available**, I C R. 7 receipts on 2026-12-15 | 7 d TTL, 10k cap | Keyed by `opaque(session_id)` | Expires in 7 d; shares the cap with `github_cursor` (~240/day) | Keep the operational store; the capture log keeps a manifest **reference** (hash) per run |
| System prompt identity (5.2) | `sessions.system_prompt_hash` + `system_prompts(hash, prompt)` | **partial**, U I R. Set on 42/1724 sessions in 7 d (cron sessions lack it) | `system_prompts` has no observed pruning; 182 rows | Exact by hash | Cron sessions and kanban workers not confirmed; prompt body is stored natively (sensitive) | Reference the hash; never copy the body |
| Model-visible tool inventory (5.2) | `sessions.tool_names`; `pre_api_request` `request.body.tools` (harness hashes schemas) | **partial**, U I R. `tool_names` on 42/1724 | 90 d / 7 d | Per session | Per-call inventory only in the 7-day receipt | Capture keeps the manifest hash per run |
| Context injected by plugins / memory (5.2) | `pre_llm_call` return value (spilled if oversized, `A:agent/turn_context.py:938-960`); mem0 `prefetch` (off: `auto_recall=false`) | **unverified**: whether injected context persists in `messages.api_content` not checked | ? | ? | No record of *which* references were injected | Capture: hash + source id of each `pre_llm_call` contribution (the harness's own turn view first) |
| Token / context size per API call (5.2) | `post_api_request` `usage`, `context_length`, `message_count`, `api_duration`, `finish_reason` (`A:agent/turn_response_intake.py:78-110`; `A:agent/api_request_hooks.py:35-49`) | **available** in source; **not captured** (the harness does not register `post_api_request`) | none | `session_id`, `turn_id`, `api_request_id` | Lost after the call | Capture via `post_api_request` (counts only) |
| Compaction (5.2) | `post_compaction` kwargs `old_session_id`, `kind`, `reason`, `before_tokens`, `after_tokens`, `messages_removed` (`A:agent/compaction_events.py:247-249`); in-place compaction soft-archives rows (`active=0`, `compacted=1`, still searchable) (`A:agent/conversation_compression.py:3522-3526`) | **available**, U I C R. 11 compaction receipts; 8158 `compacted=1` rows retained | Receipts 7 d; archived message rows 90 d | Old/new session ids | Receipt expires in 7 d | Capture keeps the compaction event (counts + ids) |
| Truncation / transformation of tool results (5.2, 5.3) | `transform_tool_result` hook; `A:tools/tool_output_limits.py`; harness rules may rewrite `clarify` results | **partial**, source only for limits; harness transform is R | none | `tool_call_id` | No "truncated" or "transformed" flag in any record | Capture: flag + before/after length from `transform_tool_result` / `post_tool_call` (lengths only) |
| Tool status, duration, class (5.3) | `post_tool_call` `status` (`ok`/`error` only), `error_type`, `error_message`, `duration_ms` (`A:tools/calls.py:77-118`); harness `tool-before/after` receipts `class:status:Nms` (`N:.../__init__.py:175-185`) | **available**, I C R. ~150 tool receipts/day | 7 d, 10k cap | `opaque(session)`, `opaque(turn, call)` | Status has **only ok/error**: empty, access denied, unavailable, partial, timeout and no-match all collapse | Capture: an offline-derivable result class from `error_type` and result shape (no payload) |
| Tool args / result identity (5.3) | Not recorded by the harness (by design); `messages.content` holds the result | **absent** as a fingerprint | — | — | No argument or result fingerprint | Capture: keyed hash of the sanitized args and the result (§3 warning) |
| Harness interventions, shadow vs enforce (5.4) | `rule` receipts `rule:mode:verdict` (`N:.../rules.py:174-176`); enforce returns `{"action": "block"}` | **available**, I C R. 11 rule receipts 2026-12-15 | 7 d | `opaque(session)`, `opaque(turn, call, rule)` | No link to the agent's next action or the final outcome; rule revision = plugin version only | Capture: the intervention event with a rule revision ref; the next tool call/outcome is joined offline by turn order |
| Goal-mode outcome (5.4, 5.5) | `state_meta['goal:<session>']`: `GoalState.last_verdict`, `last_reason`, `turns_used` (`A:hermes_cli/goals.py:530-560`); terminal stops as `blocked` event reason prefixes (`N:.../autonomy.py:18-22`) | **partial**, U I R | Overwritten every turn | Per session | **Per-turn judge verdicts are not kept**, only the last one | Capture: a goal-verdict event per turn from the pilot-turn view (verdict + turns_used; no reason text) |
| Approval / human input (5.5, 5.6) | `human_requests(kind, state, outcome, answered_by_kind, answered_via, created_at, answered_at, expires_at, session_id, call_id)`; `pre_approval_request`, `post_approval_response` (choice), `on_human_input_*`, `on_session_prompt_settled` | **available**, U I C R. 113 rows: `deny`, `once`, `timed_out`, `withdrawn`, `submitted` kept distinct | 90 d (with session prune) | `session_id` + `call_id` → tool call | `prompt` holds content; no scope field beyond pattern keys | Reference by `request_id`; never infer acceptance from silence (expired ≠ denied is native) |
| Board decisions / human review (5.5, 5.6) | `task_comments(author, created_at)`; `review_requested`, `request-changes`, `reopen-review`, `unblocked`, `assigned` events | **partial**, U I R. Comments in use; no review verdict observed on `neo` yet | Comments stay; events GC'd after done+30 d | `task_id`, `run_id` | The comment author is a free string; no "correction of run X" link | PR 3 adds a target ref in its decision comments; capture references the comment id |
| Task body revision (5.5) | `edited` event payload has `fields` names only; the body is overwritten | **absent**, U I R | — | — | The initial acceptance criteria are lost after an edit | PR 2a / capture: body hash at create and at each edit (hash only) |
| Verification evidence (5.5) | `kanban_complete` args (harness `has_evidence`), `completed` event (`summary`, `metadata`), `task_runs.metadata`; `completion_contract` + CI; acceptance-card comments | **partial**, U I R | Event GC; runs kept | `task_id`, `run_id` | Self-report, tool success, CI, Box acceptance and human acceptance are not typed | Capture: a typed verification event (kind, verifier class, revision, evidence ref) |
| Delayed outcome / invalidation (5.7) | none native (reopen and comments only) | **absent** | — | — | No "invalidates" relation | Capture: an append-only `invalidated` / `superseded` event referencing the original event id |
| Skill revisions + provenance (8.6) | `~/.hermes/skills/.curator_ledger.jsonl` before/after manifests, content-addressed blobs (`A:tools/skill_ledger.py:1-8,138-172`); `on_skill_lifecycle` (`A:tools/skill_usage.py:486-494`) | **available**, U I C R. Ledger: 220 lines (`hermesbot`), 86 (root) | Ledger has no pruning observed; Curator archives stale skills | Skill name + blob sha256 | No link to the Recovery run that produced it | PR 4 writes the Recovery ref in the skill change; capture references the ledger entry |
| Profile isolation of capture (§7) | Receipts per profile dir (`plugin-data/hermes-bot-harness/<profile>/`), mode 0600 | **available**, I R | — | — | `session_search` can read other profiles (t_036165e0) | Capture stores ids/hashes from its own profile only; no cross-profile content |
| Capture loss visibility (§6) | Harness queue `maxsize=256`; `queue.Full` → **silent drop** (`N:.../__init__.py:53,70-76`); persist failure only logs the exception type (`:57-67`) | **absent** counters | — | — | Loss is not observable | Capture: dropped/failed counters exposed in health |

### A.2 What is retained, lossy, deduplicated, redacted, truncated or deleted

- **Receipts (operational, keep as is).**
  - TTL is 7 days (`N:.../receipts.py:10`). Expired rows are deleted on every insert (`:61`).
  - Rows are capped at 10 000, oldest first (`:11`, `:69-70`).
  - Dedupe is `UNIQUE(dedupe_key)` with `ON CONFLICT DO NOTHING` (`:46`, `:63-65`), where
    `dedupe_key = sha256(json[source, account, cursor])` (`N:.../__init__.py:108-113`).
  - Tool receipts dedupe on (session, turn, call), so a repeated call id is dropped.
  - The `autonomy-run` receipt is one per (session, run), not one per turn.
  - The manifest receipt is one per distinct manifest per session.
  - Measured: 3879 rows spanning exactly 7.0 days, so the TTL is actively trimming. `github_cursor` alone is
    ~240/day; tool receipts range 8-994/day. The 10k cap is not yet binding, but the inputs share one budget.
- **Opaque ids** are **unkeyed** `sha256` of JSON parts (`N:.../receipts.py:14-16`). They are deterministic and
  recomputable from native ids (good for joins). Because they are unkeyed, anyone holding the native ids can
  confirm them, so treat them as sensitive. Short or low-entropy inputs (board names) are guessable.
- **Redacted / not stored:**
  - Receipts never hold message, argument or result content (`N:.../rules.py:3-5`).
  - Rule details shown to the Agent's gate go through the Agent's redactor (`rules.py:83-110`).
  - `post_api_request` drops the raw response, bounded by `HERMES_PLUGIN_PAYLOAD_MAX_CHARS` 50 000
    (`A:agent/api_request_hooks.py:51-57`).
- **Native content that exists (capture must not copy it):**
  - `messages.content`, `reasoning*` columns (private reasoning: must never be captured), `system_prompts.prompt`.
  - `human_requests.prompt`, `task_comments.body`, `tasks.body`/`result`.
  - `worker_result.last_output`, `completed.summary`, `blocked.reason`.
- **Lossy (overwritten in place):**
  - `GoalState.last_verdict` / `last_reason` (per-turn verdicts lost).
  - Task body on `edit` (only field names logged).
  - `tasks.consecutive_failures`, `last_failure_error`, `current_run_id`.
- **Deleted:**
  - `kanban gc` deletes `task_events` of done/archived tasks older than 30 d, except `decomposed`
    (`A:hermes_cli/kanban_db.py:3972-3984`). It is a manual CLI; no scheduled run was found (crontab, user timers,
    Hermes cron: 0). `task_runs` and `task_comments` are not deleted by it.
  - Session prune: `sessions.auto_prune`, 90 days, vacuum (config; prune itself is source only,
    `A:hermes_state.py:510-520`).
- **Survives compaction:**
  - In-place compaction soft-archives the old rows (`active=0`, `compacted=1`, searchable).
  - A non-in-place compaction starts a new session and `post_compaction` carries `old_session_id`.
  - Tool call uids stay on the archived rows. 14 791 inactive and 8158 compacted rows are retained in `hermesbot`.
- **Joinable ids:**
  - `tasks.id`, `task_runs.id`, `task_events.id/run_id`.
  - `owner_admitted.session_id` → `sessions.id` (verified).
  - `sessions.parent_session_id`, `messages.tool_call_uid`, `human_requests.session_id` + `call_id`.
  - Harness receipts join only through recomputed `sha256`.
- **Cannot be reconstructed later:**
  - Per-turn goal verdicts.
  - Earlier task body revisions.
  - Per-API-call token and context sizes, which are kept only as session totals.
  - Which plugin/memory context was injected into a given call.
  - Whether a tool result was truncated or transformed.
  - Tool result classes beyond ok/error.
  - The run→session pair after `kanban gc`.
  - Receipts after 7 days.
  - Dropped receipts (never counted).
- **Never exposed by the runtime (to plugins):**
  - The model's hidden reasoning is exposed but must not be captured.
  - Per-call retrieval candidate ids when mem0 recall is off.
  - The judge's prompt (only verdict/reason).
  - A permission-denied status distinct from error (`status` is ok/error only, `A:tools/calls.py:77-92`).

### A.3 Extension points usable without a core patch

All are plugin hooks registered with `ctx.register_hook(name, cb)`. The list is at
`A:hermes_cli/plugins.py:115-190` and timeouts at `A:hermes_cli/plugins_dispatch.py:39-61`.

| Hook | Gives (kwargs) | Fire site | Notes |
|---|---|---|---|
| `pre_llm_call` | `session_id`, `task_id`, `turn_id`, `parent_session_id`, model, history | `A:agent/turn_context.py:938-952` | Bounded; return value is injected context (spill if oversized) |
| `pre_api_request` / `post_api_request` | provider, model, `api_request_id`, `api_duration`, first-chunk time, `finish_reason`, `usage` (token buckets), `context_length`, `message_count` | `A:agent/turn_response_intake.py:78-110` | Bounded, fail-open |
| `pre_tool_call` | tool, args, ids | `A:tools/calls.py` | **Fail-closed on timeout**: keep capture out of it, or make it O(1) |
| `post_tool_call` | tool, args, result, ids, `duration_ms`, `status`, `error_type`, `error_message`, `middleware_trace` | `A:tools/calls.py:113-118` | Bounded |
| `transform_tool_result` | tool, args, result, ids | `A:tools/calls.py:354` | Transformer; observe only |
| `post_compaction` | `old_session_id`, `kind`, `reason`, token counts, `messages_removed` | `A:agent/compaction_events.py:247-249` | Runs inside the compaction lease; keep fast |
| `post_llm_call`, `on_session_end` | turn exit (`completed`, `failed`, `interrupted`, `turn_exit_reason`), review signals | `A:agent/turn_finalizer.py:504-515,912-926` | Bounded |
| `subagent_start` / `subagent_stop` | parent/child sessions | `A:agent/subagents/results.py:382` | `subagent_stop` runs on the caller thread |
| `pre_approval_request` / `post_approval_response` | command, pattern keys, surface, `choice`, `decided_by` | `A:approval/gate.py:1217-1221`, `A:approval/prompt.py:242-375`, `A:approval/smart.py:244-247` | Observers |
| `on_session_prompt` / `on_session_prompt_settled` | `session_id`, kind, `prompt_id`, generation (params force-redacted) | `A:gateway/session_prompt_hooks.py` | Observer |
| `on_skill_lifecycle` | action, skill, provenance, `task_id`, `session_id`, use counts | `A:tools/skill_usage.py:486-494` | |
| `kanban_task_claimed` / `completed` / `blocked`; `on_kanban_worker_spawned` / `exited` / `stale_claim`; `on_kanban_task_updated` (field names only); `on_kanban_dispatch_tick` | `task_id`, board, assignee, `run_id`, profile; `exit_kind`, `outcome`, `retry_status` | `A:hermes_cli/kanban_db.py:2702` and others | After commit; observers. `claimed` and `worker_*` fire in the **dispatcher** (default profile gateway), `completed`/`blocked` in the worker |
| `agent_loop_stopped` | `session_key`, reason | `A:gateway/run_agent_cache.py:580` | Stop evidence for PR 2a |

### A.4 Measured volumes

Rows are counts only, taken on the Box on 2026-12-16.

| Source | Volume |
|---|---|
| `hermesbot` messages | ~455/day over the last 7 days, of which ~209/day are tool rows. 20 819 rows total; `state.db` is ~200 MB |
| `hermesbot` sessions | 1724 in 7 days (1687 cron, 21 oneshot, 15 kanban, 1 local) |
| Harness receipts (`hermesbot`) | 250-1240/day (mean ~550). 3879 rows / 7.0 d. Tool before+after: 8-994/day |
| `neo` board | 207 events and 11 runs in its first day (setup-heavy) |
| `neo-pilot` board | 54 events, 6 runs |
| Root board | 1301 events over ~100 days (~13/day); heartbeats are 55% |
| Human requests | 113 total |
| Skill ledger | 220 entries (`hermesbot`) |

**Sizing note.** A capture log of ids, hashes and counts at ~1 KB/event:
- tool events ~200/day plus run/turn/intervention events ~50/day comes to well under 1 MB/day per profile;
- 90 days of that fits in < 100 MB.
