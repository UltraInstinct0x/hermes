# Neo tasks

Tasks is Hermes Neo's run log: for each Bot on this window's gateway, the work it did on its own
(its routines, the follow-ups it set, its Board cards and the helpers it sent), what it said or asked,
and when it wakes next. A conversation someone had with a Bot, on Discord, Telegram, Slack, WhatsApp,
Signal, email or any other platform, in a terminal or in this app, is a chat: it stays in Chats and
never shows here (§2). It is read-only and keeps nothing of its own
(S35 decision 1): every row is built again from what the gateway already has and what the app
already follows live. It follows Anthropic's "Building always-on agents" (event inbox, timers,
memory, permissions, outbox) and LangChain's "Building persistent agents".

The sidebar's **Tasks** row sits below Routines, where Skills was ([Neo interface](neo-interface.md)).
On compact iOS, Tasks and Routines use the shared hideable header. Routines keeps its New action there.
`SidebarItem.feed` and `DetailRoute.feed` (stored `"feed"`) name it, `-HERMES_OPEN feed` opens it,
and its types start with `TaskFeed` (`Packages/HermesKit/Sources/HermesKit/TaskFeed/`,
`Neo/App/TaskFeed*.swift`). `SidebarItem.tasks` and [tasks.md](tasks.md) are Routines.

## 1. What it shows

- **Bot filter:** tap **Tasks** (iPhone) or the toolbar filter button (iPad, Mac) for All Bots or
  one shown Bot (at most 12); the title then reads "Tasks · Ada". The rows, the next wake and the
  sections follow it. Absent when the gateway has one Bot.
- **Wakes next:** the earliest next run among the chosen Bots' running routines ("18:00 · Research
  Buddy · Daily digest"), and below it the next follow-up, when that is another routine
  (`NextWake.pick`): a follow-up is a routine set to run once (`repeat: "once"`, or a one-shot
  schedule, "once at …" / "once in …"). "Follow-up it set itself: …" when a Bot set it for itself
  (§3), else "One-time: …". A repeating routine is never a follow-up, even one a Bot made from a
  chat (it has an `origin` too): it is a routine that hasn't run yet. The first line ends
  "· Follow-up it set itself" or "· One-time" the same way. Paused routines, routines with no next run and next
  runs already past (a stale schedule) are left out; no card when nothing is scheduled.
- **Now, Today, Yesterday** by the person's calendar (`TaskFeedSections`). A live row is under Now
  whatever day it started; older rows are left out, except one still waiting on the person (an
  asked line, a stopped or Triage card), which stays under Now until someone acts on it.

