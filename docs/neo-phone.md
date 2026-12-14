# Neo: Phone for your Bots

Neo's iPhone is a connected app for the person's Bots. The person chooses what it shares (calendar,
reminders, alarms and timers, a list of Shortcuts); Neo sends a copy to the box plugin
`hermes-bot-phone` (hermes-bot-app `box/hermes-bot-phone/`). A Bot reads that copy with its tools and
asks for changes there. Neo applies a change with Apple's APIs when the box wakes it, or when it
comes to the foreground. It replaces screen control (hermes-phone-use) for these jobs.

The model follows Hermes Conduit's phone sharing ([kaishi00/hermes-conduit](https://github.com/kaishi00/hermes-conduit),
MIT License, Copyright (c) 2026 kaishi00). The EventKit source, the AlarmKit source, the Shortcuts runner and the
clock-time maths are adapted from its app; each file says so in its header.

iPhone only: the Mac never asks for or reads the calendar.

## 1. Settings

Settings → Calls → Phone for your Bots (`NeoPhoneSettingsView`, `Neo/App/Phone/NeoPhoneSettings.swift`):

- **Share with your Bots**: Calendar, Reminders, Alarms and timers, Shortcuts, each off by default. Turning
  one on asks iOS first (Full Access for Calendars and Reminders, AlarmKit for alarms); a refusal leaves
  it off and says where to allow it. Turning one off removes its copy from the box at the next sync;
  turning everything off tells the box to forget this phone (`POST /forget`).
- **Add without asking** (off by default): new events, reminders, alarms and timers apply at once and
  Neo posts a line saying what it did. Updates, completions, deletions, cancelling an alarm and running
  a shortcut always ask.
- **Phone change alerts**: Show details (the default) or Hide details. With Show details a change's notification
  reads with the Bot's line and the summary; with Hide details it reads only "A Bot wants to change your phone ·
  Open Neo to see it." (§4). Approve and Decline work the same either way.
- **Shortcuts Bots can run**: names as in the Shortcuts app, with an optional note for the Bots. Only
  listed shortcuts run, and each run asks first.
- **Waiting for you**: the changes waiting for an answer, each with Approve (Run) and Decline.
- **Recently**: what Neo did or turned down this run.

What is shared: events from 7 days back to 60 days ahead (3,000 at most), open reminders and those
completed in the last week (2,000 at most), the alarms and timers Neo set (AlarmKit doesn't list
others), the listed Shortcuts. Ids are one-way hashes of EventKit's (`e_`, `r_`, `c_`).

## 2. Applying a change

`NeoPhone` (`Neo/App/Phone/NeoPhone.swift`) decides with `PhoneGate` (HermesBox, tested in
`PhoneTests.swift`). The phone is where the person's choices are enforced; the box's `auto` flag is a
hint:

| The phone has | The change | Neo |
|---|---|---|
| the area turned off | any | answers `failed` with the reason, without asking |
| a shortcut not on its list | `run_shortcut` | answers `failed`, without asking |
| Add without asking on, and the box says `auto` | an add | applies it, then posts "Done for your Bot" |
| anything else | any | waits for Approve or Decline |
| the change already answered, or past its time | any | nothing |

Each change applies at most once: its id is claimed before it runs and kept (the last 300) in
`neo.phone.handled.v1`. Approve and Decline answer the change the person saw, by id; a change that
isn't waiting any more does nothing. An outcome the box didn't get is sent again at the next sync.

**Where a waiting change shows.** Three places answer the same change id through `approve`/`decline`,
so `PhoneGate` still decides and an answer in one (the claim) takes the change off the others and
removes its notification:

- the notification (sealed as §4 says, following "Phone change alerts");
- Needs You, as an approval card (`NeoPhoneChangeCard`) counted in "Waiting for you" and the nav's
  badge; the hub reads `GET /changes` again as it refreshes (`refreshWaiting`), posting nothing;
- the chat of the Bot that asked, docked above the composer and stacked over any request of the
  chat's own, never hidden behind one (`LedgerPhoneChangeDock`), and on the step itself (below).
  The chat knows from its own `neo_calendar` or `neo_phone` step, whose result names the change
  (`{change_id, status: "waiting_for_approval"}`, `PhoneChangeMention`). A Bot that calls the tool
  through Hermes's deferred-tool bridge stores the call as `tool_call`; the step reads as the tool
  it runs (`ToolBridge`, [chat.md](chat.md) §2 Tools), so the card stays after the turn settles,
  a reload and a relaunch;
