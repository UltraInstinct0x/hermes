# hermes-bot-companion (box plugin)

Moved from hermes-bot-app@c2862193 on 2026-12-09.

Policy and operator controls for proactive Hermes. A profile-local plugin for the
Hermes Bot profile (Hermes Agent 0.21.x), written to replace the Telegram-bound `proactive-primary`.
No Telegram, no UI surface, no hermes-agent core change. Design and the root cause of the old plugin
never dispatching: [DESIGN.md](DESIGN.md).

**Start here: [WORKING-PATH.md](WORKING-PATH.md)**: how a signal becomes a message the owner notices, every
gate and log line, how to test it for free, and the failure modes we have measured.

For current scheduling and cutover, see the [S35 native cron runbook](../../docs/harness-shadow-pilot.md#s35-native-cron-cutover).
The Companion runtime below is the legacy manual implementation; the plugin no longer schedules it.

## Legacy wake behavior

**Open issues** come first: a short list of unsettled questions (written by `hermes companion issue`, the
`companion_issue` tool, or automatically when a routine fails). When one changes or is resolved the bot
tells the owner within the active hours, without the idle wait and without the worth-waking review; if its
reply is empty anyway, the Companion posts the change itself as one plain line. Routine results (what the
cron jobs found) feed the review and the check-in prompt. A real message is handed to the BFF so a phone
nobody is looking at gets an alert.


After **2 hours** of quiet in the Bot Chat (from the user or the bot) it asks the model whether anything
is worth saying. If yes, it wakes the agent with one internal `[Proactive check-in]` turn: do one safe
reversible thing and report, suggest something, or ask one question. If not, the Bot Chat is left
alone. Each check-in the user does not answer doubles the next wait (2h, 4h, 8h, ... capped at a week);
a reply resets it. Only between **08:00 and 22:00 in the user's timezone**, at most 3 per local day,
never while the bot is mid-turn, never while someone else owns the chat. It never authorizes anything
new: the prompt forbids external messages, spending, credential or permission changes and deletes.

## Surfaces

| Surface | Who | What |
| --- | --- | --- |
| tool `companion_checkin` (toolset `companion`) | the model | `status`, and `set` for settings that make check-ins **quieter** only. Anything looser is refused with the exact command for the user to run |
| tool `companion_issue` (toolset `companion`) | routines, the model | `list`, `open`, `update`, `resolve` an open issue (an update or a resolve is told to the owner) |
| `hermes -p <profile> companion ...` | the operator | `status`, `why` (one sentence), `report --days N` (the why-not funnel), `issue` / `issues`, `test-line` (free end-to-end test), `bind`, `unbind`, `pause`, `resume`, `configure --settings '<json>'` (`--timezone`), `wake`, `appraise` (review-only dry run: one worth-waking call on the real context, nothing claimed or delivered; prints verdict, task, model, tokens) |

Operator-only: bind, enable, widen, `debounce_seconds`, `event_ttl_seconds`, `max_pending`,
`busy_cap_seconds`, `appraise`, `appraisal_task`. Settings: `base_minutes` (1-1440, or `level` less/normal/more =
240/120/60), `active_start`, `active_end`, `timezone` (IANA, `""` = UTC), `paused_until` (`""`, `"off"`
or an ISO time with offset), `max_daily_wakes` (0-12, default 3).

## How a check-in reaches the Bot Chat

Same two lanes as cron `bot-chat` delivery, same order:

1. **Live owner**: the Bot Chat is open in a live session that takes mailbox deliveries
   (`tools.bot_live_delivery.deliver_to_live_owner`, durable, at-most-once). Admission is immediate,
   the receipt is polled on later ticks.
2. **CLI**: nobody owns it: `hermes chat --in ~ -c "Bot Chat" -Q --query-file ...` as the profile, once,
   never replayed after a timeout.

If something owns the Bot Chat but cannot take a mailbox delivery, nothing is written and no budget is
spent; it is retried on a later tick. A no-turn `notice` lane can be added without touching the runtime:
`runtime.lanes.register(lane, first=True)`.

## Install (not done by this repo; needs the owner's go on the box)

Profile-local, for `hermesbot`. Do **not** run it before reading "Cutover".

```sh
P=~/.hermes/profiles/hermesbot
cp -R Tools/hermes-bot-companion        $P/plugins/hermes-bot-companion      # plugin
hermes -p hermesbot plugins enable hermes-bot-companion
hermes -p hermesbot companion configure --timezone Europe/Istanbul
hermes -p hermesbot companion bind          # needs a Bot Chat to exist (open the bot in the app once)
hermes -p hermesbot companion resume
hermes -p hermesbot companion status
```

The tool's toolset is `companion`; if the desktop session does not
offer it, enable it for that platform with `hermes -p hermesbot tools enable companion --platform <p>`.

### Cutover from `proactive-primary`

The old hook (`hooks/proactive-primary`) stamps the same marker file. Disable the old plugin first
(`plugins disable proactive-primary`) and remove `$P/hooks/proactive-primary`. Follow the native cron runbook.
The old state (`companion/proactivity/proactivity.sqlite3`, `ledger.json`) is left in place and ignored:
this plugin keeps its own `companion.json` and `heartbeat.json` there. Telegram is a separate decision.

## Logging: what happened and why

Every decision is appended, as one JSON line, to
`<profile>/companion/proactivity/decisions.log` (mode 0600, rotated at 256 KiB, three older files kept:
`decisions.log.1` to `.3`). The same lines go to the `hermes_bot_companion` logger at INFO, so they also
appear in `<profile>/logs/agent.log` as `companion kind=... key=value`. **No message text, prompt, reply,
provider error or secret is ever written**: only allow-listed fields, short scalars; replies by length.

```sh
P=~/.hermes/profiles/hermesbot/companion/proactivity
tail -n 40 $P/decisions.log | jq -c .
jq -c 'select(.kind=="delivery" or .kind=="wake_claimed" or .kind=="wake_skipped")' $P/decisions.log
grep ' companion ' ~/.hermes/profiles/hermesbot/logs/agent.log | tail      # same lines, no jq needed
jq -r '[.ts,.kind,(.reason//""),(.status//""),(.lane//"")]|@tsv' $P/decisions.log   # one line per event
```

| `kind` | When | Useful fields |
| --- | --- | --- |
| `armed` | the gateway process started beating (once per process) | `profile`, `pid` |
| `decision` | the verdict **changed** (`wait`/`not_due`, `quiet_hours`, `budget`, `debounce`, `busy`, `wake`/`due`); idle ticks are not repeated | `action`, `reason`, `retry_at`, `nudges`, `elapsed_s` |
| `events_admitted` | a memory or cron-definition change became an event | `count` |
| `lane_blocked` | a wake was due but no lane could write (`busy_elsewhere`, `unavailable`); no budget spent | `reason`, `trigger` |
| `appraisal` | the worth-waking review ran | `useful`, `verdict_action`, or `reason` (`no_evidence`, `error` plus `detail` = exception class) |
| `wake_skipped` | review said no (`not_worth_waking`) or failed (`appraisal_error`); back-off advanced, daily budget untouched | `reason`, `trigger`, `nudges` |
| `wake_claimed` | budget spent and schedule advanced, delivery follows | `wake_id`, `lane`, `trigger` (`due` or `operator_request`), `wakes_today`, `verdict_action` |
| `delivery` | the lane's outcome: `settled`, `silent`, `accepted` (live owner settles later), `failed`, `uncertain` | `wake_id`, `lane`, `status`, `delivery_id` (the receipt), `detail`, `reply_len`, `silent` |
| `policy_changed`, `bound`, `unbound`, `operator_wake_requested` | operator actions | `changed` (setting names, not values) |

A `wake_claimed` with no `delivery` line after it was lost to a restart; `status` shows it as `uncertain`
and it is never retried. `hermes -p <profile> companion status` stays the "right now" view. The newer kinds
(`issue`, `issues_told`, `wake_released`, `wake_dropped`, `wake_lost`, `appraisal_fail_open`,
`quiet_explained`, `explain_pending`, `push`, `test_line`) are listed in [WORKING-PATH.md](WORKING-PATH.md).

## Tests

```sh
cd Tools/hermes-bot-companion && python3 -m pytest      # no Hermes needed
```

`pytest.ini` uses `--import-mode=importlib` (the plugin directory is a package with relative imports);
`tests/support.py` loads it as `hermes_plugins.hermes_bot_companion` exactly like the Hermes loader, and
the lanes, model and chat store are fakes. The pure core (`core.py`, `appraisal.py`) is tested without
files or clocks.

## Upstream sync (report only)

`scripts/sync-alans-way.mjs` lists commits of `capthvnsen/alans-way-agents` since
`UPSTREAM.json:last_synced_sha`, says which ported files and ideas changed and prints a short report. It
never merges or copies code. Exit 10 = a ported file changed, 0 = nothing to do. After you port by hand:
`node scripts/sync-alans-way.mjs --mark-synced HEAD`.

Suggested weekly cron entry (**documented, not installed**; run where this repo is checked out and `gh`
is logged in, mail goes to `MAILTO`):

```cron
MAILTO=you@example.invalid   # your personal address
17 6 * * 1  cd /path/to/hermes-bot-app && node scripts/sync-alans-way.mjs || [ $? -eq 10 ]
```

(`|| [ $? -eq 10 ]` keeps the exit-10 "changed" case from reading as a cron failure while still mailing the
report; any other exit code is an error and mails stderr.)

## Running the review on a cheap auxiliary model

The worth-waking call is one stateless `ctx.llm.complete_structured` call (prompt caching does not apply).
By default it uses the main model. Set the operator-only `appraisal_task` to a built-in auxiliary task slot
(for example `approval`) and the call is routed through that slot's provider and model instead:

```
hermes -p hermesbot companion configure --settings '{"appraisal_task": "approval"}'
```

The host only honours it when `plugins.entries.hermes-bot-companion.llm.allow_task_override: true` is set in the
profile config (otherwise the call fails closed and the check-in is skipped as `appraisal_error`). `""` (the
default) keeps the main model. The model tool cannot change it. `hermes companion appraise` runs the review once
without waking anything, and `decisions.log` records `task`, `model` and `tokens` for every appraisal.
