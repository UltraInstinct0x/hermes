# Push delivery for check-ins (design only, nothing deployed)

Goal: when a check-in lands in the Bot Chat and no app surface is open, tell the owner's phone
"Check-in from <bot>" (title only, no content). Web push to the paired PWA now, a native Swift app later.
Written 2026-10-10 from the box (`hermes-bot-bff`, profile `hermesbot`) and this repo.

## 1. What exists today (measured)

| Piece | Fact |
| --- | --- |
| `Box/bff/push.mjs` | `createPusher({stateDir, hermesHome})`: VAPID keys in `$BFF_STATE_DIR/vapid.json` (0600, generated on first run, never printed), subscriptions in `subscriptions.json`, `subscribe/unsubscribe/list/sendTest`, and `notifyIfAbsent(title, body)`: reads `runtime/presence.json` and sends **only if no surface is fresh (< 90 s)**. Payload is `{title, body, kind:'turn'}`, TTL 60 s. No pruning of dead endpoints (a 404/410 is returned, never acted on). |
| who calls `notifyIfAbsent` | **Nobody.** Only tests call it (`Box/bff/tests/push.test.mjs`, `push-gate.test.mjs`). The only live push route is `POST /bff/push/test` (desktop identity only). Nothing in the box or the app triggers a real push. |
| `Box/bff/presence.mjs` | `POST /bff/presence {surface:"desktop"|"phone", active}` writes `$HERMES_HOME/runtime/presence.json` = `{"surfaces":{"desktop":<epoch s>,"phone":<epoch s>}}`, an inactive surface is removed. Frozen schema; the Telegram bridge and hermes-agent's stream delivery read the same file. On the box it is `~/.hermes/profiles/hermesbot/runtime/presence.json`, currently `{}`. |
| `server.mjs` auth | Every route except health/redeem/status needs `Tailscale-User-Login == BFF_ALLOWED_LOGIN` **and** a loopback peer (`tailscale serve` terminates TLS on the box and forwards from 127.0.0.1, injecting the header), or a paired-device cookie. BFF listens on `127.0.0.1:8791`. A device cookie cannot call `push/test`. `audit.record(...)` writes `runtime/bff/audit.log` (events, no content). |
| device list | `runtime/bff/devices.json` (3 paired device records), `runtime/bff/subscriptions.json` **does not exist**: `/bff/health` says `pushSubscriptions: 0`. So today there is no push recipient at all, even for the test route. |
| PWA | `public-web/sw.js` already handles `push`: title/body/`botId`/`tag` from the JSON payload; an empty body is fine; click focuses the app and opens `#bot=<botId>`. `src/web/push.ts` subscribes (VAPID public key from `/bff/push/vapid`). Nothing to change in the PWA for this feature. |
| `human-input-notify` (box plugin) | Hooks `on_human_input_request` / `on_human_input_resolved` only: approvals, clarify questions, sudo prompts. It sees **no message deliveries**. Its channels are Telegram through `notify-owner` (the hermesbot Telegram bot, now disabled) and a macOS banner on a Mac. So on the box its notices currently go nowhere the owner can see. It is not the hook for check-ins, but it needs the same BFF call (section 6). |
| Hermes hook points | `post_llm_call`, `on_session_end`, `post_gateway_admission`, `on_stream_end`, ... are all per-turn, run in whichever process served the turn (for the CLI lane that is a short-lived `hermes chat` child), know nothing about "this was a check-in", and would fire for every reply. There is no "a message was delivered into the Bot Chat" hook. |

## 2. Decision: the companion plugin triggers it, not a Hermes hook

The companion runtime is the only component that knows that *this* wake was a check-in, which lane
carried it, and whether it ended in `settled` (a real message) or `silent` (`[SILENT]`, nothing to tell
the owner). It already has a single place that sees the outcome of both lanes: `Runtime._apply_result`
(CLI lane synchronously, live-owner lane on a later tick through `_settle`). The push is one more step
there, after the ledger is written:

```
status == "settled"  (not silent, not failed, not uncertain)  ->  push.notify_checkin(...)
```

No new hook, no change to hermes-agent, no second code path that could push twice (the ledger transition
`dispatching/accepted -> settled` happens once per wake id; a repeat raises `ValueError` and is skipped).

