# Neo requests

Generate the Neo project with `xcodegen generate --spec neo.yml`, then open
`Neo.xcodeproj` and choose the Hermes scheme. `project.yml` is the upstream
base; Neo bundle identifiers, signing settings, and targets belong in `neo.yml`.

## Needs You

On compact iOS the hub uses the [shared hideable header](neo-interface.md#inbox-and-gateway-header).

Open **Needs You** directly from either sidebar mode. The hub shows open approvals and questions
across connected profiles and gateways, including chats not open on this device. Waiting chats
not already represented by a request and group chats waiting for approval appear below them.
A card's source opens its owning chat
or Bot Chat when that gateway is available locally. The hub refreshes on connect, when the app returns or the network comes back,
on request frames, native approval/question events and session changes, and every 30 seconds
while visible. Settled notification links still open the owning chat without showing answer controls.
Live and unsupported ledger sources are scanned through session snapshots, including
native `prompts`, without opening a chat. A native request keeps its runtime id for answering
and the listed session id for opening its chat. Successfully checked sessions replace stale box
requests; an unreachable session never counts as an empty one. When a request settles locally,
its card slides into **Earlier** without answer controls (or moves without animation with
Reduce Motion). It stays there as the box catches up; stale copies neither reopen it nor
duplicate it. Failed sends stay pending and can be retried.
The box ledger is read-only. To answer
an approval, Hermes attaches to its owning session and verifies the raw request ID in its
live snapshot. Allow Once appears only when the whole command is shown, including long scripts.
Canonical native prompts don't require legacy `tool_name` or `smart_denied` fields to be
reviewed in the app. Flagged commands show the safety warning and **Run Once Anyway**, never
a plain Approve action; notifications and the Lock Screen retain their stricter restrictions.
Edits, memory saves, payments and requests Hermes can't verify open their chat instead.
Requests show the Bot and chat
when known; a chat already represented by its request doesn't repeat below the ledger.
Pending cards start collapsed. Tap their summary to reveal **Approve** (once), **Reject**,
or single-choice question rows matching the chat card, plus **Type an answer** to open the
owning chat. The full verified command or question stays above its actions; a collapsed card
never sends an answer. Multi-select and multi-question requests open their chat instead.
The same cards appear in Bots → Needs You for the selected gateway's visible, search-matching
profiles, without repeating the represented Bot row. Groups and unrepresented waiting Bots
keep their existing rows. Responses recheck the exact request and use its owning profile;
stale requests settle without sending. Earlier entries are receipts, not expandable controls.
Earlier groups chat and Board receipts into Today, Yesterday, and Older and can load older box entries.
The hub keeps Earlier visible next to an "All caught up" message when all sources were checked
and nothing is pending. A gateway without Bot Mode offers a setup link instead. If a source
couldn't be checked, the hub's note names it and why, using the names Setup uses: a gateway that
is offline or needs a sign-in, a Bot that didn't answer, refused access or failed, or a source
whose chats couldn't all be opened to look for requests ("box · writer: 2 chats couldn't be
checked"). Bots of one gateway that failed the same way share one phrase ("mac: default,
freeworker, and poke-mac didn't answer"). A Bot's "didn't answer" isn't "offline": the box reads
a gateway's profile list first, and a gateway that didn't answer that is one source with no Bot
("mac is offline"); a Bot's own read ran out of the box's time (3 s for the whole gateway,
`box/bff/ledger.mjs`) or lost its socket. A Bot the gateway doesn't serve isn't checked and isn't
named: the box lists every profile under the Hermes root and reports the gateway's
`profile_mismatch` refusal as `not_authorized` (`box/bff/ledger-rpc.mjs` `replyFor`), so for each
refused Bot the app asks the gateway itself, through the box, and leaves the Bot out when it says
`profile_mismatch` (`ProfileServing`). Any other refusal stays "refused access". One unreadable chat keeps its
source unchecked, so the note stays until that chat opens again or leaves the list. Check Again
reads chat request sources again and reads "Checking…" until that read is published,
independently of the Boards.
The box doesn't report outcomes or answerers. "Answer
sent from this device" means the app wrote the answer, not that the gateway confirmed it won.
Per-profile connection diagnostics stay out of this feed; setup details live in Settings.
Without the box, available chat snapshots show open requests and the hub keeps settlements
seen by this app run, but older gateway history isn't available.

## Board questions

A Bot that needs a decision and can wait for it blocks its Board card instead of holding a chat
open (S35 Phase 1). Those cards are Needs You's durable requests: they stay until someone
answers, survive gateway restarts and have no timeout. Needs You reads them from the cards
themselves on every connected gateway, on every board, each time it reads the request ledger;
there is no second inbox and nothing about them is kept on the device.

- **Which cards.** A card in Blocked whose block waits on a person (`needs_input`, `capability`
  or an untyped block): `BoardCardAttention.needsYou`, the one rule a Bot Chat's card badge counts
  "needs you" by too. Stopped and Triage cards have their own card here (below).
- **Stopped and Triage cards.** A `transient` block (a maybe-flaky failure), a run that gave up
  after its tries, and a card in Triage (one blocked twice for the same reason moves there,
  `block_loop_detected`) ask nothing, but nothing moves them on until a person does, so they wait
  here too (`BoardFollowUp`), from every board on every connected gateway: Goku found Apollo's
  stopped and App Dev's Triage cards only in their Bot Chat's card list (2026-12-15). Each shows
  the Bot Chat's badge ("Stopped", "Stopped after 3 tries", "Triage"), the title, the failure or
  latest summary, and the Bot, board and gateway. A stopped card offers the Board's **Retry**
  (`PATCH {status: "ready"}`) and **Mark Done** (`PATCH {status: "done", summary}`, `docs/board.md` §1) where the workflow
  allows them; a 400 or 409 refusal shows in Hermes's words on the card; every card opens on its Board from its tree and in its chat from the chat icon
  when it came from one. They count in "Waiting for you" and the nav badge, and leave once moved,
  here or on the Board. Without the workflow they still show, with no buttons.
- **Drawn like their Tasks row.** A Board card here is the same record as its row in Tasks
  (`TaskFeedBuilder.entry(for:)`), so its card shows that row's parts (`docs/neo-tasks.md` §1):
  the status glyph, the title with its short age, the outcome line ("Failed · Stopped after 3
  tries", "Stopped", "Triage"), and the tree of what its run made, the card first, then the
  chat's artifacts, files, helpers and cards (three, then "+N more", which lists the rest in the
  card). A question card shows the tree once expanded. Buttons are only for acting: Retry is the
  filled button and Mark Done the bordered one (`borderedButton`), sharing the card's width.
  Opening goes elsewhere: tapping the card opens or closes its details, the tree's first row
  opens the card on its Board, a file row opens the file in its chat's Inspector (the iPhone sheet
  at full height; a relative path is in the chat's working folder), and the chat icon at the top
  right opens the chat it came from. The chevron comes last, after the chat icon, the same size and
  on the same line.
- **Using the screen.** The cards waiting now sit in a grid of columns at least 340 points wide:
  one on an iPhone, two or three on an iPad or a Mac window, up to 1080 points. Headers, waiting
  chats and Earlier keep the 660-point reading width. Each waiting card shrinks a little and
  fades as it scrolls toward an edge, so the ones in view stand out; Reduce Motion keeps the size.
  The list and its grid are laid out whole, not lazily: a lazy list guesses the height of what it
  hasn't built, and as details opened the guess swung and the scroll position jumped back.
- **Focus line.** A line 40% of the way down the visible area, between the header and the
  Composer, opens what scrolls up past it: a card opens once its top crosses the line, and inside
  it each detail (the outcome, the question, every row of the tree) opens on its own the same way,
  showing all its text and, for a file or link, where it lives (`FocusLine`). What's behind the
  line stays open; what's ahead stays compact. Things close again only out of sight: below the
  visible area as you scroll back up (never at the end of the list), and above it, under the
  header, once the scroll stops and what opened has finished moving; above, a card closes once
  all of it is out of sight, and its details with it. What closes above closes
  without animation and the scroll moves up by its height, so opening and closing never move what
  you're reading. Scrolled back into view from the top it stays compact until it goes below the
  line and comes back up past it. While scrolling slower than 400 points a second the line moves
  every 80 ms; a faster scroll moves it only once it stops. A card resolved or a detail opened
  moves what's below it, and that settles the line too, without a scroll. At the end of the list
  the line drops to the bottom of the visible area so the last cards open too. A tap still opens
  or closes any card, and a card opened by hand shows all its details, the whole question
  included, wherever the line is; a card closed by hand stays closed until it goes below the line
  and comes back, and a card with an answer being typed or a move being sent stays open. Only
  Needs You does this; Home's cards and search results keep their own state.
- **Open Chat.** Expanded, a card that came from a chat offers it, opened in the profile that made
  the card (`docs/board.md` §1).
- **Phone changes.** A phone change waiting for Approve or Decline shows here as its own card
  (`docs/neo-phone.md` §2), counted in "Waiting for you".
- **What it shows.** The card's title, its question (the latest `blocked` event's reason, else
  its latest summary, as the Board shows it), the Bot it's assigned to, the board and gateway,
  and when it was asked. Cards count in "Waiting for you" next to approvals and questions, newest
  first, and keep "All caught up" away while any waits.
