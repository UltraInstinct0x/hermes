# hermes-bot-harness

Moved from hermes-bot-app@c2862193 on 2026-12-09.

S35's harness for the `hermesbot` profile (wakes, receipts, the Twenty feed, the execution rules), plus one
read-only dashboard route for Hermes Neo's Tasks feed. The hooks, rules and pilot deploy are described in
`docs/harness-shadow-pilot.md` and `Box/scripts/deploy-harness-pilot.sh`; this README covers the route.

## Cron run outcomes for Tasks

Hermes records what each cron run did with its result in the profile's execution ledger
(`<profile home>/cron/executions.db`, column `delivery_outcome`, `cron/executions.py` at `eb729a56`). Its own
runs route answers only `status` and `error`, so Neo can't say "Sent you" or "Couldn't send". `dashboard/` adds
one route that reads the ledger, `cron/jobs.json` and the run sessions' admissions in `state.db`, all
read-only, and answers a few fields per run.

### Route

Mounted by `hermes serve` under `/api/plugins/hermes-bot-harness/`, behind the dashboard's auth (the same
middleware as every other plugin route). Through the BFF it is an ordinary `/api/*` request.

`GET runs?bot=<profile>&since=<epoch seconds>&limit=<n>`

| Query | Meaning |
|---|---|
| `bot` | The profile, as Hermes names it (`default` is the root home). Default `default`. Not `profile`: the gateway takes `?profile=` on plugin routes and sends the request to that profile's own plugin host (`hermes_cli/web_server_plugin_profiles.py`), where this plugin isn't enabled. |
| `since` | Runs claimed at or after this instant. Default two days ago; at most seven days back. |
| `limit` | Newest runs first, 1 to 200. Default 50. |

Answer: `{ok, bot, since, limit, runs, jobs}`, with `Cache-Control: no-store`.

| `runs[]` field | Source | Meaning |
|---|---|---|
| `execution_id` | `executions.id` | The ledger row |
| `job_id` | `executions.job_id` | The routine |
| `session_id` | `state.db` `session_admissions` (`principal_id='cron-owner'`, `request_id='cron:<job>:<execution>'`) | The run's first session, as Hermes' runs route lists it; `null` for a run with no session or from before the unified runtime (`cron_<job>_<time>` sessions) |
| `status` | `executions.status` | `claimed`, `running`, `completed`, `failed`, `unknown`, `cancelled`, `missed` |
| `delivery_outcome` | `executions.delivery_outcome` | See below; `null` while running, or on a ledger that predates the column |
| `started_at` | `started_at`, else `claimed_at` | Epoch seconds |
| `finished_at` | `finished_at` | Epoch seconds, or `null` |

