# hermes-bot-companion: design note

Idle check-ins from a Hermes Bot into its one canonical Bot Chat. Replaces the third-party
`proactive-primary` / `alans-way` plugin (`capthvnsen/alans-way-agents`), which could only talk to a
verified Telegram DM. Written 2026-10-10 against Hermes Agent 0.21.x on the Oracle box, profile
`hermesbot`. Nothing here touches `src/**`, `electron/**` or the app UI.

## 1. Why the old plugin never dispatched (measured, not guessed)

State read on the box, read-only, profile `hermesbot`:

- Policy (revision 3): `enabled: true`, `session_key: agent:main:telegram:dm:<owner id>`,
  tz `Europe/Istanbul`, quiet 22-8, `max_daily_wakes 3`, `max_low_purpose_wakes 1`,
  `min_interval_seconds 7200`, `debounce_seconds 120`.
- Events: 12 admitted, all `context_changed`, all `purpose = 0`. 2 `rejected` (claimed 2026-10-08
  13:28:31Z and 2026-10-09 05:00:20Z, i.e. 08:00:20 local), 10 `pending`. Zero `accepted_unverified`,
  `uncertain` or `dispatching`. Audit trail: `claimed 2, rejected 2`, no dispatch ever.
- `ledger.json` has `tasks: {}`.

**Arming was not the blocker.** `gateway-owner.json` names pid 2687175, which is
`hermes --profile hermesbot gateway run` (started 23:24:35Z, stamped 23:24:56Z). The
`gateway:startup` hook fires even with Telegram off ("No messaging platforms enabled" in
`gateway.log`). `agent.log` shows the observer woke and called the model at 2026-10-09 05:00:25Z
(`plugin_llm ... purpose=proactive-primary.opportunity-review content_type=json`). The plugin ran,
armed. It then stopped at these conditions, in code order:

1. **`Store.claim()`: the low-purpose daily cap.** `purposeful = bool(context["tasks"])`, and with no
   approved watch task every event has `purpose 0`. The claim query is
   `WHERE status='pending' AND (purpose=1 OR allow_low)` with
   `allow_low = low_wakes_today < max_low_purpose_wakes (1)`. The 08:00:20 claim spent today's single
   low-purpose wake, so the 10 remaining events match nothing and `claim()` returns `None`. This is the
   exact reason they stayed pending. The cap is 1 per local day; the previous local day ended at
   21:00Z, and 22:00-08:00 local is quiet, so the next possible claim is 05:00Z today.
2. **The appraisal said no.** The 2 claimed events went `claimed -> rejected` without an injection
   attempt (a refused `inject_message` would have logged a WARNING; there is none). `_tick` rejects
   when `review()` returns `useful != True`. Its prompt requires "concrete fresh evidence" and says
   that a `context_changed` label, a habit, or an unchanged blocker is never a reason to wake. All 12
   events are exactly that kind (memory or `cron/jobs.json` digests changing), so the model answered
   silence. Event 1 left no `plugin_llm` log line in the retained logs (cannot tell why).
3. **Even a positive appraisal would not reach the Bot Chat.** Dispatch is
   `ctx.inject_message(..., session_key="agent:main:telegram:dm:...")`. It needs
   `plugins.entries.proactive-primary.allow_gateway_injection: true` (absent from the profile
   config, so core logs "gateway injection denied" and returns False, stored as `rejected`) and a live
   Telegram session in a gateway with a platform (there is none).