- **Answering.** Expand the card, type an answer and choose **Reply and Continue**, the Board's
  words for the same action. Neo reads the card again first and sends only while it still waits
  on the same block; otherwise the card leaves with "No longer waiting". The answer is added as
  a comment (`POST /tasks/{id}/comments`, author `dashboard`), then the card moves to Ready
  (`PATCH {status: "ready"}`), which unblocks it: the gateway puts it back in Ready, Review or
  To Do, wherever it left off, and the dispatcher picks it up. If the move fails after the
  comment went through, trying again doesn't post the comment twice. A refusal shows the
  gateway's reason in the Board's words.
- **After answering.** The card moves to Earlier with your answer and where the card went.
  Those receipts last for this app run; the answer itself stays on the card as its comment.
- **The chat that raised it hears it.** The chat whose `kanban_create` made the card (or, for a
  card a worker made, the chat behind its `creator_task_id`) gets one note with the first 200
  characters of your answer and starts a turn; it may answer `[SILENT]`. The note says the
  card's worker carries on, so that Bot doesn't redo the work. Cards made before box PR #65
  have no recorded chat and wake nothing (`Tools/hermes-bot-phone`, `board.py`).
- **Each block is its own question.** A card that blocks again, or is moved to Blocked on the
  Board, asks a new question: it comes back with an empty answer field, and the earlier answer
  keeps its own receipt.