## 3. Plugin side (smallest correct)

New `push.py` in the plugin, stdlib `urllib`, about 60 lines:

- `notify_checkin(home, wake_id, now) -> {"sent": n, "attempted": n, "skipped": reason|None}`.
- Cheap pre-check (saves a call, not authoritative): read `home/runtime/presence.json` with the same
  90 s rule; fresh surface -> `skipped: "fresh_surface"`, no HTTP.
- `POST http://127.0.0.1:8791/bff/internal/notify` (URL from `BFF_NOTIFY_URL`, **must** be `127.0.0.1`/`::1`,
  anything else is refused), 3 s timeout, one attempt (a check-in is at-most-once; a retry could double-push).
- Auth: `Authorization: Bearer <token>`; the token is read per call from `home/runtime/bff/notify-token`
  (mode 0600, created once by the operator, shared with the BFF by file, never in env, repo, logs or the
  decisions log; refused if the file is group/world readable).
- Body: `{"kind":"checkin","profile":"hermesbot","wake_id":"<32 hex>"}`. **There is no field for text.**
  The title is built by the BFF.
- Fail open and quiet: any error is a `push` line in `decisions.log` (`status: failed`, `detail`: the
  exception class, never the body), never an exception into the tick.
- `decisions.log` gets one `kind: "push"` line per attempt: `wake_id`, `sent`, `attempted`, `skipped`,
  `status`. (Add `sent`, `attempted`, `skipped` to `decisions.FIELDS`.)
- Operator switch: policy setting `push` (bool, default `false`), enabled only through
  `hermes companion configure --settings '{"push": true}'`. The model tool cannot turn it on (it loosens).

## 4. BFF side: one internal endpoint

`POST /bff/internal/notify`, handled **before** the tailnet identity check in `server.mjs`:

1. `isLoopback(req.socket.remoteAddress)` **and** no `Tailscale-User-Login` header. A request through
   `tailscale serve` is also loopback, but always carries the header; rejecting it keeps a tailnet peer
   from reaching this route. Loopback alone is not authentication.
2. Bearer token compared with `timingSafeEqualStr` (already in `pair.mjs`) against
   `runtime/bff/notify-token`, loaded at start (and re-read on 403, so rotation needs no restart).
3. Body: `kind` must be `checkin`; `wake_id` 32 hex; `profile` must be a known profile; any other key,
   or a body over 1 KiB, is `bad_request`. No content is accepted, so none can be echoed or logged.
4. Dedupe on `wake_id` (in-memory, 1 h); per-profile rate limit (6/hour, check-ins are capped at 3/day).
5. Title is composed here: `Check-in from <display name>` where the name comes from the gateway/profile
   roster the BFF already resolves (`gateways.mjs`); `botId` = the composite key `gatewayId::profileId`
   so a tap opens that Bot Chat. Then `pusher.notifyIfAbsent(title, '', {botId, tag: 'checkin-' + botId,
   kind: 'checkin', ttl: 14400})` (authoritative presence check, 90 s). `notifyIfAbsent` needs the small
   extension to pass `botId/tag/kind/ttl` through to the payload; the default TTL of 60 s is too short
   for a phone that is asleep, a check-in stays useful for hours.
6. Response `{ok, sent, attempted, skipped}`; `audit.record('push.notify', {kind, sent, attempted, skipped})`.
7. Dead subscriptions: on 404/410 from the push service, `pusher.unsubscribe(endpoint)` (today they stay
   forever and every future send wastes a call).

The route is not reachable from the phone or the app, only from a process on the box that can read the
token file. Deploying needs the BFF unit restarted (`hermes-bot-bff`, a separate unit from the gateway) and
`~/hermes-bot/bff/` updated (the box runs a copy, not this checkout). Not done here.

## 5. What the Swift app registers instead

The BFF store becomes transport-aware; the internal route and the plugin do not change.

- `POST /bff/push/apns` (device cookie or owner identity, same as `push/subscribe`) with `{token, bundle_id,
  environment}`; stored in `subscriptions.json` as `{type:"apns", token, ...}`; `unsubscribe` removes it.
