# Box/bff — phone PWA Backend-For-Frontend

Moved from hermes-bot-app@c2862193 on 2026-12-09.

A tiny, dependency-free Node (`>=22`) HTTP service that sits between the
Tailscale-reachable phone PWA and the local Hermes gateway on the box. It holds
the gateway token, terminates tailnet identity, owns presence, and delivers Web
Push. Nothing here is imported by the Electron app — it is deployed and run
separately on the box.

```
phone PWA ──TLS──> tailscale serve ──loopback──> Box/bff ──> Hermes gateway (127.0.0.1:19119)
                                              └──> $HERMES_HOME/runtime/presence.json
```

## Routes

| Method | Path | Auth | Purpose |
| ------ | ---- | ---- | ------- |
| GET | `/bff/health` | loopback only | liveness + presence snapshot + subscription count + `gatewayToken:"present"\|"missing"` (never the value) + `build:{sha,builtAt}` from the deploy step's build file, `null` without one (see "Deploy truth") |
| POST | `/bff/pair/create` | tailnet identity | mint a one-time 300 s pairing URL (token in the **fragment**) |
| POST | `/bff/pair/redeem` | loopback + token | consume the token, set the `bff_device` cookie. Body `{token, deviceLabel, client?}`; with `client:"ios"` the answer also carries `deviceToken` ONCE (see "Device credentials") |
| POST | `/bff/pair/gateway` | loopback + the caller's GATEWAY login | Hermes Neo: no one-time code. The request's `X-Hermes-Session-Token` and `hermes_session_*` cookies (only those) go to the default gateway's `/api/sessions?limit=1`; 200 mints a native device and answers `{ok, device, deviceToken}` ONCE; 401/403 or no credential is 403 (five in ten minutes: 429); an unreachable gateway is 502. See `gateway-login.mjs` |
| GET | `/bff/pair/status` | loopback; cookie decides | `{ok,paired:true\|false,deviceId}` from the device cookie ALONE (identity does not count); 200 either way; at most 120 per rolling minute, then 429 `rate_limited` |
| POST | `/bff/pair/disconnect` | device cookie | revoke THIS device and clear the cookie |
| GET | `/bff/devices` | identity or device cookie | desktop (identity, no cookie): every device; a paired phone: only its own row |
| DELETE | `/bff/devices/:id` | identity or device cookie | desktop: revoke any id (unknown id is `revoked:0`); a paired phone: only its own id, else 403 `forbidden` |
| POST | `/bff/presence` | identity or device cookie | heartbeat `{surface,active}` → `presence.json` |
| GET | `/bff/push/vapid` | identity or device cookie | VAPID public key for `pushManager.subscribe` |
| POST | `/bff/push/subscribe` \| `/unsubscribe` | identity or device cookie | subscription store |
| POST | `/bff/push/test` | desktop only (identity, no cookie) | fixed `Hermes Bot` / `Test notification` push; caller text is ignored |
| GET | `/bff/push/apns/status` | device credential | S22, 404 unless APNs is configured: this device's registration as booleans (`deviceToken`, `pushToStart`, `base`, `requests`), its preferences, environment, last push (time, kind, HTTP status). Never a token |
| POST \| DELETE | `/bff/push/apns/register` | device credential | S22, 404 unless APNs is configured. POST `{deviceToken?, pushToStartTokens?:{requests?,base?} (a push-to-start token belongs to one activity type) or pushToStartToken? (same token for both), activity?:{id,kind:"base"\|"requests",token,startedAt?}, environment?:"sandbox"\|"production", prefs?:{alwaysOn,approvals,call,notifications}, phoneDevice?, launch?}` (`phoneDevice`: the id Hermes Neo shares its calendar and phone under, hermes-bot-phone's `device.id`; a `phone.changes` push goes only to the registration with that id; `""` clears it and its key. `phoneKey`: that install's X25519 public key, 32 bytes base64; a change's words are sealed to it (`phone-seal.mjs`) and never returned by status); DELETE `{all?, activityId?, byUser?, deviceToken?, pushToStart?}` (`byUser:true` on a base activity means the owner dismissed it: the server will not restart it until the next `launch:true`). Revoking a device deletes its tokens |
| POST | `/bff/push/apns/test` | device credential | S22: a fixed alert plus a base-bubble update (or start) to THIS device only; 6 per minute |
| POST \| DELETE | `/bff/push/voip/register` | device credential | S27, 404 unless APNs is configured AND `BFF_CALL_OWNER` is on. POST `{token, environment?:"sandbox"\|"production"}` stores this device's PushKit VoIP token in `apns.json` (validated like the S22 tokens; 60 per minute); DELETE forgets it. `GET /bff/push/apns/status` then adds `voip: true\|false` (never the token). Revoking a device, `410` and `BadDeviceToken` delete it |
| POST | `/bff/call-owner/test-ring` | device credential | S27 "Test ring", 404 unless APNs, `BFF_CALL_OWNER` AND the call hub route are on: the hub rings the default bot (`BFF_CALL_OWNER_BOT`) with a fixed opener, then ONE VoIP push to THIS device. 400 without a VoIP token (nothing rings), 6 per hour. Answer `{ok, outcome:"ringing"\|"busy"\|"failed", call_id?, expires_at?, sent?}`: `busy` means the owner is already in a call with the bot and `failed` that the hub made no call; in both cases nothing was pushed |
| POST | `/bff/internal/push-event` | loopback + shared secret | S22 intake for the box plugin and the call hub: `request.opened`, `request.resolved`, `call.state`, and `phone.changes` from `hermes-bot-phone` (a silent wake for an add the phone allows without asking, otherwise an approval alert, Neo devices only; APNs gets kind-level text and ids, the change's words only sealed to the phone's `phoneKey`). 404 unless APNs is configured; refused when the request carries tailnet identity headers (it came through `tailscale serve`) |
| GET | `/bff/link-preview?url=` | identity or device cookie | DNS-first SSRF-guarded preview via `safe-fetch.mjs`; any failure is `{kind:"plain",url}` |
| ANY | `/api/*` | identity or device cookie | reverse proxy to the DEFAULT (first) gateway (token injected, never returned) |
| ANY | `/gw/<id>/api/*` | identity or device cookie | the same proxy for gateway `<id>` with that gateway's own token and Host; an unknown id is 404 with no upstream contact |
| GET | `/bff/snapshot` | identity or device credential | the PWA's bootstrap read. Default-gateway fields are unchanged; additive `roster:{gateways,profiles}` lists every gateway of the registry (an `offline` or `error` gateway is listed with its mode and never fails the snapshot) and every Bot row carries its `gatewayId`. A failing DEFAULT gateway is still 502 `snapshot_unavailable` |
| GET | `/bff/ledger` | identity or device credential | read-only federated pending and recent observations: `{open,recent,open_count,sources}` |
| GET | `/bff/ledger/history?limit=50&before=…` | identity or device credential | read-only federated history: `{requests,next_before,sources}`; pass the opaque `next_before` as `before`. Start a new history read when an unavailable source reconnects to see its newer rows |
| GET | `/bff/gateways` | identity or device cookie | per-gateway health `{id,label,mode,reason,botCount}`; `mode` is `live`, `offline` or `error`; each probe has a 3 s budget and they run concurrently |
| GET/UPGRADE | `/api/display/ws`, `/gw/<id>/api/display/ws` | identity or device token | the Bot Screen socket (RFB), through the SAME verbatim bridge: token injected, binary frames and close codes (4000 `control-taken`) unchanged. The gateway keeps the display lease and the input gating; the BFF holds and filters nothing |
| GET/UPGRADE | `/api/plugins/hermes-bot-grok-live/socket`, `/gw/<default id>/api/plugins/hermes-bot-grok-live/socket` | identity or device token, and the app's own Origin when one is sent (the call socket's rule: it spends the box's xAI account) | Grok Live's relay (`Tools/hermes-bot-grok-live`), through the SAME verbatim bridge with low-latency sockets: token injected, xAI's frames and the plugin's close codes (4401, 4503, 4400, 4429, 4502, 4500, 1009) unchanged. The default (box) gateway only: another gateway id is 404 with no upstream contact |
| GET/UPGRADE | `/api/ws` | identity or device token | JSON-RPC WebSocket bridge to the default gateway (pipes frames verbatim) |
| GET/UPGRADE | `/gw/<id>/api/ws` | identity | the same bridge for gateway `<id>` (TLS when its URL is `https`); an unknown id is refused 404 |
| GET/HEAD | everything else | identity or device cookie | static PWA (SPA fallback) |

The ledger enumerates profiles with the gateway's existing `/api/profiles` and reads
`plugin.hermes-bot-ledger.list` or `plugin.hermes-bot-ledger.history` over the gateway's authenticated
WebSocket. Install the [observer plugin](../hermes-bot-ledger/) in each participating profile.
An absent RPC is reported as `unsupported`, separately from `not_authorized`, `offline`, and
`error`. An `unverified` history row is not pending. Ledger IDs are not accepted by
`request.answer`; the BFF only reads and never settles a prompt.

## Error envelope

Every non-success JSON body is exactly `{"ok":false,"error":{"code":"<code>","message":"<generic sentence>"}}`
(this replaces the old `{ok:false,error:"<string>"}`; clients read
`typeof body.error === 'object' ? body.error.message : body.error`). The cause only
goes to the server log, on one line prefixed `error <code>:`.

| code | HTTP | message |
| ---- | ---- | ------- |
| `bad_request` | 400 | The request could not be understood. |
| `unauthorized` | 403 | You are not allowed to do that. |
| `forbidden` | 403 | route specific: `A device may only revoke itself.`, `This action needs the desktop.`, `This request did not come from the app.` |
| `invalid_pairing_token` | 403 | invalid or expired pairing token |
| `not_found` | 404 | That was not found. |
| `method_not_allowed` | 405 | That method is not allowed. |
| `too_large` | 413 | That is too large. |
| `rate_limited` | 429 | Too many attempts. Try again in a minute. |
| `internal` | 500 | Something went wrong on the server. |
| `gateway_unavailable` | 502 | The server could not reach the gateway. |
| `snapshot_unavailable` | 502 | The snapshot is not available right now. |
| `gateway_token_missing` | 503 | The server is not configured to reach the gateway. |

## Environment

| Var | Default | Meaning |
| --- | ------- | ------- |
| `BFF_PORT` | `8790` | listen port (loopback) |
| `BFF_HOST` | `127.0.0.1` | bind address — keep loopback; `tailscale serve` fronts it |
| `HERMES_GATEWAY_URL` | `http://127.0.0.1:19119` | upstream gateway (REST + WS) |
| `HERMES_GATEWAY_TOKEN` | *(empty)* | token attached as `X-Hermes-Session-Token`; **required in prod** |
| `BFF_GATEWAYS` | *(unset)* | JSON array of gateways (see "Mac gateway"). Unset means one gateway built from `HERMES_GATEWAY_URL`. A malformed value logs one error line and falls back to that single gateway. The FIRST entry is the default for bare `/api/*` |
| `BFF_ALLOWED_LOGIN` | *(empty)* | the single allowed `Tailscale-User-Login`; **fail-closed when unset** |
| `BFF_STATIC_DIR` | *(empty)* | built PWA directory (`dist-web/`) |
| `BFF_BUILD_FILE` | `Box/bff/build.json` | the file the deploy step writes (`{sha, builtAt}`); `/bff/health` publishes it |
| `BFF_STATE_DIR` | `$HERMES_HOME/runtime/bff` | VAPID keys + device + subscription stores (0600) |
| `BFF_CALL_HUB_URL` | *(unset = route disabled)* | S19 call hub: `http://127.0.0.1:<port>`. Enables the WebSocket route `/api/call/ws` (and `/gw/<id>/api/call/ws`), gateway-upgrade auth, loopback hub only. `/bff/health` shows `callHub: enabled\|disabled`. See `Box/call/box/call-hub/README.md` |
| `BFF_CALL_HUB_GATEWAY_ID` | default gateway id | the one gateway the hub fronts |
| `BFF_CALL_HUB_SECRET_FILE` / `BFF_CALL_HUB_SECRET` | `$HERMES_HOME/runtime/bot-hub/hub-secret` | the hub's shared secret (file, or the value); never logged or audited |
| `BFF_APNS_KEY_FILE`, `BFF_APNS_KEY_ID`, `BFF_APNS_TEAM_ID`, `BFF_APNS_TOPIC` | *(unset = APNs disabled)* | S22. All four enable it: the `.p8` path (0600, never in the repo), its Key ID, the Team ID, the app's bundle id. Anything else leaves the routes and the intake at 404 and writes nothing. See "APNs push" |
| `BFF_APNS_TOPICS` | *(unset = only `BFF_APNS_TOPIC`)* | Comma separated bundle ids of OTHER apps of the same team that may register a VoIP token with `topic` (`POST /bff/push/voip/register {token, environment, topic}`); their rings go to `<topic>.voip`. The box sets `dev.supersaiyan.hermesneo` (Hermes Neo). An unlisted topic is 400 and stores nothing. |
| `BFF_APNS_ENV` | `production` | the environment a registration gets when the app names none. The app names its own (`sandbox` for Xcode builds, `production` for TestFlight and App Store), so this is only a fallback, never a global switch |
| `BFF_APNS_INTAKE_SECRET_FILE` | `$BFF_STATE_DIR/push-intake-secret` | the loopback intake secret; created 0600 on first start with APNs on |
| `BFF_SEALED_PUSH_PORT` | *(unset)* | S33. Dedicated loopback port. Requires APNs provider configuration and uses the existing `BFF_APNS_TOPIC` / `BFF_APNS_TOPICS` allowlist. |
| `BFF_CALL_OWNER` | *(unset = off)* | S27, the bot calls the owner. `on` (or `1`, `true`, `yes`) together with the APNs settings enables the VoIP token routes; the test ring also needs `BFF_CALL_HUB_URL`. Anything else leaves them at 404. See "The ring path (S27)" |
| `BFF_CALL_OWNER_BOT` | `<hub gateway id>::hermesbot` | the bot the test ring rings (`gatewayId::profileId`; it needs a voice agent in the hub's `HERMES_BOT_VOICE_AGENTS`) |
| `HERMES_HOME` | `~/.hermes` | presence file lives at `$HERMES_HOME/runtime/presence.json` |
| `BFF_VAPID_SUBJECT` | `mailto:admin@localhost` | VAPID `sub` claim |

## Device credentials

`devices.json` never holds a credential in plaintext. A record is `{handle, secretHash, tokenHash?, label,
createdAt, lastSeenAt}`: `handle` is the public name (listed, used in `DELETE /bff/devices/<handle>`,
audit), `secretHash` is the sha256 of the `bff_device` cookie value, `tokenHash` the sha256 of the device
token. At every start, a record that still has a plaintext `id` (written before hashing) is rewritten once:
`secretHash = sha256(old id)`, a new random `handle`, the plaintext dropped. The paired cookie keeps
working, no re-pairing. A failed rewrite (read-only state dir) fails closed: those devices must pair again.

`client:"ios"` on redeem additionally returns `deviceToken` (32 random bytes, base64url) once. Send it as
`Authorization: Bearer <deviceToken>`: it is accepted wherever the cookie is, and on the `/api/ws`,
`/api/display/ws` and Grok Live socket upgrades (the cookie is deliberately not accepted on upgrades). It is constant-time
compared and never forwarded upstream. A wrong or revoked token counts as no device, so the request then
needs tailnet identity. Revoking a device (`DELETE /bff/devices/<handle>` or `/bff/pair/disconnect`) closes
its open Bearer sockets. The tailnet remains the gate (S18 section 5.2).

**Client identity on the gateway socket.** The hermes fork reads a `device` query parameter on the `/api/ws`
upgrade and trusts it as the client identity `device:<handle>`. The BFF therefore (1) always deletes any
`device` the client sent, on both sockets, and (2) on `/api/ws` and `/gw/<id>/api/ws` appends
`device=<handle>` of the authenticated device: the Bearer device, else the paired cookie device (the cookie
only NAMES an upgrade that identity or Bearer already authorized; it never authorizes one). The handle is the
public name from `devices.json`, never a secret, token or hash. An identity-only desktop, or a revoked or
absent device, gets no `device` parameter. The display socket never gets one (the fork does not read it
there). Logs and audit carry at most the 6-character `deviceId6` prefix, never beside a token.

## Deploy truth

`/bff/health` reports which commit runs. The deploy step writes `Box/bff/build.json` (or `$BFF_BUILD_FILE`)
next to the code it copied, before the restart (run in the checkout that was copied):

```sh
printf '{"sha":"%s","builtAt":"%s"}\n' "<the commit sha>" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > Box/bff/build.json
```

Check it with `curl -s http://127.0.0.1:8790/bff/health` (field `build`), or from the Mac with
`Box/bff/probes/probe-live-bff-current.mjs`. `build:null` means the file is missing or not a commit sha.

### Oracle full BFF deploy

On `oracle`, refresh `origin/neo` in a checkout of `UltraInstinct0x/hermes` and use a clean
checkout of that reviewed commit. Run as the owner of `hermes-bot-bff.service`:

```sh
bash Box/scripts/deploy-bff.sh --plan
# Confirm no live calls, approval delivery in flight, or delegations before continuing.
bash Box/scripts/deploy-bff.sh --deploy-idle
```

`--plan` lists new, changed, and removed BFF modules compared with
`~/hermes-bot/bff/`, without printing contents or touching the service.
`--deploy-idle` stages all tracked top-level BFF modules, checks each with
`node --check` using the running service's Node, and adds `build.json`.
It moves the old code to `~/hermes-bot/bff.bak-<timestamp>`, restarts **only**
`hermes-bot-bff.service`, and checks the new start time, deployed hashes, and
the build SHA served by `/bff/health`.

The code directory must be separate from persistent state, secrets, and built
PWA assets. Leave the BFF environment file, gateway, call hub, reverse proxy,
and PWA build in place. The optional link-preview helper is outside this code
directory; this deploy does not change that dependency or its relative path.

If activation fails, the script attempts to restore the old directory and
restart the BFF. For manual rollback after a successful deploy, wait for idle
again, move `~/hermes-bot/bff` aside, move the printed backup directory back to
`~/hermes-bot/bff`, and restart only `hermes-bot-bff.service`. Verify changed
start time, compare restored code hashes to the backup, and check the previous
build SHA on `/bff/health` (an older install may return `build:null`).

This deploy ships the PR #165 implementation but leaves it off. Use
`systemctl --user show hermes-bot-bff.service -p EnvironmentFiles` to find the
unit's existing protected BFF environment file (the call-hub runbook uses
`~/hermes-bot/bff.env`). Do not print that file. Only after the signed device
check below, if explicitly opting in, set
`BFF_APNS_EXACT_ID_LOCK_SCREEN_ANSWERS=1` there and restart just the BFF when idle.
Unset it to turn the feature off; the separate Neo build flag is unchanged.

## APNs push (S22)

Off until configured: with the four `BFF_APNS_*` variables unset, nothing in this section exists (404, no files).
The design, limits and payloads are in `specs/S22-push-and-always-on.md`. Moving parts, all dependency-free:

- `apns-client.mjs`: HTTP/2 to `api.push.apple.com` or `api.sandbox.push.apple.com` (per registration), ES256 provider
  token cached 50 minutes, `apns-push-type` `liveactivity`, `alert`, `background` or (S27) `voip`, topic `<bundle id>`,
  `<bundle id>.push-type.liveactivity` or `<bundle id>.voip`, collapse ids, priorities, expiration; `410` and `BadDeviceToken` delete the token.
- `apns-registry.mjs`: `$BFF_STATE_DIR/apns.json` (0600), one record per device handle. Tokens are never logged,
  never returned by a route, and audit lines carry only counts and kinds.
- `push-planner.mjs`: the approvals bubble, the always-on base bubble (one update per 30 s per device, coalesced; a 10
  minute heartbeat so `stale-date` stays honest; push-to-start renewal at 7.5 h; restart after a loss but never after
  the owner dismissed it) and the call morph.
- Inputs: `Tools/hermes-bot-push` (request events) and the call hub (`BFF_EVENT_URL`, call events), both to
  `POST /bff/internal/push-event` with the intake secret.
- `widget-requests.mjs`: widget questions (an approval, a `choice` question or a form a Bot asked with a widget) never
  reach the ledger, so every 10 s the BFF reads `$HERMES_HOME/widgets/w_*.json` as `/app-widgets open` decides what
  waits and hands the planner `request.opened` (`widget-<id>-<rev>`, `clarify`, `needsApp`, no choices: they open the
  chat) and `request.resolved`. A private widget's words are "Private request". Nothing is logged but counts and codes.
- S25 (`specs/S25-live-activity-session-summary.md`): `running-summary.mjs` words the base bubble's running rows
  (at most 2 plus `+N more`) from the plugin's `running.state` snapshots (one per Hermes process, dropped after 3
  silent minutes). A paired phone's `POST /bff/presence` beat marks its app in front for 90 s: no base update goes to
  it then (the app drives its own bubble), and the box sends its state at once when the app leaves.