Design causes behind those conditions: the Oct 4 snapshot is purely event-driven (no idle timer;
the clock-driven idle nudge only exists in upstream's later `proactivity.py`), `jobs.json` is
rewritten on every cron run so "changes" are mostly noise, and the route can only be a Telegram DM.
Also seen: the tool resolves its store from the process home at registration, so from `hermes-serve`
it reads the default profile's store (vault note 3b).

## 2. Ported (by hand; sources tracked in `UPSTREAM.json`)

From upstream `alans-way/proactivity.py` (the proven idle-nudge design):

- base wait 2h, doubled per unanswered check-in, capped at a week; replying resets it
- active window 08-22 in the USER's timezone (`""` is UTC); next check-in rolls to the next window start
- `paused_until` (`""`, `"off"`, aware ISO time)
- the model tool can only make check-ins quieter (`core.loosens`); anything looser is refused with the
  exact operator command to hand the user; a timezone change counts as looser unless the permitted
  hours stay a subset (so a prompt-injected "I'm in Tokyo" cannot open new hours)
- the wake prompt and the `[SILENT]` contract; a refused attempt still advances the back-off;
  corrupt settings never revive check-ins

From the Oct 4 `proactive-primary` (the proven safety plumbing):

- policy as a frozen, validated value; daily wake budget (local calendar day); debounce; event ledger
  with TTL, dedupe tombstones and a pending cap; at-most-once claims committed before calling out and
  never refunded; unfinished claims become `uncertain`, never retried
- read-only structured worth-waking appraisal with untrusted-data fencing and no free-form model output
- fixed own-profile context sources read without symlinks, oversize files or control characters
- `gateway:startup` hook arming and "only the stamped process may dispatch"

## 3. Replaced

| Old | New |
| --- | --- |
| Telegram DM route (`bind --session-key`) | the profile's canonical Bot Chat: `hermes companion bind` checks the session titled exactly "Bot Chat" exists in `state.db` |
| Timer started when the gateway connects Telegram (`register_platform_handler`) | observer thread started at registration, acts only in the stamped process, 30 s tick, no platform needed |
| Activity from `pre_llm_call`/`post_llm_call` in one process | read from the Bot Chat rows (and its `/compact` continuations) in `state.db`: last row of any role = chat quiet, last human-typed user row = reply, last row mid-turn = busy |
| `ctx.inject_message` to a Telegram session key | `LiveOwnerLane` (`tools.bot_live_delivery.deliver_to_live_owner` when the Bot Chat has a live mailbox consumer) else `CliLane` (`hermes chat -c "Bot Chat" -Q`, once). Exactly the two lanes cron `bot-chat` delivery uses. If someone owns the Bot Chat but cannot take a mailbox delivery, nobody writes (`busy_elsewhere`), no budget spent |
| Events decide a wake on their own, low-purpose cap 1/day | the idle timer decides; a pending event only restarts the escalation at the base wait and adds "something changed" to the prompt. Changes seen while the chat is active or just after a wake are baselined without an event, so a check-in cannot trigger the next by writing memory. Only `memories/MEMORY.md` and `memories/USER.md` are change signals; `cron/jobs.json` is never hashed (section 6) |
| Appraisal bar "fresh concrete evidence or silence" | bar "can you name one specific useful thing"; runs BEFORE waking, so a no leaves the Bot Chat untouched and spends no daily budget (the back-off still advances) |

### Arming, kept and made honest

`enabled` is not armed. The hook stamps `<profile>/companion/proactivity/gateway-owner.json`
(`pid`, `started_at` as before, plus `process_start`, so a reused pid is not mistaken for the owner).
Only the process that marker names may dispatch. The observer writes `heartbeat.json` each tick, only
when it is the owner. `hermes companion status` therefore answers "armed?" from any process (the old
`gateway_ready` was always false from the CLI): owner pid alive, start time matches, heartbeat fresh.
Reasons are explicit: `no_marker`, `owner_not_running`, `pid_reused`, `marker_without_heartbeat` (hook
stamped, plugin not loaded in that process), `heartbeat_stale`. The old `registered_at <= stamped`
ordering requirement is dropped (it silently disarmed a plugin loaded after the stamp). A multiplexed
profile is still not armed (the host emits `gateway:startup` in its own scope): status says so.
`status` also prints the exact current decision (`disabled`, `unbound`, `paused`, `in_flight`, `busy`,
`debounce`, `not_due` with time, `quiet_hours`, `budget`, `due`) so a blocker is never a guess again.

## 4. Shape

Pure core (`core.py`, `appraisal.py`): policy, schedule, ledger, `decide(policy, state, activity, now)`,
prompts, validation. No I/O, no clock, no Hermes. Thin adapter (`runtime.py`, `lanes.py`, `activity.py`,
`sources.py`, `store.py`, `arming.py`): one tick = arm check, observe, decide, lane probe, appraise,
claim, deliver outside the lock, settle (poll an accepted mailbox receipt on later ticks). Every state
change is one flock-guarded read-modify-write that re-decides under the lock, so the gateway observer
and the operator CLI cannot double-claim. Wake lanes are an ordered `LaneSet`; the no-turn `notice`
lane being built for cron in the Hermes fork plugs in with `LaneSet.register(lane, first=True)`
(objects with `name`, `probe`, `deliver`, `poll`); the runtime does not change.

Surfaces: one model tool `companion_checkin` (toolset `companion`; `status` and quieter-only `set`), an
operator CLI `hermes -p <profile> companion status|bind|unbind|pause|resume|configure|wake`, and the
gateway hook. No slash command (it would show in the app's command list), no skill, no UI.
Binding, enabling, widening, debounce, TTL and the appraisal switch are operator-only.

## 5. Limits that need the owner (see the report)

- A check-in is still a real main-agent turn (section 7 has the cost). When the agent answers
  `[SILENT]` the turn is hidden afterwards (section 6), but the model has already run. The appraisal
  gate is the mitigation, and it is the only decision point.
- Activity lineage uses raw SQL over `sessions.parent_session_id` / `end_reason='compression'`, an
  approximation of `SessionDB.get_compression_lineage`.
- A client that already painted the check-in live (the app open during the turn) keeps showing it until
  it reloads the transcript; the rows are gone from every later read.
- Readers that query `messages` directly instead of through SessionDB must add `active = 1`
  (hermes-bot-fabric's `adapters.messages` does not, see section 6).

## 6. Quiet check-ins (2026-10-10 follow-up)

Observed live at 07:02 UTC: the appraisal (cheap model, 2.7k tokens) said "do", the main agent ran on a
~151k token context (333 messages, plus a one-time prefix-cache break from a capability epoch change) and
answered `[SILENT]`. Two permanent rows stayed in the Bot Chat: a user row `[Proactive check-in] ...`
and an assistant `[SILENT]`; the voice agent read them as things the owner typed.

**Why the wake was weak.** Two independent causes. (1) The only "context changed" events ever admitted
came from `cron/jobs.json` (names and enabled flags changed by other workers; the digest ignored
`next_run`/`status` but not renames or toggles). A pending event collapses the escalation to the base
wait (`decide`: `due_at(..., 0 if ready else nudges)`) and added "Something in your own memory or
schedule changed" to the prompt, which is what the agent saw. (2) The appraisal counted any enabled cron
job as evidence and showed cron output and earlier check-ins as ordinary chat, so a lenient cheap model
said yes on nothing the owner cared about.

**Signals that remain.** Change signals are only the two memory files, and only when seen while the chat
is quiet (`absorb_digests(settled=True)`; changes during activity or just after a wake are baselined).
Real owner activity needs no digest: a human row resets the unanswered count and moves the anchor.
`cron/jobs.json` is still read, but only as appraisal colour (name, enabled, schedule), never hashed. A
digest left over from the old build is dropped on the next tick. The wake prompt now says "your own
memory notes changed", never "schedule".

**Appraisal gate (same role, stricter input).** `has_evidence` is true only for memory text or a row the
owner typed. Cron jobs and automated rows (`[Cronjob`, `[Proactive check-in]`, bot DMs; labelled
`automated` in the context) are not evidence, so with nothing else the model is not even called and the
agent is not woken. The instructions tell the model that jobs and automated lines are not reasons.

**Silent turns leave no trace (`tidy.py`).** What Hermes offers a plugin, checked on the box (Hermes fork
at c6afb0076c):

| Mechanism | Plugin can use it? | Result |
| --- | --- | --- |
| `display_kind` at write time | No: the mailbox envelope and `hermes chat -Q` carry text only | n/a |
| `SessionDB.set_latest_matching_message_display_kind` | Yes, the public writer Hermes' own turn code uses | stamps `proactive_checkin` + `{wake_id, silent}` on the prompt row |
| `SessionDB.deactivate_message` (`active=0`) | Yes, the flag the queued-prompt drain and rewind use | row leaves `get_messages`, `display_message_count` and the restored model context; row kept in the file |
| `display_kind: "hidden"` | Only at write time (core); app has no filter | not used |
| `display_metadata.model_only` | Hides from display projections, the model still reads it | not used |
| `sessions.hidden` | Whole session (the Bot Chat itself is hidden by this flag) | not applicable |

After the lane settles, the runtime stamps the prompt row, and when the turn is complete and its final
assistant text is exactly `[SILENT]`, deactivates every row of that turn (tool rows included, so no
orphaned tool calls), stopping at the next user row. A running turn or a reply with any other text is
left alone; unexpected outcomes retry for up to 6 ticks or 2 hours. Nothing is deleted. Offline proof:
`tests/test_tidy.py` (sqlite file shaped like state.db) and the real `SessionDB` run on a throwaway copy
of the live state.db (stamp lands, `display_message_count` 1366 -> 1364, the check-in left the restored
model context, a second run is a no-op). The app already renders user rows starting
`[Proactive check-in]` as a quiet Check-in line; the new `display_kind` lets it, or any reader, stop
parsing text.

## 7. Could a check-in use the cron mirror/notice pattern instead of a turn?

Stock cron to Telegram sends the output and mirrors it into the session with no agent turn
(`cron/scheduler_delivery.py`, `_target_mirror_eligible`, `mirror_to_session`). Stock mirrors as a USER
row with a `[Cron delivery: ...]` prefix so provider alternation stays valid. The Hermes fork on this box
goes further: `bot-chat` notice mode writes an assistant row, `display_kind=cron_notice`, via
`append_cron_notice` or a `kind="notice"` mailbox envelope, with no turn at all.

A check-in could use it only if the text already exists. Today the cheap appraisal returns just
`{useful, action}`; the words come from the main agent. Numbers from the 07:02 wake:

| | Turn lane (now) | Notice lane (option) |
| --- | --- | --- |
| Model work | one main-agent turn, ~151k context tokens, fresh `hermes chat` process (47 s), prefix-cache break | cheap model only: appraisal ~2.7k tokens plus a drafting call (estimate ~3k) |
| Cost | about 50x the appraisal | about 2x the appraisal |
| What it can do | `do`, `suggest` or `ask`, with memory, tools, history | `suggest` / `ask` only: drafted from memory excerpts and 6 chat lines, cannot act |
| `[SILENT]` | needs hiding after the fact (section 6) | cannot happen: nothing is written unless the draft is worth posting |
| Transcript | user row + assistant row | one assistant row, `display_kind` of our choice |

Not implemented, on purpose: it is not clearly safe. It needs a `display_kind` the app renders (today
`cron_notice` shows as a routine row with a routine name), a plugin-side call into `append_cron_notice`
(core API with its own delivery_id lineage rules) or a notice envelope through
`LaneSet.register(lane, first=True)` (the seam exists), and it trades "the agent that knows you" for "a
flash model reading excerpts". Suggested path: keep the turn lane for `do`, and trial a notice lane for
`ask` / `suggest` after a week of `decisions.log` numbers (appraisal yes rate, silent-after-yes rate).