Each row has a leading semantic status indicator (`TaskFeedStatus`: green partial ring for sent /
ready / done / in review, dotted circle for idle / stayed quiet, active arc for running, orange ring
for Needs You, red circle for failed / couldn't send, caution pause ring for blocked), the title and
short relative age (`12m`, `2h`, `1d`), a colored status + outcome line (§3), a compact `Bot · Wake`
caption and, in orange, what the Bot asked that still waits (`Needs you · …`), which opens Needs
You. A tap anywhere else opens the run's detail (§4).

### 1a. Nested artifact, session and card tree

When a task produces or spawns follow-on items (`TaskFeedEntry.children`), a curved connector drops
from its leading status indicator into nested cards (up to 3 inline, with `+N more` opening the
run's detail):

- **Artifacts, files, pictures, videos and links** scanned from the run's transcript with
  `LibraryScanner` (excluding the person's own attachments). Files open in the run's chat Inspector;
  links open via `WebLink`; artifacts open the run's chat.
- **Script output documents** for script-only runs (`isScriptOnly` with output), opening the run's
  detail Output card.
- **Spawned Board cards** whose `session_id` matches the run's session (or any part of its
  compression lineage), opening the card directly on its exact board. A card on the project's
  primary board uses the same route as opening that board from the project home. A card promoted
  from a chat (`work_promote`, [board.md](board.md) §4.1) is a Board card like any other and
  shows as its own row; it nests under the chat only when that chat exists in the profile's own
  store, and its lineage (`work_promoted`, `work_promotion_outcome`) stays on the card's native
  events, never in Tasks.
- **Helper sessions** (`source == "subagent"`) folded under the run, opening the helper's chat.
- **Created skills** (`skill_manage`), opening the run's detail Learned card.

| Row | Header | Title | Outcome |
|---|---|---|---|
| Routine run | Bot · Routine (or One-time routine, or Follow-up it set itself) | Routine title | Running (shimmer), the error, Sent you: the reply's first line, Couldn't send, Stayed quiet, or the reply's first line (§3) |
| Removed routine's run | Bot · Routine | Its session's title, else "A removed routine" | As a routine run |
| Board card (running, started or done since yesterday, waiting for your answer, or stopped or in Triage however old) | Bot · Board card | Card title | Working (shimmer) with "2 of 5 cards" when split, Card done · summary, In review, Blocked, Stopped, Stopped after N tries (red), Triage |
| Helper whose run has no row (one a chat started) | Bot · Helper | Its title, else "Helper" | Working (shimmer) while live, else none |

A row whose session the app follows live takes that session's activity line, with "1 of 3 to-dos
done · 2 helpers" when it is loaded. A live line never makes a row: a Bot Chat or a Discord channel at
work is a chat turn, and the nav's Tasks dot is the only sign of it here.

## 2. Sources and calls

Existing calls, plus one route of the box's own `hermes-bot-harness` plugin (v2); no socket or
store (`TaskFeedModel` reads, `TaskFeedBuilder` decides).

| Source | Call | Rows |
|---|---|---|
| Routines | `cron.manage list` with `profile` and `include_disabled` (`BotRoster.routines(for:)`) | The next wake; which runs to read |
| Routine runs | `GET /api/cron/jobs/{id}/runs?profile=<bot>&limit=5` for routines that ran since yesterday or are due | Routine runs; empty runs stay out (`ScheduledRuns.shown`'s rule) |
| Replies | `GET /api/sessions/{id}/messages?profile=<bot>&limit=20`, then `ScheduledRuns.reply(in:)` | A finished run's outcome; cached by session id |
| Delivery (v2) | `GET /api/plugins/hermes-bot-harness/runs?bot=<bot>&since=<yesterday 00:00>&limit=100` (`BackendClient.cronDeliveries`, `CronDeliveries`) | Each run's delivery outcome; who set each routine (§3) |
| Sessions | `GET /api/sessions?order=recent&limit=30&profile=<bot>` | Removed routines' runs, helpers; never chats |
| Board | `GET /api/plugins/kanban/boards`, then `board?board=<slug>` for each | Cards whose `assignee` is a shown Bot |
| Needs You | `app.needsYou.snapshot.open` by session id; `app.needsYouBoard.requests` for this gateway by card id | The asked line |
| Live | `workspace.activity.lines`, the loaded sessions' `livePlan` and `HelperStore.tracker` | A run's or helper's live line |
| Output docs | `GET /api/cron/jobs/{id}?profile=<bot>` (`hermes_home`), then `GET /api/fs/read-text?path=<home>/cron/output/<job>/<stem>.md&profile=<bot>` | A script-only run's whole output, in its detail (§4a) |

The Recovery supervisor (`docs/board.md` §4.2) adds no route, socket or store to Tasks. Its
Recovery cards and needs_input Decisions are ordinary Board cards and arrive through the Board
rows above; Tasks never reads the harness recovery ledger.

Rules (`TaskFeedBuilder`, tested in `TaskFeedTests.swift`):

- **Only a Bot's own work has a row** (`TaskFeedSource`). A session's `source` is the surface Hermes
  made it on (the list's `source`, else its `created_source`, `HermesSession.creatingSource`), and at
  the pinned `eb729a56` only Hermes's own runners write three of them: `cron` (a routine's run, a
  follow-up included: `gateway/session_cron.py`), `kanban` (a card's worker: `gateway/session_kanban.py`)
  and `subagent` (a helper: `agent/subagents/child_run.py`). Every other source is a chat and stays
  out: `discord`, `telegram`, `slack`, `whatsapp`, `signal`, `email`, `sms`, `matrix` and the rest of
  `gateway/config.py`'s `Platform`, this app and Hermes Desktop (`api_server`, `desktop`), a terminal
  (`cli`, `tui`, `local`), a group chat (`bot_room`), a `webhook`, and any source this build doesn't
  know, since plugins add platforms (`Platform._missing_`). The rule is an allowlist for that reason.
  What a chat asked still waits in Needs You.
- A run and its session are one row: any session a listed routine's run names is that run's.
- A `cron` session no listed run claims, and not named after a listed routine (Hermes names a run's
  session `cron_<job id>_<time>`, `cron/scheduler.py`), is the run of a routine Hermes no longer
  lists. A one-time routine is removed after its run (`repeat: "once"`, `cron/job_args.py`
  `_repeat_display`), so this is how its run stays visible. Empty ones stay out. Its title is its
  session's own, never the list preview, which is the run's last message.
- A removed routine's run shows once per compression lineage, at its first part's start, opening its
  newest part. The Board's workers (`source == "kanban"`) have no row: the card stands for them.
- A card's `session_id` is the chat that created it (`hermes_cli/kanban_db.py`), not its worker; that
  chat is a chat and has no row.
- Helper runs (`source == "subagent"`, listed only with `sessions.show_subagents` on) fold under
  the row whose session is their `parent_session_id`. A helper whose parent has no row (a chat's, or
  one older than the window) is a row of its own, "Helper", since handing work out is the Bot's own;
  its own helpers fold under it. A compression child keeps its parent's source and continues the run
  instead.
- A session or routine run counts as live while it hasn't ended and moved in the last 5 minutes,
  Hermes's own `is_active` rule. A run with no end alone isn't proof (`CronRun.withLiveRun`).

## 3. Outcomes and what isn't shown

A routine run's outcome comes from the box's delivery record when the box has one (v2), else from
its reply. The record is the box's `hermes-bot-harness` route (hermes-bot-app
`box/hermes-bot-harness/README.md`): Hermes keeps each run's `delivery_outcome` in its cron
execution ledger (`cron/executions.py`), but its own runs route doesn't return it. The route answers,
per run, its execution, routine, session, status and outcome, and per routine `set_by_bot` (the job
carries an `origin`, which only a Bot's cron tool stamps) and `local_only` (`deliver: local`). The Bot
is named with `bot`, not `profile`: the gateway claims `?profile=` on plugin routes.

- A run pairs with its ledger row by session id (any part of a removed routine's lineage). A run
  from before Hermes's unified runtime has no session in the ledger: it pairs with the same
  routine's ledger row that started nearest it, within 2 minutes; a removed routine's is named by
  its session (`cron_<job id>_<time>`) (`CronDeliveries.run`).
- `delivered`: **Sent you:** the reply's first line ("Sent you the result" until its chat is read).
  The orange asked line still wins: with it, the row shows the reply's first line without "Sent
  you", since the orange line already says what it sent.
- `suppressed`, `suppressed_acked`: **Stayed quiet**, whatever the reply looks like. Not for a
  routine that delivers `local`, whose runs Hermes books `suppressed` whether or not it said
  anything, nor for a removed routine, whose lane is unknown: those read as below.
- `failed`: **Couldn't send** (red).
- `queued`, `not_configured`, no record, or no route: as below.
- A run that failed keeps its error, and a live run its shimmer, whatever the record says.

Without a record:

- **The reply's first line**, without Markdown marks, from the run's last reply. `CronRun.summary`
  is the prompt's preview, not the answer, so it isn't used.
- **Stayed quiet** (grey): the reply matches Hermes's rule for holding back a routine's delivery,
  `_is_cron_silence_response` (`cron/scheduler.py`), which is `is_autonomous_silence_response` in
  `gateway/response_filters.py` at the pinned `eb729a56`: a marker as the whole reply or on its own
  first or last line, a reply that opens with `[SILENT]`, code formatting peeled, a damaged
  `[SILENT]`, the `[审核]` drift. A marker mid-sentence is a reply (`CronSilence`). Routine runs only.
- **The error** (red) for a failed run.
- **Card done** with the card's latest summary.

Deviations from the design canvas (drawn → v1 → what unlocks it):

| Drawn | v1 | Unlocked by |
|---|---|---|
| "Sent you a summary / the result" | v2: "Sent you: <the reply's first line>", from the box's harness route; without it, the reply's first line | Done (box plugin, not a fork) |
| "Follow-up it set for itself" | v2: "Follow-up it set itself" for a one-time routine with an `origin` (a repeating one with an `origin` reads as a routine). A follow-up a Bot sets from the app's own chats has none (`_origin_from_env` stamps none for the API server) and reads "One-time routine" | Hermes recording who created a job |
| "Decided: …" | Dropped | No source |
| "Stayed quiet" everywhere | Routine runs only (from the ledger, else `CronSilence`); cards have no delivery record | v3 |
| Wakes by a message (Telegram, Bot Chat), a webhook | Left out: a conversation is a chat, not a task, and a webhook isn't one of Hermes's own runners (§2) | Goku's call on webhooks |

## 4. Run detail

Pushed inside Tasks (`navigationDestination(item:)`). The header repeats the row (header, title,
outcome, asked line), then cards, each hidden when it has no source:

- **Woke for:** always. "The routine Daily digest · 08:00", "The card …", "Work it handed to a
  helper: …". Open the card (`workspace.openCard`) or Open routine (`roster.routinesBot`, `routinesFocus`).
- **To-dos:** the loaded chat's live plan, else the `todo_list` fold of the stored chat
  (`TaskFeedDetail`, `TranscriptBuilder`).
- **Helpers:** the loaded chat's `HelperStore.tracker` teams (live ones shimmer), and the folded
  helper runs, which open their chats.
- **Learned:** "Made a skill: name" for each `skill_manage` create that landed
  (`AssistantTurn.createdSkills`). Memory saves are left out.
- **Then:** "Runs again 18:00" from the routine's next run. Hidden for cards and sessions.
- **Output:** a script-only run's instead of its chat (§4a).
- **Open the run's chat:** for a run with a chat. The Bot's own Bot Chat selects it in Bots mode;
  any other chat opens in Chats, read in the profile that keeps it (the run's, else the Bot's;
  `openLedgerChat`, as `NeedsYouFeed.openChat`). On iPhone the chat opens in slot 1's stack, over
  the chat list, so its Back leads to the list; Tasks keeps this detail (and Routines, Past runs or a
  gateway job's runs) in its own stack for the next tap on its slot ([Neo interface](neo-interface.md),
  Bottom navigation). From the Routines sheet or its Past runs the sheet closes first, then the
  same. The asked line's Needs You and Open the card open in their own slots the same way.

While the stored chat is read the cards show `SkeletonRows`.

### 4a. Script-only runs

A routine with `no_agent: true` runs its script and no agent, so it leaves no chat; an agent
routine whose script gate says `wakeAgent=false` leaves none either. Hermes saves each fire's
output as a document, and its runs route (`GET /api/cron/jobs/{id}/runs`, `hermes_cli/web_routers/
cron.py` `_cron_output_run_row`) lists it with `source: "cron_output"`, an id `cron_output:<job>:
<stamp>` (or `…:exec:<n>` for a fire that left no doc), `message_count: 0`, no `profile`, the
status only in the title (`FAILED · <error>`) and as `preview` the doc collapsed to 180 characters,
its `# Cron Job: … **Mode:** no_agent (script)` header first. Opening that id as a chat answered
"Session not found".

The app decides per run, never per routine (`ScriptRunOutput`, `CronRun.isScriptOnly`): such a run
has no chat, so it has no Open the run's chat, and its detail shows an **Output** card. Its row's
line is the preview's first line; `FAILED · …` reads as the error. Silent fires ("silent (empty
output)", "wakeAgent=false") are empty runs and aren't shown. Routines' run lists open such a run in
place (`TaskRunsSection`, `RoutineRunsView`) with the preview.

**The whole output** (`ScriptRunDoc`, `TaskFeedModel.loadOutput`). No cron route at the pinned Hermes
serves a doc by id; the dashboard's own file preview does, and it is a sanctioned read for this path:

- The doc is `<profile home>/cron/output/<job>/<%Y-%m-%d_%H-%M-%S>.md` (`cron/jobs.py`
  `save_job_output`, `_job_output_dir`; the runs route reads the same folder, `_cron_output_runs_dir`).
  The home is the routine's own `hermes_home` (`GET /api/cron/jobs/{id}?profile=<bot>`,
  `_annotate_cron_job`), never guessed. The path is built only from a run id that parses strictly
  (`cron_output:<job>:<stem>`, the stem a timestamp, the job one path component with no dots first,
  the job the routine's): `:latest` and `:exec:<n>` rows name no doc and keep the preview.
- `GET /api/fs/read-text?path=&profile=<bot>` (`hermes_cli/web_routers/files.py` `fs_read_text`) is the
  route the Inspector already reads gateway files with. Nothing is widened: on an unlocked deployment
  it reads any regular host file but sensitive names and credential folders (`_is_sensitive_path`,
  `CREDENTIAL_STORE_DIRS`), and `cron/output` is neither; a locked one (`HERMES_DASHBOARD_FILES_ROOT`,
  or a Hermes root at `/opt/data`) reads only under its root (403 "Path is outside the managed read
  boundary"); an SSH profile reads its own machine, where the doc isn't (404). 64 MB at most, the first
  512 KB returned (`truncated`), binary flagged.
- Any refusal, a missing doc, a binary file or a doc with nothing to show leaves the card on the
  preview with its note, "Hermes lists the start of what it printed"; a run is asked once while the
  app runs. The domain and code are logged, never the path or the text.
- The card shows the output without the doc's header and `---`, line for line in a monospaced font
  (Markdown would join a script's lines), selectable, in the same box of at most 240 pt that scrolls.
  At most 20,000 characters, cut at a line; when Hermes or the card cut it, a line says so. The row
  keeps the preview's first line.

## 5. Refresh and bounds

On appear, pull to refresh and every 30 s while on screen (the Needs You hub's pattern). The loop
is a stored task, cancelled on disappear and when the gateway is removed; a refresh during a read
waits for one more read (`NeedsYouBoardFeed.refresh`'s coalescing). Each refresh also refreshes
Needs You, for the asked lines. While Tasks is on screen it keeps the activity lines polled
(`LiveActivity.listAppeared`), so live rows move with the chat list away.

Per refresh: at most 12 Bots; per Bot one `cron.manage list`, one session list of 30 and one
delivery read (100 runs since yesterday, at the same time as the session list); runs for
at most 8 routines, 5 each; at most 6 boards, no card details; at most 8 new reply reads (each
session is read once while the app runs). The first load of a busy gateway can show some routine
runs without an outcome until the next refresh reads them.

## 6. Navigation

`workspace.pick(.feed)`: on iPhone Tasks is slot 2's root when pinned there (the default), with
Routines one row in; iPad and Mac show it in the detail column. A row pushes its detail; the orange line goes to Needs You; helper rows open their chats.
⌘K has a Tasks row. No ⇧⌘ shortcut.

## 7. Setup states

- No Bot Mode: the hub's unlinked note (Edit Gateway), no rows ([setup.md](setup.md) §4.27).
- A read that failed keeps the rows it had and shows one line: "Couldn't check: routines for
  Scout, the Board. Rows from there may be missing.", with Check again. Each failed read is kept
  with its Bot (`TaskFeedCoverage`), so the line names only the Bots the filter offers, plus the
  Board, which is the gateway's; with one Bot chosen it names no Bot ("Couldn't check: routines").
  More than three Bots are counted ("routines for 5 Bots").
- A Bot the gateway doesn't serve: `profiles.list` names every profile under the Hermes root, and
  a call naming one the gateway doesn't serve is refused with `profile_mismatch`
  (`gateway/session_controls.py` `_sibling_for`). Its routines don't fire, so its reads are no
  gap (`ProfileServing`). A Bot with no routines lists none, as Hermes does without a `jobs.json`.
- No Board (`boards` 404): no card rows, no line.
- Loading: `SkeletonRows`. Nothing since yesterday: "Nothing since yesterday" with a line saying
  what will show.

## 8. v2 and v3

- **v2 (shipped through the box's `hermes-bot-harness` plugin, not a fork):** each routine run's
  `delivery_outcome` ("Sent you", "Couldn't send", "Stayed quiet" on every lane) and the routine's
  `origin` (a Bot's own follow-up), §3. Not yet: `cron_job_id` on session list rows (the routine of
  a removed run whose session isn't `cron_<job id>_…`), and a Bot's follow-ups set from the app's
  chats, which Hermes stamps no `origin` for.
- **v3:** every wake inside a reused chat (per-turn wake records), decisions, and memory saves under
  Learned.

## 9. What to check

- `-HERMES_OPEN feed` against the mock: Research Buddy's latest digest says "Sent you: Three new
  papers…" and yesterday's "Couldn't send" in red (that one pairs by time), its quiet digest run
  says "Stayed quiet", Ops's failed disk report shows its error in red, the removed routine's run
  ("Check the flight to Porto") says "Sent you: TP1950 left on time…", no chat is listed (Research
  Buddy's Discord "#papers · weekend reading", its webhook, the Telegram chat that made Ops's card,
  the default profile's terminal chat), the webhook's helper "Compare the benchmarks" is a Helper
  row, Ops's running card shimmers "Working", Research Buddy's finished card says
  "Card done", and Wakes next says "Follow-up it set itself: …" for the Lisbon check on its second
  line.
- The mock's harness route (`Tools/mock-hermes/harness_runs.py`) seeds every outcome; `POST
  /api/mock/harness-runs {"installed": false}` takes it away (404), and the feed reads as v1: the
  digest's reply lines, "Stayed quiet" from the reply, "One-time: …". `GET` it lists the Bots asked,
  one per Bot per refresh.
- The Board card that needs Ada's answer shows "Asked you: … · Needs You", which opens Needs You.
- A row opens its detail; Open the run's chat opens the run; Back returns to Tasks.
- Ops's "NAS heartbeat" (a script-only routine in the mock) shows its output's first line in its row
  and its whole output in an Output card (the disk table and "next scrub: Sunday 03:00", line for
  line), with no Open the run's chat; its failed fire says the ssh error in red, its silent one isn't
  listed. `POST /api/mock/cron-output-docs {"locked": true}` (403, as a locked deployment) and a run
  not opened yet: the card keeps the preview and says Hermes lists the start of it. The gateway's
  "Disk watchdog" opens its runs in place under Routines, with the preview.
- On iPhone, Open the run's chat from a run's detail, from Routines over Tasks, from Past runs or
  from the Routines sheet: the pages and the sheet go, and the chat is on top.
- Light and dark, Dynamic Type at accessibility sizes (rows wrap, the title truncates), VoiceOver reads each
  row as one element with its hint, Reduce Motion stills the shimmer.
- Without Bot Mode: the unlinked note. With the mock's Board turned off: no card rows, no line.

## 10. Routines for every Bot

The sidebar's **Routines** (`SidebarItem.tasks`) lists every scheduled job the gateway has. Its
own jobs (`GET /api/jobs`) are there with Bot Mode on or off; without Bot Mode it is upstream's
Tasks screen, a plain list ([tasks.md](tasks.md)). With Bot Mode the jobs each Bot keeps in its
own profile (`cron.manage list` with `profile`) join them, and a filter separates them
(`RoutineBoardScreen`, `RoutineBoardModel`, `RoutineBoard`):

- **Filter:** tap **Routines** (iPhone) or the toolbar filter button (iPad, Mac): **Automations**
  (the gateway's own jobs no Bot owns), All, then each shown Bot (at most 12, as in Tasks). All is
  chosen until another is. A gateway job belongs to a Bot when its name is tagged for it
  (`[bot:<name>]`, how the app names a Bot's routine); every other job, untagged or tagged for a
  Bot that isn't shown, is an Automation. No job is left out. `cron.manage` with the gateway's own
  profile reads the same `jobs.json` as `/api/jobs`, so a job both list shows once, as the
  gateway's. Bots the gateway doesn't serve aren't offered; a note under the list names them ("Not
  served by this gateway: Scout. Their routines don't run.").
- **Rows:** the owner ("Research Buddy", "Automation") over the row. A gateway job is `TaskRow`
  and opens its detail, with its runs, as without Bot Mode; a Bot's is the Bot's Routines row
  with its switch. Running ones first by next run, paused ones last. Swipe or the context menu:
  Run Now, Pause or Resume, Delete…, and Past Runs for a Bot's.
- **New** (+): an Automation (New Task) under Automations, New Routine for the chosen Bot, a menu
  of both under All. Setup's suggested task (`pendingNewTask`, ⌘N) opens New Task, as without Bot
  Mode.
- **Suggested** (All and Automations): pending suggestions from the gateway profile, including
  catalog starters and installed skills' suggestions. Add schedules the stored routine and refreshes
  the gateway's jobs; Dismiss removes the suggestion without scheduling it. Both settle it in
  Hermes' suggestions store. The optional [suggestions plugin](../Tools/hermes-bot-suggestions/)
  handles `command.dispatch`; Neo does not offer either suggestions slash command in the composer.
  Without the plugin or pending suggestions, the section is hidden.
- **Past runs** (a Bot picked in the filter, or from its row): that Bot's `RoutineRunsView`. A run opens in
  Chats, read in the profile that keeps it (`RoutineBoard.chatProfile`: the run's `profile`, else
  its Bot), as Tasks opens a run.
- One `/api/jobs` read and one `cron.manage list` per Bot per refresh, on appear, on reconnect and
  on pull to refresh. A failed read is named: "Couldn't check: routines for Ada. Routines from
  there may be missing.", or "routines" alone for the gateway's own list, with Check again.

**A run opened from a Bot's Routines sheet** (`RoutinesView` → Past runs) closes the sheet first
and opens once it has gone, read in the run's profile (`openLedgerChat`), never through the
gateway's own chat API: a Bot's run is kept in its own profile's store, and the gateway's
`GET /api/sessions/{id}/messages` answers 404 for it (`gateway/platforms/api_server_store.py`
`_get_existing_session_or_404`).

What to check: `-HERMES_OPEN tasks` against the mock shows Morning briefing and Check NAS
backups as Automations beside Research Buddy's, Ada's and Ops's routines; picking Research Buddy in the
filter shows only its own, Automations only the gateway's two; a switch flips at once; Past runs → a run
opens its chat with the reply. `POST /api/mock/ledger-source {"profile_id": "ops", "unserved":
true}` and Check again: Ops leaves the filter and the note names it.

## 11. Board projection into the Vault

A chosen Vault checklist section mirrors the Board: task ID, state and an evidence link, rendered
from Board `task_events` through a cursor. Kanban stays the only work record; the Vault page is a
projection and is never read back as state. The module is `Tools/hermes-bot-harness/projection.py`
(stdlib only, also a CLI), with fixtures in `tests/test_projection.py`; the plan is
[neo-autonomy.md](neo-autonomy.md) §5 PR 5.

### Where each Board's note lives

Each Board projects into its own project's folder in the Vault, not into a fixed file and never
into the Vault root `BOARD.md`. The target is resolved per Board, read-only, from Hermes's projects
store (`<hermes home>/projects.db`: `projects.board_slug` names the project, `project_folders`
holds its folders):

1. **Linked folder.** When the Board's project has a folder under `projection.vault_root`, the
   note is `BOARD.md` in that folder. The owner links a folder this way with Neo's "Add Folder…"
   on the project; workers use only the primary folder, so a linked Vault folder changes no worker
   behaviour. Folders outside the Vault root (code checkouts) do not count.
2. **Several Vault folders.** A project with more than one folder under the Vault root refuses
   (`multiple_vault_folders`) and names them; nothing is written.
3. **Project slug.** Otherwise the note is
   `<vault_root>/(600) Work/Projects/<project slug>/BOARD.md`; the folder is created when missing.
4. **No project.** A Board with no project (no matching `board_slug`, or no projects store) goes to
   `<vault_root>/(600) Work/Projects/_boards/<board slug>.md`.

The Vault root `BOARD.md` is never written (`root_board_forbidden`); a project folder equal to the
Vault root does not count as a linked folder. A project path or target that leaves the Vault root
is refused (`path_outside_root`): a `..` component, an unsafe project slug, a folder that resolves
outside the root through a symlink, or a target that resolves out. The projects store is opened
read-only (`mode=ro`, `PRAGMA query_only`), is never created when missing, and leaves no
`-wal`/`-shm` sidecars when it is quiet. `projects.db`, the Board database and every other piece
of Hermes core state are never written.

The configuration names the Board, the Vault root, the section name and the writer flag:

```yaml
projection:
  board: neo
  vault_root: ~/vault-write
  section: neo-board
  writer: false
```

`projection.file` is refused (`config_invalid`): the target comes from the Board's project.

### Markers, new notes and the checklist

An existing note must already contain both marker lines, each exactly once and in order:

```markdown
<!-- hermes-bot-harness:projection:start section="neo-board" -->
<!-- hermes-bot-harness:projection:end section="neo-board" -->
```

Everything outside the two marker lines is never touched. A missing, duplicated or reversed marker
refuses the run before any write. An existing file without markers is never adopted; delete it to
let the projection create its own note.

A missing note is created with the Vault frontmatter and a one-line header linking the Board:

```markdown
---
tags: [board, neo]
created: 2026-12-16
updated: 2026-12-16
---

# [Hermes Neo Board](board://neo)

<!-- hermes-bot-harness:projection:start section="neo-board" -->
- [x] t_abc123 · done · [evidence](board://neo/task/t_abc123?run=7&event=42)
- [ ] t_def456 · ready · [evidence](board://neo/task/t_def456?event=44)
<!-- hermes-bot-harness:projection:end section="neo-board" -->
```

`tags` carries the Board slug; `created` and `updated` record the day the note was created. They
are written once with the new note. Later runs splice only between the markers and never rewrite
the frontmatter, the header or any human text around them. The header title is the project's name
(`<name> Board`) or, for a Board with no project, `Board: <board slug>`.

### The checklist

Fixed order by task ID, one line per non-archived card:

```markdown
- [x] t_abc123 · done · [evidence](board://neo/task/t_abc123?run=7&event=42)
- [ ] t_def456 · ready · [evidence](board://neo/task/t_def456?event=44)
```

- `[x]` is used only for `done`; every other state uses `[ ]` and writes the state word from
  `tasks.status`.
- The evidence link carries the stable IDs: the task ID in the path, then `run` and `event` when they
  exist (the latest run for the task and the latest event at or below the cursor).
- Titles, bodies, results and raw experience records are never copied into the page; the projection
  only links to task, run and event IDs.
- Archived cards leave the checklist. State is read from the Board database only, never from the
  Vault section.

### Cursor

The projection reads `task_events` rows with `id` above the stored cursor (`ORDER BY id`) and renders
the checklist for every event at or below the new cursor. The cursor is harness bookkeeping in
`<hermes root>/plugin-data/hermes-bot-harness/projection/<board>.<section>.json`, not a Vault page
and not a Board record. It advances only after a successful writer apply; losing it re-renders the
same bytes and does not write again. Moving a Board to another note (for example after linking a
Vault folder) keeps the cursor: the new note is rendered with the whole checklist.

### Dry-run and writer mode

Dry-run is the default: it prints the resolved path and why (linked folder / project slug / no
project) above a unified diff of the target file, and writes nothing (no file, no folder, no state,
no cursor). Writer mode sits behind a flag that is off, `projection.writer: true` (or `--writer` on
the CLI), and the writer step refuses when the flag is off.

```sh
python3 Tools/hermes-bot-harness/projection.py --db <board kanban.db> --board neo \
  --vault-root <vault root> --projects-db <hermes home>/projects.db --section neo-board
# add --writer to write, --dry-run to force a dry run, --json for the structured result
```

`--projects-db` defaults to `$HERMES_HOME/projects.db` when that variable is set. The structured
result carries the resolved `target`, the `reason` (`linked_folder`, `project_slug` or
`no_project`), the `project` slug and whether the note is `new_note`.

### Write safety and the remaining race window

The Vault API can overwrite a file and gives no compare-and-swap guarantee; `hermes-mcp` is not
changed in this plan. The writer therefore:

1. hashes (`sha256`) the bytes between the markers when the diff is built;
2. immediately before writing, re-resolves the target and re-reads the file; a missing note whose
   file appeared in the meantime aborts with `stale_revision` and the new file stays;
3. finds the markers again and hashes the section again; a different hash aborts with
   `stale_revision` and the human edit stays;
4. splices the new section into the freshly read prefix and suffix, so an edit outside the markers
   is preserved byte for byte (and a new note's frontmatter and header are never rewritten);
5. creates the project folder only in writer mode, inside the Vault root, after the target checks;
6. skips the write when the composed bytes equal the file (the same event twice gives identical
   bytes and no second write), otherwise replaces the file atomically (temp file and rename, file
   mode kept; a new note gets mode `0644`);
7. refuses a path outside the Vault root (a `..` project folder or slug, a symlink out, a target
   resolving out), the Vault root `BOARD.md`, a project with several Vault folders, several
   projects claiming one Board, a missing Vault root, a missing Board and a closed service.

The hash check is not a lock. Between the writer's last read and hash and its atomic rename,
another writer (a person in Obsidian, LiveSync from the Mac, another device) can change the file;
the rename then overwrites that change. The window is short (one read, one hash, one temp write)
but real, and an edit made after the rename wins until the next projection run. The harness lock
only serializes projection writers on this host.

### Rollback

With `projection.writer: false` (the default) or the `projection` block removed, the projection
only ever dry-runs: it writes nothing to the Vault or its cursor state, nothing in Kanban calls it,
and Kanban works unchanged. A written section is plain Markdown and can be edited or removed by
hand between the markers; turning the writer off stops further updates.
