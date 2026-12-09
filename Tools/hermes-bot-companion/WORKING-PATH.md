# The Companion's working path

How "something happened" becomes "the bot wrote to me and I noticed", where each gate is, what to
read when it stays quiet, how to test it without paying, and the failure modes we have actually seen.
Written 2026-10-13 against the box (`oracle`, profile `hermesbot`) and this repo. Design background:
[DESIGN.md](DESIGN.md); push design history: [PUSH-DESIGN.md](PUSH-DESIGN.md).

## 0. Where we started (measured on the box, 2026-10-06 to 2026-10-13)

`hermes -p hermesbot companion report --days 7` on the old log gives the same numbers as the hand count:

| Step | Count | What happened |
| --- | --- | --- |
| wakes due | 7 | the idle timer said "check in" |
| stopped by the worth-waking review | 5 | the cheap model said `useful=false`; at least 3 of them were real "no" answers (`verdict_action` do/suggest), the other 2 cannot be told apart from a malformed answer in the old log |
| claimed | 2 | |
| 2026-10-10 07:02, CLI lane | 1 | the agent answered `[SILENT]` (reply length 8) |
| 2026-10-13 08:01, live owner lane | 1 | admitted to the mailbox of live session `7d561737`, whose poller had wedged on its own `history_lock` (fork PR #4). The receipt `ac7b0568...json` is still `queued` 10 hours later; the plugin wrote no line when it gave up |
| messages that reached the owner | **0** | |

`busy` (66 entries) was NOT inflated by the deadlock: every busy span lasted 30 to 150 s (one real long
turn hit the 30 min cap). It is the owner chatting. What the deadlock broke was delivery, not the busy gate.

What was missing by design: the review only saw MEMORY.md, USER.md and the last chat lines. What the
routines FOUND (cron output) was deliberately excluded, there was no notion of an open question, a
claimed wake was allowed to end in `[SILENT]`, the iPhone drew the internal check-in prompt as the
owner's own bubble, and nothing ever notified the owner (no desktop notification, no phone push).

## 1. The path, end to end

```
signals ──► observe ──► decide ──► lane gate ──► review* ──► claim ──► deliver ──► settle ──► tidy
(issues,    (30 s tick  (core.     (lanes.       (idle wakes  (budget,  (mailbox   (receipt   (stamp/hide
 routines,   in the      decide)    choose)       only)        back-off  or CLI)    poll or    the prompt
 memory,     gateway)                                          advance)             reclaim)   row)
 chat)                                                                                   │
                                     ┌──────────────── settled with text ◄──────────────┘
                                     ▼                      │ silent / failed / lost (issue wake)
                          push.message.proactive            ▼
                          (BFF → phone alert)       Companion line (notice row, no turn) ──► push
                                     │
         desktop: transcript poll (4 s visible / 15 s hidden) → bot bubble + system notification
         iPhone:  reload on turn end / foreground → bot bubble; APNs alert when no surface is fresh
```

### 1.1 Signals (what can make the bot speak)

| Signal | Written by | Read by | Effect |
| --- | --- | --- | --- |
| **Open issue changed or resolved** | `hermes companion issue ...` (scripts, vault, CRM), the `companion_issue` tool (routines, the agent), routine failures (automatic) | `issues.py`, kept in `companion.json` | **Strong**: wakes with reason `issue_changed`, no review, no `[SILENT]` |
| Routine result | cron (`cron/jobs.json` status + newest `cron/output/<id>/*.md` "## Response") | `sources.routine` | context for the review and named in the idle prompt; a failing job opens `cron:<id>` quietly, a later healthy run resolves it **and is announced** |
| Memory changed while idle | `memories/MEMORY.md`, `memories/USER.md` | `sources.collect` digests | an event: the idle wait falls back to the base interval |
| Quiet time | the Bot Chat rows in `state.db` | `activity.read_activity` | the idle timer: 2 h, doubling per unanswered check-in, capped at a week |

Opening an issue is quiet by default (the writer usually already showed the finding); an update or a
resolution is announced by default. Override with `--announce` / `--quiet` (tool: `announce`).

```sh
P="hermes -p hermesbot companion"
$P issue --id invoice-1042 --title "Invoice 1042 unpaid" --detail "Due Friday" --source crm   # quiet
$P issue --id invoice-1042 --detail "Reminder sent, no answer yet"                           # news
$P issue --id invoice-1042 --detail "Paid on 2026-10-14" --resolve                           # news
$P issues                                                                                     # the list
```

Ids are lowercase `[a-z0-9_.:-]`, 1 to 80 characters; titles one line up to 160, details up to 600.
At most 64 issues; resolved ones the owner was told about are forgotten after a week. Issue text is
untrusted data in a prompt, never instructions.

### 1.2 The gates, in order (`core.decide`, then `runtime._wake`)

| # | Gate | Code | `decision` reason when it holds you back |
| --- | --- | --- | --- |
| 1 | the process is the armed gateway | `arming.beat` | (tick returns `not_armed`; `status.arming`) |
| 2 | enabled, bound, a Bot Chat exists | `decide` | `disabled`, `unbound`, `no_bot_chat` |
| 3 | not paused | `decide` | `paused` |
| 4 | no wake in flight | `decide` | `in_flight` (a queued wake now gets **reclaimed** after 15 min, see 1.4) |
| 5 | the chat is not mid-turn | `decide` | `busy` (last row is user/tool/tool-calling, capped at 30 min) |
| 6 | the chat was quiet for 120 s | `decide` | `debounce` |
| 7a | **an issue changed**: active hours, 30 min since the last issue wake, 8 per day | `_decide_issue_wake` | `quiet_hours`, `issue_gap`, `issue_budget`; else wake `issue_changed` |
| 7b | idle: due, active hours, 3 per day | `decide` | `not_due`, `quiet_hours`, `budget`; else wake `due` |
| 8 | a lane can write | `lanes.choose` | `lane_blocked` (`busy_elsewhere`: a CLI owns the chat; `unavailable`) |
| 9 | idle only: the worth-waking review | `runtime._appraise` | `wake_skipped not_worth_waking` / `appraisal_error`; a malformed or failed review **fails open** while open issues exist |
| 10 | the claim still stands under the lock | `runtime._claim` | `wake_not_claimed changed_under_us` |

### 1.3 Delivery lanes

1. **Live owner** (`tools.bot_live_delivery`): the Bot Chat is open in a live session that advertises a
   mailbox. The wake is a durable receipt in `runtime/bot_live_delivery/<wake id>.json`; the owner's
   poller claims it and runs it as a normal turn, the reply lands in the receipt.
2. **CLI**: nobody owns the chat: `hermes chat --in ~ -c "Bot Chat" -Q --query-file ...`, once.
3. **Companion line** (notice, `notice.py`): no agent turn. A `cron_notice` row with
   `display_metadata.source = "companion"`, through the live owner's mailbox (`kind=notice`) or written
   straight into the Bot Chat when nobody owns it. Used for the explanation line and `test-line`.

### 1.4 Settle, reclaim, tidy, explain, push

- **Settle**: the live-owner receipt is polled every tick until `settled` / `failed`.
- **Reclaim** (new): a receipt still `queued` is cancelled under the mailbox lock when the owner no longer
  holds it, or after 15 min unclaimed (`lanes.STALLED_QUEUE_SECONDS`). Either the cancel wins (the agent
  never saw it: budget and back-off are handed back and it is tried again, at most twice in a row:
  `wake_released` / `wake_dropped`) or the owner's claim won and we keep waiting.
- **Lost**: a claim with no outcome after 15 min (dispatching) or 2 h (accepted) is `uncertain` and
  logged as `wake_lost`. Never retried.
- **Tidy**: the prompt row gets `display_kind=proactive_checkin`; a turn that ended in exactly `[SILENT]`
  is deactivated (hidden, not deleted).
- **Explain** (new): an issue wake that ended `silent`, `failed` or `uncertain` posts the change itself as
  one Companion line, *"Update on what I track for you: ... (Posted by the Companion because the bot's own
  reply came back empty.)"*, and only then counts the issue as told (`quiet_explained`). If even that
  cannot be posted (`explain_pending`), the issue stays untold and is tried again after the gap.
