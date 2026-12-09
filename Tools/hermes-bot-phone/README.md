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
| the push | `Box/bff/push-planner.mjs`, event `phone.changes` | the BFF |

### Tools

- `neo_calendar`: `overview`, `events` (from, to, query, calendar), `next`, `reminders` (status, list, query),
  `pending`; writes `add_event`, `update_event`, `delete_event`, `add_reminder`, `update_reminder`,
  `complete_reminder`, `delete_reminder`.
- `neo_phone`: `alarms`, `shortcuts`, `pending`; writes `set_alarm` (at, or time + repeats), `set_timer`
  (seconds), `cancel_alarm`, `run_shortcut` (a listed shortcut, optional input text).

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
| `GET /changes` | `?device=<id>` | `{ok, changes}` |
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
