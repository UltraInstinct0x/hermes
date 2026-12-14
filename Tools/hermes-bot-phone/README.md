# hermes-bot-phone (box plugin)

Moved from hermes-bot-app@c2862193 on 2026-12-09.

Neo's iPhone as a connected app for the Bots. The phone shares only what the person turns on in Neo
(Settings, Phone for your Bots): calendar events, reminders, the alarms and timers Bots set, and the
Shortcuts they list. The Bots read that copy and ask for changes; the phone applies them with Apple's
APIs (EventKit, AlarmKit, the Shortcuts app) once the person approves. This replaces screen control
(hermes-phone-use) for these jobs.

The design follows Hermes Conduit's phone sharing (MIT, see `LICENSE-conduit`): the phone pushes what it
shares, tools read it and say how old it is, writes are pending changes, the phone is woken to apply them,
and updates and deletes always ask. Conduit's relay, sealing, voice answers, contacts, photos, Focus and
phone status are not part of this first slice.

## Pieces

| Piece | Where | Runs in |
| --- | --- | --- |
| `neo_calendar`, `neo_phone` tools | `tools.py`, registered in `__init__.py` | each Bot's gateway process |
| the store | `store.py`, `<hermes root>/hermes-bot-phone/phone.sqlite3` (0600) | both |
| Neo's routes | `dashboard/plugin_api.py`, `/api/plugins/hermes-bot-phone/*` | `hermes serve` |
| the wake | `wake.py`, through `hermes-bot-push`'s intake | the Bot's process, a daemon thread |
| telling the asking chat | `tell.py`, a poller started by `register()` | the gateway (each profile's copy) |
| telling the chat that raised a Board card | `board.py`, `<hermes root>/hermes-bot-phone/board.sqlite3` (0600), read by the same poller | the gateway (each profile's copy) |
| the push | `Box/bff/push-planner.mjs`, event `phone.changes` | the BFF |

### Tools

- `neo_calendar`: `overview`, `events` (from, to, query, calendar), `next`, `reminders` (status, list, query),
  `pending`; writes `add_event`, `update_event`, `delete_event`, `add_reminder`, `update_reminder`,
  `complete_reminder`, `delete_reminder`.
- `neo_phone`: `alarms`, `shortcuts`, `pending`; writes `set_alarm` (at, or time + repeats), `set_timer`
  (seconds), `cancel_alarm`, `run_shortcut` (a listed shortcut, optional input text).
- Both: `cancel_change` (change_id) takes back a change still waiting, when the chat already settled it. Only the
  profile that asked can (when the change recorded one). The phone isn't offered it again; it reads `withdrawn`.

Each tool is offered only once a device shares what it needs. Reads say `as_of`. An all-day event gives its
`date`, and `last_date` (inclusive) when it spans days; `next` counts all-day events too. Every write is checked
here first (times with offsets, lengths, http(s) links, a writable calendar, an item id the phone listed, a
shortcut the person listed) and answers `waiting_for_approval` or, for an add the person lets Bots make
without asking, `queued`. Updates, deletes, completions, cancels and Shortcut runs always ask. Tools never
raise, and a delegated subagent is refused (Hermes' delegation flag, else the ids `subagent_start` reported).

### Neo's routes (behind `hermes serve`'s auth; the BFF adds it on `/gw/<id>/api/*`)

| Route | Body / query | Answer |
| --- | --- | --- |
| `POST /sync` | `{device: {id, name, time_zone, app_version}, sharing: {calendar, reminders, alarms, shortcuts, auto_add}, datasets: {calendars, events: {from, to, items}, reminders, alarms, shortcuts}}` | `{ok, changes}` (the changes waiting for that device) |
| `GET /changes` | `?device=<id>` | `{ok, changes}`; each change carries `profile`, the Bot that asked, when the plugin recorded the asking chat (Neo shows it under that Bot in Bots → Needs You) |
| `POST /outcome` | `{device_id, change_id, outcome: applied/dismissed/failed, note?, result?, item_id?}` | `{ok, state}`; the first answer stands |
| `POST /forget` | `{device_id}` | `{ok, forgotten}`: everything about the device goes, its finished changes too; one still waiting stays as a bare `lost` entry with no details |
| `GET /info` | | `{ok, version, wake: ready/no_push_plugin/no_secret}` |

Refusals are `{ok: false, error, message}` with 400, 404, 409 or 413. Each sync replaces a shared dataset
whole; a dataset the phone no longer shares is deleted at once.

A change waits a week (a Shortcut run an hour). Expiry stops the phone starting it: Neo skips a change past
its `expires_at`. It doesn't erase what the phone did with a change it had already fetched, so an outcome for a
fetched change is taken even after the deadline (and a Bot that was told `expired` hears the real outcome), while
one for a change the phone never fetched answers `expired`. This holds whether or not a Bot's `pending` swept
the change to `expired` first.

### Telling the asking chat

The Bot learns an outcome when it happens, not when it next polls. A write records the chat it was made in: the
gateway route key bound for the running turn (`gateway.session_context.bound_session_key()`, never `os.environ`), the
session id and the profile. When the phone reports an outcome (`applied`, `dismissed`, `failed`), `record_outcome`
marks the change's tell due in the same write; a duplicate answer, an expiry, a lost change and one the Bot took
back are never told.

The route runs in `hermes serve`, which has no plugin context and can't start a turn. So `tell.py` polls (every 3 s,
one small read) in each profile's copy of the plugin, only where a live gateway takes plugin turns, and claims the
due tells of its own profile. Claiming marks the tell told (and the change reported) before the turn is asked for,
so it never fires twice, from two processes or after a crash. It then calls `ctx.inject_message(note,
session_key=<route>)`. In Hermes Agent `eb729a56` that is `hermes_cli/plugins_injection.py:12-70` →
`gateway/run_plugin_injection.py:154-233` (`_schedule_plugin_message_injection`) → `:359-371`
(`_dispatch_plugin_local_injection`; `:295-309` takes only a live local session of the plugin's own profile) →
`:489-518` (`_admit_plugin_injection`: the session's durable FIFO, behind a running turn, as an internal event).
A Bot Chat's route key is `agent:<profile>:local:dm:<the id it was created with>` (`gateway/session_local.py:407-413`)
and its live session is registered under the root of its compression lineage (`gateway/session_authority.py:308-341`),
so a compacted chat should still be found by the key recorded before compaction. That is read in the source, not
tried on a live gateway.
Core needs `plugins.entries.hermes-bot-phone.allow_gateway_injection: true` in that profile's `config.yaml`
(`hermes_cli/plugins_context.py:507-515`).

The note is one line: `[Phone change ch_… was applied on <device>: <the Bot's summary>]`, that it comes from the
plugin, where the details are (`pending`: the phone's note and a Shortcut's output stay there), and that the Bot may
reply with exactly `[SILENT]`. The admitted event is internal, so core lets a bare `[SILENT]` reply vanish
(`gateway/response_filters.py:300-315`, `:342-365`).

A tell no host took (the chat isn't a live session, the permission is off, the gateway is restarting) is tried again
after 30 s, 2 min, 10 min and 30 min, then left to `pending` and the next write's `earlier_changes`. A Bot that read
the outcome in `pending` before the poll isn't told again.

### Telling the chat that raised a Board card

The same rule for Board cards (decision (a), S35 §4.3's fallback): when the person answers a card in Needs You, the
chat that made the card hears it at once. Neo answers with a comment (author `dashboard`) and then moves the card to
Ready, which unblocks it; the dispatcher starts a worker, and core's notifier never wakes the origin chat for
`unblocked` (`gateway/kanban_watchers_notifier.py:47-50`). `board.py` fills that gap. The worker run is unchanged.

- **Where the chat comes from.** A `post_tool_call` hook records, for each successful `kanban_create`, the route key
  bound for the turn that called it (`bound_session_key()`, as a phone change records it) and the profile. Core emits
  that hook from the agent's tool executor on the turn's thread (`agent/tool_executor.py:304-317` →
  `agent/inline_tool_executors.py:35-52`) and runs the callback in a copy of that context
  (`hermes_cli/plugins_dispatch.py:388`), through the plugin manager of the turn's profile
  (`hermes_cli/plugins.py:924-943`, `:1125-1152`). Only the gateway records (the process
  that can tell the chat later; `hermes serve`'s desktop host records nothing). A dispatcher worker
  (`HERMES_KANBAN_TASK`) records nothing either; its cards are traced back through the `created` event's `creator_task_id`
  while the session stays the same, at most 6 cards up, as Neo's `BoardCardChatOwner` does.
- **What counts as an answer.** An `unblocked` event whose cycle, from the latest move into Blocked before it, was a
  block waiting on the person (`needs_input`, `capability`, or untyped, as Needs You counts them) and holds a
  comment from the person: author `dashboard` (Neo, the web Board) or `desktop` (the desktop app). A Bot's comment carries its profile name and never counts. The answer is keyed on its
  `unblocked` event: two comments before one move are one answer (the latest is quoted), a card that blocks and is
  answered again is a new one.
- **Reading the boards.** Each tick (3 s) reads every board's `kanban.db` read-only (the paths core's notifier uses)
  for `unblocked` events after this profile's cursor. A board seen for the first time is only marked, so answers
  from before the plugin looked are never told.
- **Telling.** Each profile's copy claims only its own chats' answers. Claiming marks the answer told before the turn
  is asked for. A card that is done, archived or gone by then is skipped: its worker finished, and core's notifier
  tells the chat that. A note no host took is tried again after 30 s, 2 min, 10 min and 30 min, then given up
  quietly.
- **The note.** `[Board card t_… answered: "<the first 200 characters of the answer>"]`, then that it is automatic,
  that the card's worker carries on with the answer, so the Bot must not redo that work or comment on, unblock or
  complete the card, and that it may reply with exactly `[SILENT]`. The answer text is read from the card when the
  note is made; `board.sqlite3` keeps no answer text.
- **Not told.** A card made outside a chat's turn (the CLI, the dashboard, cron), one made before this version, and
  answers in a profile without this plugin.

### The wake

After queueing, the tool posts `{type: "phone.changes", changeId, kind, auto, title, summary, deviceId, expiresAt,
profile}` to the BFF intake the way `hermes-bot-push` does, by loading that plugin's own `core.py` (its URL, secret
file and loopback-only poster). That post stays on the box (loopback, shared secret). The BFF pushes only to the one
Neo registration whose `phoneDevice` is that `deviceId` (Neo sends it with its push registration while it shares);
no match means no push. The push's APNs expiration is capped at the change's `expiresAt`, and a change already
past it is not pushed. Neo fetches the change by id and acts on that id only. A missing `hermes-bot-push`, no
secret or a BFF that is down is one journal line; the phone gets the change when Neo opens.

### What Apple sees

APNs never carries a change's words. Neo registers an X25519 public key (`phoneKey`) with its `phoneDevice`; its
private half stays in Neo's Keychain. The BFF (`Box/bff/phone-seal.mjs`) seals the Bot's name, the line it asks
with and the summary (an event's title and time, a list, a recurring change's scope, a Shortcut and its input)
to that key, the same way the `hermes-app-push` plugin seals its notices (X25519, HKDF-SHA256 with info
`hermes-app-push v1`, ChaCha20-Poly1305), and Neo's notification service opens it with the same code.

| Push | In the clear | Sealed for that phone |
|---|---|---|
| a change that asks | `aps.alert` "A Bot wants to change your phone" (or "... to run a shortcut") · "Open Neo to see it.", `aps.category` `neo.phone.change` / `neo.phone.run`, `neoPhone {changeId, deviceId}` | `neoPhone.sealed`: `{changeId, kind, title, body}` |
| an add without asking | `aps {content-available: 1}`, `neoPhone {changeId, deviceId}` | nothing: Neo fetches the change |

So Apple can still see: that a Bot wants a change on this phone, whether it is a Shortcut run (the category) or
an add made without asking (a silent push), the time of each push, the device token and topic, the change id and
the random sharing id, and the sealed part's length. If the extension can't open it (no key yet, an older Neo, a
wrong key), the notification keeps the kind-level text, and Approve / Decline still answer the change by id.

## Deploy (for Goku; nothing here has been deployed)

Upgrading from 0.2.0: nothing to migrate. `board.sqlite3` is created on the gateway's first tick, and only cards made
after the restart are told. The gateway flag is the same one as 0.2.0's.

Upgrading from 0.1.0: the store moves to schema 2 by itself on first open (new columns, no data change). Add
`plugins.entries.hermes-bot-phone.allow_gateway_injection: true` to every profile config that enables the plugin
in the same restart: the tool notes now say the chat is told, which is true only with it.

1. Merge this PR and pull it on the box.
2. Copy the plugin to the root plugins folder, without its tests:
   `rsync -a --delete --exclude tests --exclude __pycache__ Tools/hermes-bot-phone/ ~/.hermes/plugins/hermes-bot-phone/`
3. Enable it where it is needed, with `hermes plugins enable hermes-bot-phone` or by adding `hermes-bot-phone` to
   `plugins.enabled` in each config:
   - the launch profile `hermes serve` runs under (its routes mount only when enabled there);
   - each Bot profile that should have the tools (for example `~/.hermes/profiles/hermesbot/config.yaml`).
4. Check `hermes-bot-push` is installed for a Bot profile (`~/.hermes/profiles/<bot>/plugins/hermes-bot-push/`)
   and that the BFF has APNs set up (`runtime/bff/push-intake-secret` exists). Without them, changes still work
   but wait until Neo is opened.
5. Deploy the BFF change (`Box/bff/push-planner.mjs`, `apns-registry.mjs`, `phone-seal.mjs`) and restart the BFF.
6. Restart `hermes serve` and the gateway when no turn or prompt is open, so both load the plugin. This is a
   gateway restart: do it when convenient.
7. Check: `curl` through the BFF with a paired device, or open Neo, Settings, Phone for your Bots: the row
   should say the box is ready. `GET /api/plugins/hermes-bot-phone/info` should answer `wake: ready`.

Rollback: disable the plugin (`hermes plugins disable hermes-bot-phone`), restart, and delete
`~/.hermes/hermes-bot-phone/` to drop what the phone shared.

## Tests

```sh
HERMES_SOURCE=<hermes-agent checkout> <its venv>/bin/python -m pytest Tools/hermes-bot-phone/tests
```

Without `HERMES_SOURCE` the Hermes loader tests skip; the store, tools, routes (with fastapi) and wake tests
still run. Everything runs in a throwaway `HERMES_HOME`; nothing touches `~/.hermes`.