### Neo exact-ID Lock Screen answers (S34)

Leave `BFF_APNS_EXACT_ID_LOCK_SCREEN_ANSWERS` unset. Only `1` in the BFF service environment enables experimental Neo answer payloads. It does not enable the separate Neo build flag `HERMES_EXPERIMENTAL_LOCK_SCREEN_ANSWERS`. Keep both off until a signed physical-device test passes. Legacy alerts are unchanged.

Native `request.opened` events carry `sessionId`, `executionGeneration` when present, and the unchanged `requestId` (the gateway's `prompt_id`). Approval opens also carry `approvalKind` (`command` or `restricted`) and optional `command` (the whole gateway display string, after upstream redaction). Current official main does not certify a plain command or its completeness, so the plugin emits `restricted` for all approvals. The box does not infer approval kind from text or choices.

With the flag on, eligible Neo alert payloads carry these fields at top level, and Live Activities carry them in `aps.content-state`. Restricted, missing, or oversized approval data stays in-app only (`needsApp: true`, no action category, command or answer identity). The box never truncates a command used to approve. Frame clarifications have no native execution generation; typed or unsupported questions stay in the chat. Neo must honor the in-app fallback for both alerts and activities.

There is no BFF answer endpoint. Neo attaches to the owning session with its own signed-in gateway socket using `session.resume` and rechecks the currently pending exact prompt before sending `approval.respond {session_id, execution_generation, prompt_id, choice}` or `clarify.respond {session_id, execution_generation, prompt_id, answer}`. Full command display and eligibility are required before offering an approval action, and must be rechecked against the live prompt before sending it.

### Owner steps, in order

1. developer.apple.com, Certificates, Identifiers and Profiles, Keys: create a key with **Apple Push Notifications
   service (APNs)** enabled. Download the `.p8` ONCE. Note the **Key ID**.
2. Copy the `.p8` to the box into a 0700 directory with mode 600 (never into the repo or a chat; only the Key ID
   is ever shared): `install -d -m 700 ~/.secrets/apns`, `scp AuthKey_<KeyID>.p8 box:~/.secrets/apns/`,
   `chmod 600 ~/.secrets/apns/AuthKey_<KeyID>.p8`.
3. The env lines, in `/etc/hermes/bff.env`:

   ```sh
   BFF_APNS_KEY_FILE=/home/ubuntu/.secrets/apns/AuthKey_<KEY_ID>.p8
   BFF_APNS_KEY_ID=<KEY_ID>
   BFF_APNS_TEAM_ID=<TEAM_ID>
   BFF_APNS_TOPIC=dev.supersaiyan.hermesbot
   ```

   Restart the BFF. `/bff/health` then shows `apns: "enabled"` and the journal says `apns key loaded`. A key that
   cannot be read or is not an EC key logs `apns key not loaded` and every send reports `NoProviderKey`.
   Reload the key without a restart with `SIGHUP`.
4. Call hub: add `BFF_EVENT_URL=http://127.0.0.1:8790/bff/internal/push-event` to the hub's environment and restart
   it (the hub reads the intake secret from `$HERMES_HOME/runtime/bff/push-intake-secret`, override with
   `BFF_EVENT_SECRET_FILE`). Install `Tools/hermes-bot-push` (its README).
5. Build the iOS app from Xcode (automatic signing registers the Push Notifications capability), open it, answer the
   first launch sheet, then Settings, **Test push**.

Debug builds from Xcode register with the sandbox APNs host, TestFlight and App Store builds with production: the app
sends its own `aps-environment` with every registration. A sandbox token sent to production (or the reverse) answers
`400 BadDeviceToken` and is dropped.

## Neo sealed push relay (S33)

This is off by default. For an approved deployment, check that the candidate relay port is free on the box (`ss -H -ltn 'sport = :8793'` should return no rows) and set `BFF_SEALED_PUSH_PORT=8793`. Do not reuse the existing BFF or call hub port, and do not add this listener to Tailscale Serve or any reverse proxy.

Keep `BFF_APNS_TOPIC` set to the legacy app's bundle ID and include `dev.supersaiyan.hermesneo` in the existing `BFF_APNS_TOPICS` list. Confirm the APNs provider key can send to the Neo topic in the build's APNs environment.

For each participating Agent profile on the same host, set `plugins.entries.hermes-app-push.settings.relay_url` to `http://127.0.0.1:8793`, using the configured port. Only the plugin calls the relay; the device uses its existing gateway route. The listener provides `GET /health`, `POST /v1/installations`, and `POST /v1/push` with the [fork's relay API](https://github.com/UltraInstinct0x/hermes/tree/762c6e29781c6557860aaa0de1ac656a1bfed0b1/Relay). It requires the literal loopback Host and rejects browser and forwarded requests. Only enable on a host whose local processes are trusted to enroll.

Installation credential hashes are stored in `sealed-push-installations.json` (mode 0600). Quotas reset when the process restarts. Remove a compromised installation ID from that state file while the service is stopped to revoke its bearer; a trusted local plugin can re-enroll. Neither tokens nor payloads are stored by the relay. The adapter accepts sealed alerts, background pushes, and badge-only alerts. It does not support Live Activity or VoIP pushes; their legacy paths are unchanged.

Keep legacy alerts on through the two checks on Goku's signed phone: receive the expected test alert, then allow an unambiguous approval from the lock screen and verify the owning gateway settles that exact request once. Removing `BFF_SEALED_PUSH_PORT` disables only this adapter.

## The ring path (S27)

Slice 1 of `specs/S27-bot-calls-owner.md`: the box can ring the owner's iPhone through CallKit. `call-owner.mjs`.

1. The app registers its PushKit VoIP token (`POST /bff/push/voip/register`). It lives in the device's `apns.json`
   record as `voip {token, environment, updatedAt}`, separate from the S22 tokens.
2. A ring is ALWAYS two steps in this order: the BFF asks the hub `POST /call/internal/ring` (loopback, the hub
   secret, `{bot_key, opener, reason_context?}`); only when the hub answers `{call_id, expires_at}` does the BFF send
   the VoIP push. `call_exists` (the owner is already in a call with that bot) or any hub failure means no push
   at all, because iOS requires every VoIP push to become a reported call.
3. The push: `apns-push-type: voip`, topic `<BFF_APNS_TOPIC>.voip` (`dev.supersaiyan.hermesbot.voip`), priority 10,
   `apns-expiration` = the ring's end in seconds, `apns-collapse-id` = the call id, same provider token and key as
   S22. Body `{"hermes":{"v":1,"kind":"ring","call_id","bot_key","bot_name","urgency","expires_at"}}`, where
   `expires_at` is in seconds; no opener and no reason. A ring that is gone when the app answers is reported by the
   hub (`call.join` answers `not_found`; `hello.ok.calls` no longer lists it).
4. Journal: `ring started call=<6> bot=<key> voip sent=n/m` or `ring not started ... outcome=busy|failed`; audit
   `voip.register`, `voip.unregister` and `call_owner.test_ring {call6, outcome, sent}`. Never a token, the hub
   secret, the opener or the reason.

Not in this slice: the policy (channels, quiet hours, limits, retry and series), the `call_owner` and `set_alarm`
plugin tools and the alarm list. Until the policy exists nothing but the owner's own Test ring can ring.

Enable on the box (after the call hub is deployed with the ring route): add to `/etc/hermes/bff.env`

```sh
BFF_CALL_OWNER=on
# optional, the default is <hub gateway id>::hermesbot
# BFF_CALL_OWNER_BOT=oracle::hermesbot
```

and restart the BFF. Rollback: remove `BFF_CALL_OWNER` and restart; the stored VoIP tokens stay in `apns.json`
unused (or delete them with `DELETE /bff/push/voip/register` from the app).

## Presence file (frozen schema)

`$HERMES_HOME/runtime/presence.json`, written atomically (temp + `rename`):

```json
{"surfaces": {"desktop": 1728224400, "phone": 1728224391}}
```

Values are epoch **seconds**. An inactive surface is deleted, not zeroed.
A surface counts as "here" only while its heartbeat is younger than **90 s**;
`notifyIfAbsent()` sends a push only when *no* surface is fresh.

## Deploy (systemd)

```ini
# /etc/systemd/system/hermes-bff.service
[Unit]
Description=Hermes Box BFF (phone PWA backend)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/hermes-bot-web-spike/app
ExecStart=/usr/bin/node Box/bff/server.mjs
Environment=HERMES_HOME=/home/hermes/.hermes
Environment=BFF_ALLOWED_LOGIN=owner@example.com
Environment=BFF_STATIC_DIR=/opt/hermes-bot-web-spike/app/dist-web
Environment=HERMES_GATEWAY_URL=http://127.0.0.1:19119
# Keep the token out of the unit file — use an EnvironmentFile with 0600:
EnvironmentFile=/etc/hermes/bff.env
Restart=on-failure
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/home/hermes/.hermes/runtime

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now hermes-bff
curl -s http://127.0.0.1:8790/bff/health
```

## Expose over the tailnet (exact command)

`tailscale serve` terminates TLS on the box's `*.ts.net` name and injects the
`Tailscale-User-Login` header on the loopback forward. Run:

```sh
sudo tailscale serve --bg --https=443 http://127.0.0.1:8790
```

Then the PWA is at `https://<box>.<tailnet>.ts.net/`. Verify the header
round-trip from a tailnet device:

```sh
tailscale serve status
```

## Mac gateway (a second gateway behind the same BFF)

The phone shows the Mac bots next to the Oracle bots. Everything goes through this BFF over the
tailnet: no `tailscale funnel`, no new public listener, the Mac gateway never leaves loopback and
its token never reaches the phone.

**Hard rule: the Mac gateway stays loopback-bound (`--host 127.0.0.1`) and you set no `dashboard.public_url`
on it.** Setting a public URL turns the gateway's auth gate on and breaks the loopback token path
this BFF uses. The BFF instead sends the loopback `Host: 127.0.0.1:9120` (and `Origin:
http://127.0.0.1:9120` on the WebSocket) while it dials the Mac's MagicDNS name.

### 1. On the Mac: add the serve mapping (a dedicated HTTPS port)

```sh
/Applications/Tailscale.app/Contents/MacOS/Tailscale serve --bg --https=8443 http://127.0.0.1:9120
/Applications/Tailscale.app/Contents/MacOS/Tailscale serve status   # same as `tailscale serve status`; expect :8443 -> http://127.0.0.1:9120
```

The existing `:443 -> http://127.0.0.1:8765` mapping is untouched. UNVERIFIED until run on the real
Mac: that port 8443 is still free and that the `*.ts.net` certificate is trusted by the box (the BFF
never disables TLS verification; a certificate failure shows the Mac as `error`).

### 2. Copy the token to the box (one time, mode 600)

On the Mac, put the gateway token in a file in your own terminal (never in chat, never as a command
argument with the value in it). Only the file path appears on the command line:

```sh
# Mac: redirect the Keychain item (service dev.supersaiyan.hermesmac, account serve.mac) straight into a
# file; the value is never printed. The service/account pair is UNVERIFIED on this machine.
umask 077
security find-generic-password -s dev.supersaiyan.hermesmac -a serve.mac -w > ~/gateway-mac.token
scp ~/gateway-mac.token ubuntu@<box>:/home/ubuntu/.hermes/runtime/bff/gateway-mac.token
rm ~/gateway-mac.token
# box
chmod 600 /home/ubuntu/.hermes/runtime/bff/gateway-mac.token
ls -l /home/ubuntu/.hermes/runtime/bff/gateway-mac.token   # expect -rw------- ubuntu
```

The token file path on the box is `/home/ubuntu/.hermes/runtime/bff/gateway-mac.token`.

### 3. Tell the BFF about both gateways

Add to `/etc/hermes/bff.env` (or the unit's `Environment=`; the JSON holds paths only, no secret):

```sh
BFF_GATEWAYS=[{"id":"oracle","label":"Oracle","url":"http://127.0.0.1:19119"},{"id":"mac","label":"Mac","url":"https://mac.tail0000.ts.net:8443","hostHeader":"127.0.0.1:9120","tokenFile":"/home/ubuntu/.hermes/runtime/bff/gateway-mac.token"}]
```

Fields: `id` (`[a-z0-9][a-z0-9_-]*`, the `/gw/<id>` key), `label` (the phone's group heading), `url`
(`https` selects a verified TLS upstream), `hostHeader` (optional, the Host we send; defaults to the
URL's own host), `tokenFile` (optional absolute path, read at start and on `SIGHUP`; a gateway with
a `tokenFile` never falls back to `HERMES_GATEWAY_TOKEN`). Restart once: `sudo systemctl restart hermes-bff`.
Check: `curl -s http://127.0.0.1:8790/bff/health` shows the default gateway token as `present`; the
log shows `gateway token loaded (mac)` and never a value.

### 4. Rotation runbook (and the suspected-compromise path)

1. On the Mac, update the Keychain item with the new token and restart the Mac gateway so
   `HERMES_DASHBOARD_SESSION_TOKEN` is re-read.
2. Re-copy the token file to the box (step 2, including `chmod 600`).
3. Reload the BFF without a restart: `sudo systemctl kill -s HUP hermes-bff` (that is `SIGHUP`).

Until step 3 the Mac gateway answers 401 and `/bff/gateways` reports it as `error` ("This gateway
rejected the connection."); afterwards it returns to `live`. No token text appears in
`journalctl -u hermes-bff`.

### 5. Kill switch

Taking the Mac off the tailnet makes its bots go offline on the phone within about ten seconds and
leaves the Oracle bots live; bringing it back restores them.

- At the Mac: `/Applications/Tailscale.app/Contents/MacOS/Tailscale down` (and `... up` to restore).
- From any browser: disable the Mac node in the Tailscale admin console. The Tailscale phone app
  cannot disable the Mac node.

### 6. What this grants (read before enabling)

The Mac bots are as privileged as the Mac user: the gateway token is shell and terminal control of
the Mac. The token must never be logged or passed on a command line, and the BFF is the only holder
of it. If you suspect it leaked, run the rotation runbook above.

### Owner note: keeping the Mac reachable with the lid closed

On AC power only: `caffeinate -s` (or `-i`) in a terminal, or `sudo pmset -c disablesleep 1` (the
`-c` scopes it to AC; never set it for the battery). On Apple Silicon no dongle or display is
needed for the AC case. Limits: on battery macOS sleeps a closed lid regardless of `caffeinate`, a
closed Mac in a bag runs hot, and `disablesleep` on battery is unsafe. To keep the bots reachable
with the lid shut, plug in AC.

## Threat model

- **Non-loopback peer -> 403.** The identity header is trusted *only* because
  `tailscale serve` is the sole writer, forwarding from loopback. A forged
  `Tailscale-User-Login` sent straight to the port from off-box is rejected by
  the loopback check (`isLoopback`). This is why the service must never bind a
  non-loopback address.
- **Single-owner allowlist.** `BFF_ALLOWED_LOGIN` must be set; empty means fail
  closed (every authed route 403).
- **"The desktop" is identity without a device cookie.** A paired phone on the
  same tailnet login also sends the identity header, but its cookie marks it as
  a device, so it keeps device rights only (self revoke, own row, no push test).
- **The gateway token never leaves the box.** Client `Authorization`,
  `Cookie`, and `X-Hermes-Session-Token` headers are stripped before forwarding;
  the BFF injects its own token. Response `Set-Cookie` and token headers are
  stripped on the way back, and `token=...` is redacted from logs. With no usable
  token the BFF logs a named error line (never the value), `/api/*` answers 503
  `gateway_token_missing` and the `/api/ws` upgrade answers 503.
- **Pairing token is one-time, 300 s, in the URL fragment** (never sent in HTTP
  requests, so it cannot land in an access log or `Referer`). Stored hashed,
  compared in constant time, consumed on use. Max 5 failed redeems per rolling
  minute (global guard) -> 429.
- **Device cookie** is `HttpOnly; Secure; SameSite=Strict`, 180 day Max-Age.
  Revocation is a server-side delete; a revoked cookie is simply unknown.
- **CSRF.** Every POST/DELETE that passes the gate must either carry no `Origin`
  header or one that matches `https://<BFF_PUBLIC_HOST>` or `https://<Host>`.
- **Link preview** goes through `Box/bff/safe-fetch.mjs`, the single fetch guard
  (https only, no userinfo, DNS resolved first, loopback/private/link-local/
  CGNAT/ULA/`.local`/metadata refused at every redirect hop, 3 redirects, 6 s,
  1 MB). Residual risk: the guard resolves the name itself, then `fetch` resolves
  it again, so a rebinder that flips answers between the two lookups is not
  pinned; every hop is still re-checked.
- **Audit log** `audit.log` (+ one `audit.log.1`) in the state dir: NDJSON, 0600,
  1 MB each, no tokens, cookies or full device ids. Events: `pair.create`,
  `pair.redeem.ok`, `pair.redeem.fail`, `device.revoke`, `push.test`.
- **WS** upgrades require identity before any TCP touch of the gateway; frames
  are piped verbatim (no client-supplied `token` is forwarded).

| asset | actor | abuse | current control | gap | requirement id |
| ----- | ----- | ----- | --------------- | --- | -------------- |
| other paired devices | paired phone (cookie) | revoke a sibling / enumerate its id | self-only revoke, own-row listing | was: no ownership check (G016) | R1, R2, R3 |
| box local network + metadata | any authenticated caller | SSRF via `/bff/link-preview` (DNS rebind, `.local`, CGNAT) | `safe-fetch.mjs` DNS-first guard on every hop | was: literal-IP list only (G017); DNS pinning not done | R4, R5, R6, R7 |
| internal error detail | any caller | read paths/hostnames from error bodies | one generic envelope, cause in the log | was: raw `err.message` returned (G019) | R8 |
| push subscribers | paired phone (cookie) | phishing push with arbitrary text | desktop-only, fixed text | was: arbitrary title/body (G018) | R9 |
| pairing endpoint | unauthenticated (loopback) | token brute force | `REDEEM_FAIL_MAX=5`/min, status capped at 120/min | was: status endpoint unthrottled | R10 |
| cookie-authenticated mutations | cross-site page on a tailnet device | forged mutation via ambient identity | `SameSite=Strict` plus `Origin` check | was: no `Origin` check | R10 |
| gateway token | operator | silent misconfiguration | named startup error, fail-closed proxy | was: fallback warning only, empty token forwarded (G021) | R11 |
| forensics | operator | none (defensive) | bounded audit log | was: no audit trail | R12 |
| the service itself | owner | leave it reachable during incident | kill-switch runbook below | was: rollback only | R13, R14 |

## Kill switch

Follow these in order. Documentation only: no code runs them.

```
# 1. Remove the tailnet front (the service becomes unreachable off-box)
sudo tailscale serve --https=9443 off
sudo tailscale serve status        # expect: no 9443 mapping

# 2. Stop the service
sudo systemctl disable --now hermes-bff

# 3. Device-level kill switch (the whole tailnet off, for one device)
sudo tailscale down

# 4. Rotate the gateway token (invalidates the token the BFF holds)
#    Edit HERMES_DASHBOARD_SESSION_TOKEN in the hermes-serve unit AND in /etc/hermes/bff.env, then:
sudo systemctl restart hermes-serve
sudo systemctl restart hermes-bff

# 5. Wipe every paired device and push subscription
sudo rm -f /home/hermes/.hermes/runtime/bff/devices.json
sudo rm -f /home/hermes/.hermes/runtime/bff/subscriptions.json
```

Recovery:

```
sudo tailscale serve --bg --https=9443 http://127.0.0.1:8790
sudo systemctl enable --now hermes-bff
```

Step 5 only removes access, not data: chats, bots and the gateway are untouched,
and phones simply have to pair again. Never paste a token into a ticket or chat.

## Rollback

```sh
sudo systemctl disable --now hermes-bff     # stop the service
sudo tailscale serve --https=443 off        # remove the tailnet front
```

Nothing else on the box is modified: the BFF owns only `Box/bff/**` and, at
runtime, `$HERMES_HOME/runtime/bff/` plus the shared `presence.json`. Deleting
`$BFF_STATE_DIR` clears all devices and subscriptions; deleting the presence
file just means "nobody is here".

## Tests

The test files import each other and the runner must be given the **glob**, not
a bare directory (a directory is treated as one module and fails with
`Cannot find module .../tests`). Run:

```sh
# from the repo root
node --test 'Box/bff/tests/*.test.mjs'
```

All tests must pass; `node --check Box/bff/*.mjs Box/bff/tests/*.mjs` must be
clean. Tests use fakes only — no real gateway, no real push service, no network.