| `delivery_outcome` | What happened (`cron/scheduler_bookkeeping.py` `_classify_delivery_outcome`) |
|---|---|
| `queued` | Handed to the delivery queue; the drain hasn't settled it yet |
| `delivered` | Reached a target (Telegram, Discord, Bot Chat, app push…) |
| `failed` | The send failed (the queue's `unknown` is booked `failed`) |
| `suppressed` | Nothing sent: the Bot answered `[SILENT]`, every target muted it, **or the job delivers `local`** |
| `suppressed_acked` | A failure notice held back for an acknowledged incident |
| `not_configured` | `deliver: origin` with nowhere to deliver to |

| `jobs[]` field | Meaning |
|---|---|
| `job_id` | The routine |
| `set_by_bot` | The job carries an `origin`: the cron tool stamps it from the chat a Bot made it in (`cron/job_args.py` `_origin_from_env`). The dashboard and the CLI never do. A Bot's job made from a surface that can't take a later message (the API server, so the app's own chats) has no origin either, and reads `false`. |
| `local_only` | The job's deliver lane is `local`: its runs are booked `suppressed` whatever the Bot said, so `suppressed` there doesn't mean it stayed quiet. |

`jobs` lists every job in `jobs.json` (at most 200, the runs' jobs first), so a follow-up that hasn't run yet is
there too.

Nothing else leaves the box: no prompts, output, errors, delivery targets or origin chat ids.

| Status | When |
|---|---|
| 400 | `bot` isn't a valid profile name |
| 404 | No such profile; or the plugin isn't in the root's `plugins.enabled` (Hermes' own "Plugin not found") |
| 422 | `since` or `limit` isn't a number |
| 503 | The ledger, `state.db` or `jobs.json` couldn't be read (locked past 2 s, damaged); the detail names the error type only |

A profile that never ran a routine answers empty lists.

### Reading without writing

SQLite opens with `mode=ro` and `PRAGMA query_only`, with a 2 s busy timeout; `jobs.json` is read as a file
(8 MiB cap). No Hermes helper is called: `cron.executions._connect` and `cron.jobs.load_jobs` create
directories and migrate schemas. A missing ledger, table or column reads as no runs or `null`, not an error.

### Why here

Dashboard routes mount only from the root's `~/.hermes/plugins/<name>/dashboard/`, and only for a plugin in the
root's `plugins.enabled`. The harness's gateway hooks stay off there: `register()` returns at once unless the
profile is `hermesbot` with its home at `profiles/hermesbot` (`test_enabling_the_plugin_in_the_root_arms_no_hooks`).
So the root copy only serves this route, and `hermesbot` keeps loading its own copy from its profile's
`plugins/`. Two copies are installed from this folder: keep them on the same commit.

## Items the chat already settled

S35 §4: Needs You items close themselves. For the pilot profile the plugin registers one short system prompt
section, `hermes-bot-open-items` (`OPEN_ITEMS` in `__init__.py`): when the chat already answered or settled an item
the Bot raised, the Bot closes it with the tool that owns it. A Board card gets `kanban_comment` and
`kanban_unblock` (or `kanban_complete`), a phone change `cancel_change` (`hermes-bot-phone`), a widget request
`widget` resolve with state `elsewhere`. Approval and clarify prompts hold a live turn and close with it, so there
is nothing to say about them. Like any section, it is frozen into a session's prompt when the session starts and
rendered again at each compaction: a chat already running gets it at its next compaction or `/new`.

## Install the route (Goku runs these)

Nothing here is deployed by the PR. Restarting `hermes-serve-desktop` is Goku's call; do it when no call or turn
is running.

1. Copy the plugin to the **root** home, not a profile (`<box>` is the box's SSH name):
   ```sh
   rsync -a --delete --exclude tests --exclude pytest.ini --exclude eval Tools/hermes-bot-harness/ <box>:~/.hermes/plugins/hermes-bot-harness/
   ```
   The `hermesbot` pilot copy under `~/.hermes/profiles/hermesbot/plugins/` is untouched: it is deployed with
   `Box/scripts/deploy-harness-pilot.sh` as before.
2. Enable it: back up `~/.hermes/config.yaml`, then add `- hermes-bot-harness` under `plugins.enabled`.
3. Restart `hermes serve` so it mounts the route: `systemctl --user restart hermes-serve-desktop.service`.
   `hermes-gateway.service` needs no restart; when it next restarts it loads the root copy for the default
   profile, where `register()` arms nothing.
4. Check (read-only):
   ```sh
   (set -a; . ~/.secrets/hermes-serve.env; curl -s -H "X-Hermes-Session-Token: $HERMES_DASHBOARD_SESSION_TOKEN" \
     "http://127.0.0.1:<serve port>/api/plugins/hermes-bot-harness/runs?bot=hermesbot&limit=5")
   ```
   It should answer `ok: true` with the latest runs. Then open Tasks in Neo.

Rollback: remove it from `plugins.enabled`, restart `hermes-serve-desktop`. Neo then gets a 404 and its Tasks
feed reads exactly as before (the reply's first line, the client-side `[SILENT]` check).

## Work routing

`work_routing` (off unless enabled) adds the `work-routing` skill and two tools, `work_promote` and
`work_continue`, to the pilot profile `hermesbot`. They turn work that must outlive the chat into
one Kanban card on the Board named in the setting, continue it from any authorised chat by its
`tasks.id`, and record promotion lineage in the card's own task events (`work_promoted`,
`work_child_linked`, `work_promotion_outcome`). See `docs/board.md` §4.1 and
`skills/work-routing/SKILL.md`.

Settings live under `plugins.entries.hermes-bot-harness.settings.work_routing`:

| Key | Meaning |
|---|---|
| `enabled` | `true` arms the tools, the skill and the completion hook. Anything else arms none of them |
| `board` | Board slug new cards go to; `boards` may list several allowed slugs |
| `profiles`, `workers` | Profiles allowed to call the tools, and worker profiles a card may be assigned to |
| `tenants` | Allowed tenants; empty means tenant scope is not enforced |
| `workspace_roots` | Absolute directories a `dir` or `worktree` workspace path must sit under; without any, a workspace path is refused |
| `goal_max_turns` | Upper bound for `goal_mode` cards (at most 20) |

Creates serialize under one harness lock per Board (`<kanban home>/plugin-data/hermes-bot-harness/
work-routing/locks/`) because the gateway checks `idempotency_key` outside its write transaction.

Rollback: set `work_routing.enabled: false` (or remove the setting) and restart the gateway. The
tools, skill and hook are not registered; PR 1's observation hooks and receipts are untouched,
and promoted cards stay on the Board.

## Experience capture (PR 1b)

`experience` is off by default. When enabled for `hermesbot`, the plugin records a content-free
`experience.sqlite3` beside its receipts for authorized Board tasks: ids, keyed HMAC fingerprints,
counts, result classes, provenance classes and permissions. It never stores prompt bodies, tool
results, messages, hidden reasoning or secrets. The contract and design are in
`docs/neo-experience-capture.md`; the code is `experience.py` (stdlib only, also a CLI).

Settings live under `plugins.entries.hermes-bot-harness.settings.experience`:

| Key | Meaning |
|---|---|
| `enabled` | `true` arms capture plus the additive observer hooks. Anything else arms nothing |
| `boards` | Board slugs capture may read and record; defaults to `kanban_board` when omitted |
| `retention_days` | Age limit, default 180 days |
| `max_bytes` | Store size cap, default 200 MB per profile, oldest events removed first |
| `queue_size` | Bounded in-memory submit queue, default 512 |

Capture is lazy: no store or key exists until the first event arrives. Files live in
`<hermes root>/plugin-data/hermes-bot-harness/<profile>/` (`experience.sqlite3`, `experience.key`,
mode 0600) and `experience.key` belongs to that profile only. Deleting the key makes every stored
fingerprint unjoinable (crypto-shred).

Operators read health, prune or delete with the module CLI (the receipt store is not touched):

```sh
python experience.py health --store <root>/plugin-data/hermes-bot-harness/hermesbot/experience.sqlite3
python experience.py prune --store <path> --profile hermesbot --retention-days 180 --max-bytes 209715200
python experience.py delete --store <path> --profile hermesbot --task t_a7431369
python experience.py delete --store <path> --profile hermesbot --before <epoch seconds>
```

Health reports stored, deduped, rejected, dropped, failed, saturation, queue depth, events and
bytes. The same counters persist in the store's `capture_health` row on close and on prune.

Rollback: set `experience.enabled: false` (or remove the setting) and restart the gateway so the
hooks unregister. Then remove `experience.sqlite3` and `experience.key` for that profile. The PR 1
hooks, receipts store and Board state stay as they were; the receipt TTL (7 days) and 10k row cap are
unchanged.

## Vault projection (PR 5)

`projection.py` (stdlib only, also a CLI) projects a Board's non-archived cards into one
marker-bounded checklist section in the Vault note of its project: fixed order by task id, task id,
state and an evidence link carrying the task, run and event ids. The target is resolved per Board,
read-only, from Hermes's projects store (`projects.board_slug` and `project_folders`): the
project's linked folder under `projection.vault_root` when it has one, else
`(600) Work/Projects/<project slug>/BOARD.md`, else `(600) Work/Projects/_boards/<board slug>.md`
for a Board with no project. The Vault root `BOARD.md` is never written, several Vault folders on
one project refuse and name them, and paths that resolve outside the Vault root (including `..`
and symlink escapes) refuse. A missing note is created with the Vault frontmatter (`tags`,
`created`, `updated`) and a one-line header linking the Board; the projection still owns only the
marker-bounded section.

It reads Board `task_events` through a cursor kept in the harness data dir, and never reads task
state back from the Vault. Dry-run is the default and prints the resolved path and why (linked
folder / project slug / no project) above a unified diff without writing anything; writer mode sits
behind `projection.writer: true` (off by default) or the CLI's `--writer` flag. The writer
re-resolves the target, re-reads and hashes the section immediately before writing, aborts when the
hash moved or a missing note appeared, preserves everything outside the markers and skips the write
when the bytes are already identical. `projection.file` is refused: the target comes from the Board's
project.

The full contract, the remaining race window (the Vault has no compare-and-swap) and rollback are
in `docs/neo-tasks.md` §11.

## Tests

```sh
cd Tools/hermes-bot-harness && python -m pytest -q
```

The work-routing tests (`tests/test_work_routing.py`) use the Hermes Agent Kanban database and goal
loop, so the Agent checkout must be importable (`PYTHONPATH=<hermes-agent>`); CI sets it. The
projection tests (`tests/test_projection.py`) use the same Board database for realistic events and
cover the dry-run default, cursor reads, fixed order, replay idempotence, stale revisions, human
edits inside and outside the markers, deleted markers, paths outside the root, a closed service,
rollback, and the project-scoped target: linked Vault folder, project-slug fallback with folder
creation, no-project fallback, several Vault folders refused, `..` and symlink escapes, new-note
frontmatter once, and the read-only projects store. The
experience tests (`tests/test_experience.py`) use synthetic fixtures only and cover the contract,
refollowing one execution by refs, duplicate and repeated-attempt handling, cross-profile and
personal-source taint without content, independent permissions, retention limits, deletion, key
forget, capture failure and saturation, flag-off registration and rollback against receipts.

The route's tests (`tests/test_runs_route.py`) build a ledger, `state.db` and `jobs.json` in a temporary root in
the shapes Hermes `eb729a56` writes; they never read `~/.hermes`. They run with pytest alone (a FastAPI stand-in
goes in when FastAPI is missing); with FastAPI and httpx installed, one more test calls the route over HTTP.

For the opt-in Neo autonomy manifest, native dispatcher tick export, off-box watcher, and Agent
update contract, follow [Neo pilot acceptance](../../docs/neo-handoff.md#neo-autonomy-pr-1-pilot-acceptance-observation-only).