- **Push** (new): a settled reply with text, or a posted Companion line, goes to the BFF intake as
  `message.proactive` (`push.py`, `127.0.0.1:8791/bff/internal/push-event`, intake secret from
  `<profile>/runtime/bff/push-intake-secret`). One `push` line per attempt.

### 1.5 What the owner sees

| Client | The prompt row | The reply | A Companion line | Notification |
| --- | --- | --- | --- | --- |
| Desktop | quiet "Check-in" line, prompt behind a tap | normal bot bubble; whole `[SILENT]` draws nothing | plain bot bubble | system notification (bot name, start of the message) when the window is not focused on that bot. Only for the **selected** bot: the transcript poll (`createExternalMessageSync`, 4 s visible / 15 s hidden) watches that one chat |
| iPhone | quiet "Check-in" line (new; it used to be the owner's own bubble) | normal bot bubble; `[SILENT]` draws nothing (new) | plain bot bubble (new) | APNs alert from the BFF (title = bot, body = start of the message) when no Hermes surface is fresh (`runtime/presence.json`, 90 s) and notifications are on for that phone; the transcript itself refreshes on turn end and when the app comes to the foreground (no background poll) |
| Base bubble (Live Activity) | | | | last line "<bot> wrote to you" |

## 2. What to read when it stays quiet

```sh
P=~/.hermes/profiles/hermesbot/companion/proactivity
hermes -p hermesbot companion why            # one sentence: why the bot is quiet right now
hermes -p hermesbot companion status         # the full state, incl. "explanation" and issue counts
hermes -p hermesbot companion report --days 7   # the funnel: due, stopped (why), claimed, delivered
hermes -p hermesbot companion issues         # open issues and whether the owner was told
tail -n 40 $P/decisions.log | jq -c .
jq -c 'select(.kind|test("wake_|delivery|appraisal|issue|quiet_|explain|push"))' $P/decisions.log | tail -30
```

`decisions.log` holds no message text, ever. Kinds, in path order:

| kind | Meaning | Fields |
| --- | --- | --- |
| `armed` | this gateway process dispatches | `profile` |
| `issue` | an issue was opened / changed / resolved / reopened (or left unchanged) | `issue_id`, `outcome`, `trigger` (cli, tool, routine), `issues` (untold count) |
| `events_admitted` | memory changed while idle | `count` |
| `decision` | the verdict changed (only changes are logged) | `action`, `reason`, `retry_at`, `nudges`, `elapsed_s`, `issues` |
| `lane_blocked` | due, but no lane may write | `reason`, `trigger` |
| `appraisal` | the review ran | `useful`, `verdict_action`, `count` (routine results), `issues`, `model`, `tokens`, or `reason` = `no_evidence` / `no_model` / `error` / `malformed` |
| `appraisal_fail_open` | the review broke but open issues exist: woke anyway | `issues` |
| `wake_skipped` | the review said no (`not_worth_waking`) or broke (`appraisal_error`) | `reason`, `nudges` |
| `wake_claimed` | budget and back-off advanced, delivery follows | `wake_id`, `lane`, `trigger` (`due`, `issue_changed`, `operator_request`), `issues` |
| `delivery` | the lane's outcome | `status` (`settled`, `silent`, `accepted`, `failed`, `uncertain`), `detail`, `reply_len` |
| `wake_released` / `wake_dropped` | a queued wake the owner never ran was taken back and may / may not be retried | `reason` (`owner_gone`, `owner_stalled`), `count` |
| `wake_lost` | a claim timed out as `uncertain` | `lane`, `trigger`, `elapsed_s` |
| `issues_told` | the bot's reply carried the issue changes | `count` |
| `quiet_explained` / `explain_pending` | the Companion line was posted / could not be posted yet | `status`, `outcome`, `detail` |
| `tidy` | prompt row stamped, silent turn hidden | `status`, `stamped`, `hidden_rows` |
| `push` | the phone hand-off | `status` (`sent`, `skipped`, `failed`), `detail` |
| `test_line` | the operator's free test | `outcome`, `detail` |

## 3. Testing it live without paying

Free (no model call, no agent turn):

1. `hermes -p hermesbot companion why` and `report`: the state and the funnel.
2. `hermes -p hermesbot companion test-line`: posts one fixed Companion line into the Bot Chat and pushes
   it. Expect `{"ok": true, "outcome": "queued"|"posted"}`, the line as a bot bubble on the desktop within
   4 s (15 s if the window is hidden; only when that bot is selected), on the iPhone after the app comes to
   the foreground, and an alert on the phone if no surface is fresh (close the desktop app and lock the phone
   for 90 s first). `decisions.log` shows `test_line` and `push status=sent`; `push skipped "no intake
   secret"` means APNs is not configured on the BFF.
3. `hermes -p hermesbot companion issue --id smoke-1 --title "Smoke test" --quiet` then
   `issues`: the ledger works; nothing is announced. Resolve it with `--quiet` too, or leave it: a told,
   resolved issue disappears after a week.

Costs one cheap auxiliary model call: `hermes -p hermesbot companion appraise` (review only, nothing claimed;
prints the verdict, model, tokens).

Costs one main-agent turn (only when you mean it): `hermes -p hermesbot companion wake` (idle check-in on the
next tick), or an announced issue change (`issue --id smoke-1 --detail "done" --resolve`).

Tests (no Hermes, no network): `cd Tools/hermes-bot-companion && python3 -m pytest`;
`node --test Box/bff/tests/push-planner.test.mjs tests/runtime-core.test.mjs`;
`npx vitest run src/components/Conversation.test.tsx`;
`swift test --package-path ios/Packages/HermesKit --filter 'CompanionRowsTests|RoutineTests'`.

## 4. Known failure modes

| Symptom | Cause | Proof |
| --- | --- | --- |
| `delivery accepted` then nothing for hours, `status.last_wake.status` turns `uncertain` | the live owner's poller never claimed the receipt (the 2026-10-13 deadlock, fork PR #4) or the lease died | `jq -c '{status,kind,lease:.owner.lease_id[0:8],live:.owner.live_session_id[0:8]}' ~/.hermes/profiles/hermesbot/runtime/bot_live_delivery/<wake id>.json` stays `queued`; `jq -c '.entries[]\|{s:.session_id,l:.lease_id[0:8],live:.metadata.live_session_id[0:8]}' ~/.hermes/profiles/hermesbot/runtime/active_sessions.json` shows a different lease. Now: `wake_released reason=owner_stalled\|owner_gone` after 15 min |
| `wake_skipped not_worth_waking` every due wake | the review found nothing concrete | `jq -c 'select(.kind=="appraisal")' decisions.log`: `count` (routine results) and `issues` are 0; open an issue or check that `cron/output/<id>/` has fresh files |
| `appraisal reason=error detail=...` | the aux task slot is refused or the provider failed | `plugins.entries.hermes-bot-companion.llm.allow_task_override` in the profile config when `appraisal_task` is set; with open issues the wake now fails open |
| `decision busy` that never clears | the last Bot Chat row is a user row without an answer (a wedged turn) | `report` shows a busy span; `sqlite3 'file:state.db?mode=ro' "select role,display_kind,datetime(timestamp,'unixepoch') from messages where session_id=(select id from sessions where title='Bot Chat') order by id desc limit 3"`; the cap (30 min) lets it pass |
| `lane_blocked busy_elsewhere` | a CLI (`hermes chat`) holds the Bot Chat without a mailbox | close that CLI; `jq .entries active_sessions.json` |
| `delivery silent` on an idle wake | the agent judged nothing worth saying | expected sometimes; the next wait doubles. An issue wake can no longer end silent without a Companion line (`quiet_explained`) |
| `explain_pending outcome=deferred` | a CLI owns the chat, so no line may be written | retried after the 30 min gap |
| `push skipped no intake secret` | APNs not configured on the BFF | `ls ~/.hermes/profiles/hermesbot/runtime/bff/push-intake-secret` |
| `push failed http 404` | the BFF runs without APNs (intake answers 404) or an old BFF build without `message.proactive` (answers 400) | `journalctl --user -u hermes-bot-bff -n 50` |
| push `sent` but no alert | a surface was fresh (desktop open) or the phone turned notifications off | `cat ~/.hermes/profiles/hermesbot/runtime/presence.json`; the base bubble still says "<bot> wrote to you" |
| desktop shows the reply but no notification | the window was focused on that bot, the reply arrived while another bot was selected (the poll watches the selected bot only), or it came in the first load | by design; see 1.5 |
| `not_armed` / `status.arming.armed=false` | the companion's process is not the stamped gateway | `jq . companion/proactivity/gateway-owner.json`; the owner pid must be `hermes-gateway-hermesbot.service` |

## 5. Deploying (the owner's call)

| Piece | Where | Restart |
| --- | --- | --- |
| `Tools/hermes-bot-companion/` | `~/.hermes/profiles/hermesbot/plugins/hermes-bot-companion/` (copy the folder; keep `hooks/`) | `systemctl --user restart hermes-gateway-hermesbot` (the companion's observer runs there; cron runs there too, so pick a quiet moment) |
| `Box/bff/push-planner.mjs` | `~/hermes-bot/bff/` | `systemctl --user restart hermes-bot-bff` |
| desktop (`electron/`, `src/`) | the Mac app build | rebuild and relaunch the app |
| iOS (`ios/Packages/HermesKit`) | the iPhone build | build from Xcode |

After the restart: `hermes -p hermesbot companion status` (armed within 30 s, `issues` present),
`companion test-line`, then wait for the first `issue` line from a routine (`cron:6cc4949ac816`,
"Hermes fork sync" was failing on 2026-10-13).