- Bots → Needs You, among the cards of the Bot that asked, which isn't repeated as a row: `GET /changes`
  names it (`profile`, the plugin's `asker_profile`), on the gateway this phone shares with. The card shows only while `NeoPhone` has that change waiting: the words on
  it are the box's change, never the tool's text. A change the chat names that `NeoPhone` hasn't heard
  of (nothing woke the phone for it) makes it read `GET /changes` once (`lookUp`).

**The change stays in the chat with its answer.** The `neo_calendar` / `neo_phone` step that asked
keeps the change's state for good (`NeoPhoneChangeStep`, `PhoneChangeStepState`), as an answered
request leaves its receipt. The step is never folded into a run of like calls, and a folded turn
keeps it in view (`NeoToolSteps`):

| The phone knows | The step shows |
|---|---|
| it waits for the person | the box's summary, Approve (Run) and Decline, "Waiting for you" |
| it was answered here | "Approved", "Applied" (made by itself), "Declined" or "Couldn't make it" (red, with why), with the time, and the summary |
| it was queued to apply by itself, not made yet | "Waiting for this iPhone to make it" |
| nothing (another phone, past its time) | "Sent to your iPhone"; it reads `GET /changes` once (`lookUp`) |

Every answer is kept by the change's id (the last 300) in `neo.phone.outcomes.v1`
(`PhoneChangeOutcomes`, HermesBox), beside `neo.phone.handled.v1`, so the step reads the same after the
chat reloads or Neo relaunches. Only the box's summary and the answer are kept, never the tool's text.
When the person answered (Approve or Decline, wherever), each open chat of the Bot that asked gets one
receipt line ("Approved: Move “Dentist” to Friday 10:00"), as an answered request does. Telling the
Bot itself is the box's (`docs/neo-handoff.md`, decision a): the plugin's note to the Bot is stored in
its chat, and the chat reads it as that receipt line (`PluginNote`, [chat.md](chat.md) §2a), never
as a message from the person or "Automation", and one line, not two, after a reload. The note doesn't
say whether the person approved a change or the phone added it by itself, so its line says "Applied:"
where this device's said "Approved:"; the step still says Approved.

- Calendar and reminders: `NeoPhoneCalendar` (EventKit). An event's id names one occurrence; an update
  or delete of a repeating event changes that one, or it and the ones after (`span: future`). A
  read-only calendar refuses.
- Alarms and timers: `NeoPhoneAlarmSources` (AlarmKit, iOS 26). A timer is an alarm at now plus its
  length. Labels are kept on the phone (`neo.phone.alarms.v1`), as AlarmKit doesn't return them.
- Shortcuts: `NeoShortcutRunner` opens `shortcuts://x-callback-url/run-shortcut` with the input as text;
  the Shortcuts app answers on `hermesneo://shortcut-result/{done,cancelled,failed}?token=…`, and only
  a token Neo made finishes a run. iOS runs another app's shortcut only while Neo is on screen, so Run
  opens Neo.

## 3. The box and the wake

The plugin's routes (`/api/plugins/hermes-bot-phone/`), in `PhoneLink` (HermesBox):

| Call | When |
|---|---|
| `POST /sync {device, sharing, datasets}` → `{ok, changes}` | Settings opens, a choice changes, the app comes to the foreground (once a minute at most), pull to refresh |
| `GET /changes?device=` → `{ok, changes}` | a push woke the app, an answer from a cold start |
| `POST /outcome {device_id, change_id, outcome, note?, result?, item_id?}` | after each change |
| `POST /forget {device_id}` | everything turned off; the box deletes this phone's copies and its change history |
| `GET /info` → `{ok, version, wake}` | the setup row |

Paired with the box on the same host, Neo calls them through the BFF with its device token (the BFF
passes `/api/*` to Bot Mode); otherwise straight to Bot Mode with its sign-in. Both reach the same
`hermes serve`. The client keeps redirects on the same server (`SameOriginRedirects`).

The device id is random (`ph-` and 24 hex characters), made once; never the device's own.

The wake: the plugin posts `phone.changes` to the BFF's push intake (through `hermes-bot-push`); the BFF
sends it to the one Neo registration that shares under the change's device id. An add the box marked `auto`
goes as a background push (`content-available`), anything else as an alert with the approval category.
Either brings `{neoPhone: {changeId, deviceId}}` to `PushAppDelegate`, and Neo fetches `/changes`.

The device token reaches the box while anything is shared, even with Requests off
(`PushRegistrar.setDeviceTokenWanted(_:phoneDevice:phoneKey:)`). Every APNs registration carries `phoneDevice`,
this phone's device id, or `""` once nothing is shared, and with it `phoneKey`, the public half of this phone's
notification key (§4). The box sends a change only to the registration with that id: the person's other phones,
iPad or Mac never show it, and a phone that stopped sharing gets no more changes even with Requests on. The push
expires with the change on the box (an hour for a Shortcut run, at most a day for the rest).

A change past its `expires_at` isn't started (the table in §2). An outcome for a change Neo had already
fetched still counts on the box after the deadline, so a run that started in time is reported as it went.

## 4. Notifications

| Category | From | Actions |
|---|---|---|
| `neo.phone.change` | the box's alert, or Neo for a change a sync found without its push | Approve (needs the phone unlocked), Decline |
| `neo.phone.run` | the same, for `run_shortcut` | Run (opens Neo), Decline |

A tap opens the answer in Neo (an alert over any screen). Changes made without asking, and changes
that failed, post a plain line in the `neo.phone` thread.

### What Apple sees

The box's push never carries a change's words. Its alert reads "A Bot wants to change your phone" (or "A Bot
wants to run a shortcut") · "Open Neo to see it.", with the category and `neoPhone {changeId, deviceId,
sealed}`. `sealed` holds the Bot's line and the summary (`{changeId, kind, title, body}`: an event's title and
time, a list, which occurrences a recurring change covers, a Shortcut and its input), sealed by the BFF
(hermes-bot-app `box/bff/phone-seal.mjs`) to this phone's key the same way upstream's notices are (`PushDeviceKey`:
X25519, HKDF-SHA256, ChaCha20-Poly1305). The silent push for an add without asking carries the ids alone.

- The key: a `PushDeviceKey` made once when sharing starts, kept in the shared Keychain group under
  `PhoneNotice.keySlot` (HermesPush's device-key store, under a name no gateway has, so removing a gateway or
  stopping its notices never deletes it). Its public half goes to the box with `phoneDevice`.
- The notification service's principal class is Neo's `NeoNotificationService` (`Neo/NotificationService-Info.plist`).
  It opens a `neoPhone` push with that key (`PhoneNotice.open`, HermesBox, tested in `PhoneNoticeTests`), shows the
  Bot's line and the summary through `VisibleText`, and sets the category from the sealed kind. Every other notice
  goes to upstream's `NotificationService` unchanged.
- Anything it can't open (no key, another phone's key, a sealed part for another change id, an older box) keeps
  the kind-level text. Approve and Decline still work: they answer `neoPhone.changeId`, and Neo reads the change
  itself from the box before it applies it.

**Phone change alerts** (§1) decide what the notification shows. The choice is kept in the App Group's defaults
(`PhoneNotice.alertDetail`, key `neo.phone.alertDetail`), so the notification service reads it with no network call.
- **Show details** (the default): the service opens the sealed part and fills the alert, as above.
- **Hide details**: the service leaves the push's kind-level text and doesn't open the sealed part. Neo's own phone
  notifications (a change a sync found, "Done for your Bot", a failure) say "Open Neo to see it." instead of the
  summary.
- Either way the notification keeps its category and `neoPhone.changeId`, so Approve and Decline answer the same
  change. iOS's own Show Previews setting (Settings → Notifications) still applies on top: with previews hidden
  when locked, iOS shows only the app's name until Face ID unlocks, whichever option is chosen.
- The push the box sends is the same under both options; Hide details changes only what this phone shows.

Apple still sees that a Bot wants a change on this phone, whether it is a Shortcut run (the category) or an add
made without asking (a silent push), when each push was sent, the device token and app, the change id, the random
sharing id and the sealed part's length.

## 5. Setup

The state shows at the top of the page (`NeoPhone.setup`, a `SetupSection`). It isn't listed in
Settings → Setup, to keep Neo's changes out of upstream's Setup code.

| State | Told by | The page shows |
|---|---|---|
| Not set up | nothing shared | "Nothing on this iPhone is shared with your Bots." |
| Not set up | the plugin's routes answer 404 without the plugin's own refusal | the steps: install and enable `hermes-bot-phone`, restart the gateway |
| Partly set up | a shared area lost its iOS permission | where to allow it, Open Settings |
| Can't check | the sync failed (gateway out of reach, sign-in refused) | the reason, Retry, Copy Details |
| Partly set up | not paired with the box, or `/info` says `wake` isn't `ready` | "changes wait until you open Neo" |
| Ready | shared, paired, `wake: ready` | "Changes reach this phone right away." |

## 6. Local mock

`Tools/mock-hermes/phone.py`, installed by `backend.py`, serves the plugin's routes on the Bot Mode mock,
shaped like the plugin, refusals included (`invalid` 400, `too_many_devices` 409, `not_found` 404, 401
without a sign-in). Mock-only:

- `POST /api/mock/phone/change {kind, fields, target?, summary, reason?, auto?, expires_in?}` queues a
  change as a Bot's tool would, for the device seen last (`expires_in`, seconds, to try a deadline);
- `GET /api/mock/phone/state` lists the devices, what they sent and every change's state;
- `POST /api/mock/phone/plugin {installed?, wake?}` takes the plugin away (Hermes's 404) or changes
  `/info`'s wake state.

The mock has no BFF, so nothing wakes the simulator: a sync on the foreground or pull to refresh brings
the change, and Neo posts its notification. `xcrun simctl push` with
`{"aps": {"content-available": 1}, "neoPhone": {"changeId": "…"}}` plays a wake. The mock doesn't take the
registration's `phoneKey` (a BFF field, tested in hermes-bot-app), so a played alert shows its kind-level text.

Tests: `python3 -I -m unittest discover -s Tools/mock-hermes/tests -p test_phone.py`.

## 7. What needs Goku's iPhone

The real wake (APNs from the box), AlarmKit ringing, Approve from a locked phone, the Shortcuts app's
callback, and EventKit against a real account (iCloud, Exchange, read-only calendars).
