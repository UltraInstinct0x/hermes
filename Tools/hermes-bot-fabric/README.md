# hermes-bot-fabric (box plugin)

Moved from hermes-bot-app@c2862193 on 2026-12-09.

Leaves a durable trace when a Hermes session **ends or is compacted**, without relying on the agent
remembering to. One cheap auxiliary-model call distils the recent conversation into

1. **one vault session note**, `(020) Sessions/<agent-id>/<YYYY-MM-DD>-<slug>.md`, in the vault's own format
   (frontmatter `agent`, `date`, `tags`, `relates-to`; body *What was decided / What changed / What is next*;
   wikilinks; distilled, never dumped). A second distillation of the same slug on the same day is appended as
   a dated `## Update` block, never a duplicate file and never a rewrite of hand edits.
2. **a few durable facts for mem0** (`user_id` from the profile's mem0 config, `agent_id` = the profile name):
   facts, preferences and decisions about the user, not progress logs. Sent with `infer: true` so mem0 can merge
   near-duplicates; the fact text is untouched and the back-reference to the vault note travels in the entry's
   `metadata` (`session_note: <slug>`, `source: fabric-plugin`, `session_note_date`, optional `tag`). If mem0's
   extractor answers with a 5xx the facts are stored verbatim (`infer: false`) instead of being lost
   (`mem0_infer: false` forces verbatim). Checked on the self-hosted API: metadata is stored and returned by both
   list and search.

A profile-local plugin for Hermes Agent 0.21.x. No core change, no tools, observer hooks only.

## Events (read from `hermes_cli/plugins.py` `VALID_HOOKS` and the hooks docs)

| Signal | Hook | Notes |
| --- | --- | --- |
| session end | `on_session_finalize` | CLI/TUI close, gateway reset (`old_session_id`), gateway shutdown |
| compaction | `pre_auxiliary_call` with `aux_task == "compression"`, first attempt only | the only plugin-visible compaction signal. The gateway file event `session:compress` exists, but only gateway turns set `event_callback`, so `hermes serve` (the app's chat) never fires it. The payload carries the transcript being summarised; this plugin never reads it, it reads the messages from `state.db` instead |
| periodic checkpoint | `on_session_end` | fires after **every turn**, not at the end of a session, so it is used only as a turn counter: with `checkpoint_every_turns: N` (default 0 = off) a session is queued for distillation after N substantive turns since its last distillation. Cost per turn is a dict increment; the first turn of a session in a process seeds the count from `state.db`. Same gates as every other trigger: the high-water mark, `min_turns`, the daily cap |

There is no "compaction finished" plugin hook. Compaction rotates the session (`end_reason = compression`,
a child row) or compacts in place; either way the messages already in `state.db` are what gets distilled, and a
per-session high-water mark keeps later runs from repeating them.

The hook handlers do almost nothing on the agent's thread: they write a tiny spool item and wake one short-lived
worker thread that exits when the queue is empty. No idle sweep, no timer.

## Write discipline (done by code, not by the model)

- **Update before create**: a note is written to, in this order, the note this session already wrote to, today's
  note with the same slug, the newest earlier note with the same slug, or the best `gbrain search <title>` hit
  among this agent's `020-sessions/<agent>/` notes scoring at least `concept_min_score` (80) percent. Only when
  none exists is a new `<date>-<slug>.md` created. An update is a dated `## Update <date> <time> (session <id8>)`
  block. gbrain missing or failing only logs `concept gbrain_failed` and creates.
- **Size**: a new note, and each update block, is at most 1500 characters (trailing bullets are dropped).
  Frontmatter also carries `title`, `profile` and `session` (last 8 characters of the session id).
- **mem0**: before adding, each fact is searched among this agent's memories; a near-identical one (word-set
  Jaccard >= 0.8, not mem0's score, which ranked an exact repeat at 0.51 and a paraphrase at 0.90) gets a
  `[confirmed <date>]` marker in place (`PUT /memories/<id>`) instead of a duplicate.
- **Voice**: `on_compaction: false` leaves only the session-end action (no work during a call).

## Guard rails

- **Window vs checkpoint size**: one distillation reads the newest `max_messages` (40) messages. A checkpoint
  every 40 turns spans about 80 messages, so raise `max_messages` (up to 200; `max_chars` still caps the input)
  or lower `checkpoint_every_turns` to keep the whole span.
- **Trivial sessions skipped**: fewer than `min_turns` (4) substantive user turns (not slash commands, not
  automated `[Proactive check-in]`/cron lines) in the window after the high-water mark; sources `cron`,
  `kanban`, `oneshot` skipped.
- **Idempotent**: `<profile>/fabric/ledger.json` holds, per session id, the last distilled message id. The same
  messages are never sent twice; a re-run says `nothing_new`.
- **Cost cap**: at most `max_per_day` (20) model calls per local day, one call per distillation, input the newest
  `max_messages` (40) user/assistant messages clipped to `message_clip` (1500) and `max_chars` (12000) in total.
  The call is `ctx.llm.complete_structured(task=<aux task>)`, stateless, no model or provider override.
- **Redaction before the call**: Hermes' `agent.redact.redact_sensitive_text(force=True)` when importable, plus an
  always-on conservative regex set (keys, tokens, JWTs, bearer, passwords, URL credentials, emails, long hex/blobs,
  private keys). Tool calls and tool outputs never reach the model (only `user` and `assistant` text); long code
  blocks are dropped.
- **Never raises, degrades to a spool**: vault directory missing or mem0 down leaves a 0600 file in
  `<profile>/fabric/spool/`, retried on the next event, at startup or with `fabric drain`; bounded by attempts (5),
  age (3 days) and count (50). A model failure queues a retry of the whole distillation, with back-off.
- **Content-free log**: `<profile>/fabric/decisions.log` (and the `hermes_bot_fabric` logger, so agent.log) records
  ids, statuses, counts, task, model and token totals through an allow-list of scalar fields. Never message text,
  note text, facts, provider errors or paths.
- **No recursion**: the plugin's own aux call can never be mistaken for a compaction.

## Install (per profile)

Copy this folder to `<profile>/plugins/hermes-bot-fabric`, then in that profile's `config.yaml`:

```yaml
plugins:
  enabled: [hermes-bot-fabric]
  entries:
    hermes-bot-fabric:
      llm:
        allow_task_override: true     # lets the plugin use a built-in aux task slot
      settings:
        task: title_generation        # any built-in aux slot; NOT `compression` unless you accept the guard
        vault_dir: /home/ubuntu/vault-write/(020) Sessions
        vault_agent_id: hermesbot     # default: the profile name; the Mac profiles set their own
        timezone: Europe/Istanbul
        # checkpoint_every_turns: 40   # 0 (default) = off
        # min_turns: 4  max_per_day: 20  max_messages: 40  max_chars: 12000  mem0: true  mem0_infer: true
        # skip_sources: [cron, kanban, oneshot]  extra_tags: []
        # on_compaction: true  concept_search: true  concept_min_score: 80  fact_dedup: true
```

Gateway/serve processes load plugins at start: restart the unit after enabling.

## Operator CLI

```
hermes -p <profile> fabric status
hermes -p <profile> fabric run <session-id> [--dry-run] [--tag fabric-plugin-test]
hermes -p <profile> fabric drain
hermes -p <profile> fabric verify <slug>
```

`run` is the same code path a session end or compaction takes, so it doubles as the proof and as a backfill.
It prints ids, counts and statuses only.

## Tests

```
uvx --python 3.12 pytest -q        # in this folder; no Hermes, no network
```

Layout: `core.py` (pure), `adapters.py` (state.db read-only, vault, mem0 REST, ledger, spool, log), `runtime.py`
(wiring), `cli.py`, `tests/` (fakes: a real sqlite file, a tmp vault, a fake model, a fake mem0).

## Open items

- **Language**: notes and facts are written in the language of the conversation. The vault and mem0 should move to
  ONE language later; that is an owner decision, not built.
- **Decay** (recency-weighted retrieval, a periodic gardener that proposes stale or duplicate memories) is a
  separate task and is not part of this plugin.

## Rollback

Remove `hermes-bot-fabric` from `plugins.enabled` (or restore the `config.yaml.bak-fabric-*` backup) and restart
the unit. Notes already written stay in the vault; mem0 entries carry `[session note: <slug>]` for cleanup.