- A second sender in `push.mjs`: APNs over HTTP/2 with an ES256 provider token. The `.p8` key file, key id
  and team id are configuration on the box (by name: `APNS_KEY_FILE` 0600, `APNS_KEY_ID`, `APNS_TEAM_ID`,
  `APNS_TOPIC`), never committed. Payload: `aps.alert.title` only, `thread-id` = `botId`,
  `apns-collapse-id` = `checkin-<botId>`, `apns-expiration` = now + 4 h, `apns-priority` 5 (not urgent).
- Presence: the Swift app posts to the **existing** `/bff/presence` with surface `phone` (the schema is
  frozen and shared with the Telegram bridge and hermes-agent) every 30 s while foregrounded and
  `active:false` on background. Nothing else in the plugin or BFF changes; `notifyIfAbsent` fans out to
  every stored transport.
- Until the Swift app exists the PWA path is complete on its own.

## 6. Where `human-input-notify` fits

Not for check-ins (no delivery visibility), but its "Hermes is waiting on you" notices are dead on the box
(Telegram off). Later it can call the same endpoint with a second `kind` (`human_input`, titles
`Hermes is waiting on you (approval)` only, never the prompt text), reusing `push.py` from this plugin as a
copy or a shared helper. One endpoint, two kinds, same token. Out of scope for the check-in feature.

## 7. Failure modes

| Case | Result | Mitigation |
| --- | --- | --- |
| No subscription (today: 0) | `skipped: no-subscriptions`, check-in still in the Bot Chat | owner opens the PWA, allows notifications once (iOS: installed to the home screen); `/bff/health.pushSubscriptions` shows it |
| App closed < 90 s ago (presence still fresh) | no push (by design, a fresh surface counts as "here") | accepted; optional later: one re-check 100 s after delivery if the chat is still unread |
| BFF down or token file missing | push skipped, `decisions.log` shows `push failed`; check-in unaffected | `hermes-bot-bff` is a systemd unit; status line in the doc, no retry storm (one attempt) |
| Push service 404/410 | endpoint pruned | section 4.7 |
| Push service 429/5xx/timeout | counted as not sent, no retry (at-most-once) | one missed notification; the message is in the chat |
| Two processes call (gateway observer and a forced CLI wake) | one push | ledger transition happens once; BFF dedupes on `wake_id` |
| `[SILENT]` outcome | no push | trigger is `settled` only |
| Live-owner lane `accepted` and never settles | no push until it settles; if it never does the ledger marks it `uncertain` | no push for an uncertain wake (no proof it landed) |
| Token leaked | anyone on the box could trigger "Check-in from <bot>" titles, nothing else (no content, rate limited, deduped) | rotate the file; BFF re-reads on 403 |
| Message content privacy | title only; the push service sees a title and a ttl | no content field exists on either side |
| Presence file lies (a crashed PWA left a fresh timestamp) | at most 90 s of suppression | the 90 s rule is the shared contract |

## 8. Test plan

BFF (`Box/bff/tests/internal-notify.test.mjs`, same harness as `push-gate.test.mjs`, injected `sendImpl`):
no token / wrong token -> 403; correct token **with** a `Tailscale-User-Login` header -> 403; non-loopback
peer -> 403; unknown key or body > 1 KiB -> 400; fresh presence -> `skipped: fresh-surface`; stale and empty
presence -> sends, title is exactly `Check-in from <name>` and the payload has no `body` text; no
subscriptions -> `skipped`; duplicate `wake_id` -> one send; rate limit; audit line has counts only; 410
prunes the endpoint; token rotated on disk is accepted after one 403.

Plugin (`tests/test_push.py`, fake local HTTP server): called once for a non-silent `settled`; not called for
`silent`, `failed`, `uncertain`, or when `push` is off; skipped without HTTP when presence is fresh; refused
for a non-loopback URL; refused for a group-readable token file; connection refused / timeout never raises;
the token and the reply text never appear in `decisions.log`; a `push` line is written with counts.

Live (owner present, after deploy, once): pair the PWA and allow notifications; close it and wait 100 s;
`hermes -p hermesbot companion wake`; expect a notification titled `Check-in from <bot>` with no body; tap
opens the Bot Chat; `decisions.log` shows `wake_claimed`, `delivery`, `push` with `sent: 1`; with the app
open, repeat once and expect `push skipped fresh_surface`.