- **Fixed choices.** Cards carry no machine-readable options yet (the S35 card contract has
  `type` and `subject_ref` only), so every answer is typed.
- **Can't read a Board.** A gateway without the Board (no kanban plugin, or it's turned off) has
  nothing to check. A Board or card detail that answers with an error is named by gateway in a
  note with its own Check Again. Other readable questions still count, even on the same board.

## Widget questions

A Bot can ask with a widget in its reply instead of a native prompt: an `approval`, a `choice`
question or a `form` ([widgets.md](widgets.md) §5). The widget store on the gateway is the
request: it stays until someone answers, a Bot resolves it or it expires, across restarts. Needs
You reads it with the ledger on every connected gateway (`/app-widgets open`, [widgets.md](widgets.md)
§11, Neo's copy of the plugin), once per Hermes when two gateways are the same one. Nothing about
it is kept on the device.

- **Which widgets.** Approvals, questions and forms at the top level of a reply, not suggested
  follow-ups, not answered at their newest revision, unresolved and unexpired, and not replaced by a
  newer widget in the same chat (`supersedes`), from every Bot and chat, hidden Bot Chats included. An update that
  asks again is a new question.
- **What it shows.** The kind (Question, Approval, Form), the title and the question, then the Bot,
  the chat (its Bot Chat, or the chat's title) and the gateway, and when it was asked. A private
  widget shows only "Private request". They count in "Waiting for you", newest first among
  themselves, and keep "All caught up" away. A chat a question stands for isn't repeated under
  Waiting chats.
- **Answering on the card.** A single-select question whose options all show (up to 8) and differ by
  label or detail, with no answer behind Face ID, asked in a chat the app sends to (not Telegram,
  not a routine), shows its options as rows (label and detail) plus **Type an answer**, which opens
  the chat. Before an option goes, Neo reads the widget again (`/app-widgets open {"id"}`, then
  `get`) and sends only while the same revision still waits with the same options and none of its
  answers needs a signature; otherwise the card leaves with "No longer waiting". While the chat
  runs a turn, the option isn't sent (it would wait in Up Next, where it can be removed unsent): the
  card says the chat is busy and stays. The answer is the widget's
  own answer message, sent in its chat as a tap on the card would send it, and the Bot claims it
  before it acts ([widgets.md](widgets.md) §5, §6): a Bot's Bot Chat gets it whether or not it was
  opened on this device.
- **Answering in the chat.** An approval, a form, a private widget, a multi-select, a question with
  an action behind Face ID (`requires: authentication`), options that look alike, a longer list or
  a question from another platform offers **Open Chat**: the chat opens in the profile that asked,
  and the answer happens on the widget's card there, behind Face ID, the signature and the claim.
- **After answering.** The card moves to Earlier with your answer and "Answer sent from this
  device", and stays there for this app run even before the Bot claims it. Questions answered,
  resolved or expired anywhere in the last day are under Earlier too, with how they ended.
- **Can't read the questions.** A gateway without the widgets plugin has nothing to check. A
  gateway whose plugin is the published copy (no `open`), whose read failed, or whose plugin runs
  only in a Bot with no open chat to read through is named in a note with Check Again, and "All
  caught up" stays away. The app's own plugin install pins the published copy, so the note says to
  copy Neo's `Tools/hermes-app-widgets` into the profiles there and restart the gateway.
- **Everywhere Needs You is.** Bots → Needs You lists the same cards for the gateway's listed Bots,
  with the same answer, Open Chat and Earlier, and doesn't repeat a Bot a card stands for. The
  Watch lists them with the other requests ([watch.md](watch.md) §3). The Needs You tab's count,
  the Bots list's Needs You count (each asking Bot once, a phone change's too), the app badge and the Dock badge count them (`ShownRequests`, by chat, so a waiting chat with a
  question counts once). The request Live Activity and its count include them: the box BFF reads
  the widget store in the Hermes root (`Box/bff/widget-requests.mjs`, also when the BFF runs as a
  profile) and each opens its chat, never answers from the
  Lock Screen; a private one says "Private request".

## Request Sources in Setup

Unavailable sources stay visible; connected sources collapse into one count. A source shows
the local Bot or gateway name only when the gateway identity matches. Otherwise it is labelled
Request source. Source Details shows the gateway and profile IDs, status, fallback, setup
steps, and Check Again. Source statuses count in the Setup summary.

A working box ledger is Ready. Without the box read view, available chat snapshots still show
open requests, but not their history. A source whose chats couldn't all be checked is Can't
check, with how many, even when the box read its ledger, so Setup and the hub's note agree. Not authorized means the profile needs a sign-in with
access; an offline or failed source is Can't check. Check Again refreshes these states without
opening or answering a request.

## Quick actions and Watch

On iPhone, when Neo is paired with the box on a gateway’s host, Needs You and Watch
Requests try that box’s ledger with the device credential, then the configured gateway’s
ledger if the box ledger is unavailable. On Watch, native approvals and
clarifications are listed after checking that they are still pending; answer them in Neo.

- Native approval and clarify cards opened from Needs You or a Lock Screen link are checked
  against the session's `prompts` snapshot, not `open_requests`. While one is shown and the chat
  moves on, `session.resume` with `omit_messages` refreshes that snapshot. If the exact prompt and
  generation are no longer listed, the card leaves with "No longer waiting".

## Notifications and Live Activities

**Hermes Neo (iPhone).** Settings → Requests → **Requests on this phone** opts in to a
request-only Live Activity from the paired box. This does not turn on general chat alerts,
the always-on Bot activity, or a separate call activity. Tap the activity or a box request
alert to open its chat, or Needs You if the chat cannot be identified. Turn on
**Answer from the Lock Screen (experimental)** below **Requests on this phone** to add
actions to the Live Activity and the expanded notification. The switch is off by default,
only applies while **Requests on this phone** is on, and takes effect without relaunching.
If a previously shown answer button can no longer answer, it opens the request's chat.
If the box refuses the saved device credential, **Check again** reconnects on the
current gateway login and registers Neo's push tokens again.
Approval buttons appear only for a Box-certified plain
command that fits in full; other approvals always open the chat.
Clarification offers the single-select choices when they all fit, plus **Type an answer**,
which opens the same request in its chat. Free-text, multi-select and longer choice lists
open the app instead.

The activity and expanded Box alert share a Neo mark, request title, and **Waiting** or
the gateway's countdown. In the activity, **Approve once** is filled, **Deny** is destructive,
and choices share a row of equal-width buttons, with a compact **Type an answer** link beside
the question. Choices are available only when the entire question fits in two lines and
each choice label fits in full.
If the full layout does not fit, the activity shows a full-width link instead of offering
answers to a cut-off command or question. The expanded alert uses the iOS action menu.

An answerable native Box payload supplies `requestId` (the gateway's `prompt_id`),
`sessionId`, and `executionGeneration`. Answerable approvals also supply
`approvalKind: "command"` and the full, untruncated `command`. The current Box
cannot certify an ordinary command from official main, so approvals arrive as
`restricted` without answer identity. The tap looks up the unique matching ledger
row and opens that request's card, or Needs You if it cannot find the row.
Neo resumes the exact session on its signed-in
gateway socket without loading the transcript, checks the live prompt and displayed
content, then calls `approval.respond` or `clarify.respond` on that same connection.
Frame clarifications with a session and an exact `srq-` ID need no generation:
Neo verifies the live question and uses a frame response. If the Box omits
the session and choice fields, the notification opens the app instead.
There is no Box answer endpoint. An expired or replaced request is not retried against
another prompt.
If the request is no longer waiting or its ledger cannot be reached, an activity button asks
iOS to bring Neo forward on that request. If iOS does not allow the transition, the activity
still opens the exact request on a tap, and Neo posts a tappable alert when permitted.
If the ledger row is gone, Neo uses the link's stored session ID after verifying the bot's
gateway and profile. On a cold launch Neo identifies the owner with short status reads rather
than opening live rosters for unselected gateways. The Box lookup socket closes before Neo
opens the chat. If Neo cannot identify the owner, it opens Needs You instead.

For a local simulator check, launch a Debug build with
`-NEO_REQUEST_ACTIVITY_DEMO approval` or `-NEO_REQUEST_ACTIVITY_DEMO clarify`, then
lock the phone. This starts a sample request activity without contacting a box.
The approval demo uses a synthetic plain command (`approvalKind: "command"`), not an
approval payload from official Hermes Agent. Use the Settings switches to show or hide
the demo's answer buttons.
`-HERMES_OPEN settings` opens Settings.

With official Hermes Agent, approval and clarification notifications open their chat and
offer no answer buttons, including on the Lock Screen. The answer actions below require an
experimental HermesPush build with `HERMES_EXPERIMENTAL_LOCK_SCREEN_ANSWERS` defined and
gateway support for the exact-ID answer contract. That flag is off by default; legacy alerts
remain on.
The Neo Settings switch does not enable these upstream plugin notification actions.

### Upstream plugin compatibility

On a box with the loopback adapter, set `relay_url` to the adapter's address; it uses the same
relay API. There is no change to the default relay or to legacy routing.

Neo derives the APNs environment on the device from the build's `aps-environment` setting,
and always uses development on the simulator.

- **Question choices** or **Reply…** can answer a single-part, single-choice or typed `clarify`.
  The app looks up the exact `ledger_id` in the box's read view and calls the experimental
  `request.answer {id, result: {answers}, profile?}`. Without a ledger id, the notice must name
  the exact request in the session's `session.resume` snapshot: `clarify.respond {session_id,
  execution_generation, prompt_id, answer}` for an authority prompt, or `request.answer {id,
  result: {answers}}` for an older server request. If the exact request cannot be found or the
  question has several parts or accepts multiple choices, the app opens the chat.

## Local mock

For widget questions, `POST /api/mock/widget-ask {"profile": "ops"}` makes a Bot ask with a
`choice` widget in its Bot Chat while the app looks elsewhere (`"type": "approval"` or `"form"`,
`"private": true` for the other cards). Answering it from Needs You makes the Bot claim and
resolve it. `--widgets-upstream` plays upstream's plugin, without `open`.

For the request ledger, send `approve` in two different Bot chats to open two independent
requests. The mock serves the authenticated read-only `/bff/ledger` and
`/bff/ledger/history` endpoints. Use `--experimental-ledger-rpc` only to exercise the gated
future notification-answer contract. Use
`POST /api/mock/ledger-source {profile_id, state}` to set a source to `live`, `unsupported`,
`not_authorized`, `offline` or `error`, or send `{federation: false}` to simulate an older box.
`POST /api/mock/ledger-source {profile_id, unserved: true}` makes a profile one no gateway serves:
every socket call naming it is refused with 4001 `profile_mismatch` and the box reports it as
`not_authorized`. `{profile_id, late: true}` makes the box report that Bot as `offline` while its
gateway answers, as when the box's time runs out. Send `false` to clear either.
`POST /api/mock/answer-elsewhere` can take a `ledger_id` to settle one specific request.
`POST /api/mock/ledger-source {profile_id, unreadable_chats: N}` makes the first N of that
profile's chats (by stored ID) fail `session.resume` the way unreadable session storage does
(code 5000), so the hub's coverage note names them; send `0` to clear it.
