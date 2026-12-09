# Call hub (S19)

Moved from hermes-bot-app@c2862193 on 2026-12-09.

A Node service that holds voice calls on the box so any paired client (iPhone, phone PWA, desktop) can
start, join, take over and end a call. Spec: `specs/S19-call-hub.md`. No npm dependencies; it imports the
shared pure modules from `electron/` and `vendor/`, so it runs from a repo-shaped tree (see "Deploy").

```
client --TLS--> tailscale serve :9443 --> BFF 127.0.0.1:8791  GET /api/call/ws  (Bearer device or tailnet identity)
BFF --(loopback, secret header, device headers)--> hub 127.0.0.1:8792  /call/ws
hub --(loopback, gateway token)--> hermes serve 127.0.0.1:9119  JSON-RPC /api/ws, /api/audio/*
```

The client-facing path is `/api/call/ws` (or `/gw/<id>/api/call/ws`, where `<id>` is the gateway the hub
fronts, `oracle` on this box). `/call/ws` is the hub's own endpoint and is not reachable through the BFF.
The wire protocol is spec section 5.2; the BFF forwards bytes unchanged, text and binary, close codes included.

## Measured on the box (2026-10-12, read-only)

| Fact | Consequence |
|---|---|
| The BFF (`hermes-bot-bff`) listens on 127.0.0.1:8791 (`BFF_PORT=8791`) | The hub's code default (8791) would collide. The unit sets `HERMES_BOT_HUB_PORT=8792`. |
| The gateway (`hermes serve`) is on 127.0.0.1:9130 | The code default (19119) is wrong for the box. The unit sets `HERMES_BOT_HUB_GATEWAY_URL=http://127.0.0.1:9130`: the same serve process the iPhone apps use (`hermes-serve-desktop`), because hermes-agent lets only ONE process hold a Bot Chat (rpc 4090 otherwise). Since 2026-11-26. |
| The BFF runs with `HERMES_HOME=/home/ubuntu/.hermes/profiles/hermesbot` | The BFF's default secret path would be under that profile. Both sides are given the explicit directory `/home/ubuntu/.hermes/runtime/bot-hub`. |
| The gateway token is in `/home/ubuntu/.secrets/hermes-serve.env` as `HERMES_DASHBOARD_SESSION_TOKEN` | The unit reads that file; the hub accepts that variable name. |
| Service node is `/home/ubuntu/.hermes/tools/node-26.7.0-linux-arm64/bin/node`; user lingering is on; `rsync` is installed | The unit and the deploy script use exactly that node. |

## Deploy

From a clean checkout of the commit to ship (the script refuses a dirty file set):

```
scripts/deploy-call-hub.sh --dry-run        # no ssh: the plan, the file set, the commands
scripts/deploy-call-hub.sh                  # stage, check with the service node, promote, write build.json
```

It rsyncs exactly the files in `box/call-hub/deploy-files.txt` (never tests, never `node_modules`) to
`~/hermes-bot/call-hub` on the box, keeping the repo layout:

```
~/hermes-bot/call-hub/
  build.json                      {"sha": "...", "builtAt": "..."}   (the hub's /call/health reports it)
  box/call-hub/*.mjs              the hub (12 modules), hermes-bot-call-hub.service, README.md
  electron/{voice-agent,voice-agent-core,voice-fillers,runtime-core,requests}.mjs
  electron/local-voice/server-alias.mjs
  vendor/hermes-shared.mjs
```

`box/call-hub/tests/deploy-kit.test.mjs` fails when that list stops matching the real import graph of
`server.mjs`, so a new import cannot be forgotten. The script checks every `.mjs` with the service node
(`node --check`) and imports `server.mjs` once on that node before it touches the live directory. It prints the
restart commands and never runs them.

### Install (first time), in this order

1. `scripts/deploy-call-hub.sh` (above).
2. Install and start the unit (the hub creates its shared secret on first start):
   `ssh oracle 'mkdir -p ~/.config/systemd/user && cp ~/hermes-bot/call-hub/box/call-hub/hermes-bot-call-hub.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now hermes-bot-call-hub'`
3. Check it: `ssh oracle 'curl -fsS http://127.0.0.1:8792/call/health'` should answer `{"ok":true,...,"gateway":"up","build":{"sha":...}}`.
4. Point the BFF at it (this is what turns the route on) and restart the BFF:
   append `BFF_CALL_HUB_URL=http://127.0.0.1:8792` and `BFF_CALL_HUB_SECRET_FILE=/home/ubuntu/.hermes/runtime/bot-hub/hub-secret` to `~/hermes-bot/bff.env`, then
   `ssh oracle 'systemctl --user restart hermes-bot-bff'`.
5. Check the BFF: `ssh oracle 'curl -fsS http://127.0.0.1:8791/bff/health'` shows `"callHub":"enabled"`.

The BFF must also run the code of this change (`Box/bff/`): deploy it the way the BFF is normally deployed.
Until step 4, the BFF answers 404 for the route, so deploying the BFF code alone changes nothing.

### Every later deploy

`scripts/deploy-call-hub.sh`, then `ssh oracle 'systemctl --user restart hermes-bot-call-hub'` and the health check. The greeting change needs only this
(the deploy set now includes `electron/voice-fillers.pools.json`; no new env is required, greetings default ON).
A restart ends live calls with reason `hub_restart` (spec R30); do it between calls. The BFF needs no restart for a hub deploy.

### Where did the audio stop? (call counters)

Every call keeps counters, never any text. They are in `/call/health` (`live` while the call runs, `recent` for the
last five ended calls), in the journal as one `call stats id=... uplink frames=.. accepted=.. dropped=[..] | eos ..
| stt .. | tts .. | turns .. | greeting ..` line when the call ends, and in the call's stored events as `call.stats`.
Read it left to right:

- `uplink frames=0`: no mic audio reached the hub at all (phone side: look at its Details block).
- `uplink dropped=[stale_epoch=N]` or `not_owner`/`not_active`/`bad_frame`/`rate_limited`: the hub refused the frames; the
  journal names the first one of each reason (`uplink frame dropped call=.. reason=..`).
- `accepted>0` but `stt opened=0`: the gateway speech socket never opened; `stt errors>0` has a `stt failed` journal line.
- `eos received=0` with `eos auto>0`: the phone never sent end-of-speech and the hub ended the utterance itself after 2.5 s.
- `stt finals>0 empty=finals`: the gateway heard only silence (the audio was too quiet or empty).
- `turns submitted>0` and `tts started=0`: the voice agent got the words but did not speak.

```
ssh oracle 'curl -fsS http://127.0.0.1:8792/call/health'
journalctl --user -u hermes-bot-call-hub --since "10 min ago" | grep -E "call stats|uplink|stt|auto-eos"
```

### The greeting at call start

When a free call becomes active the bot says something first: the voice agent's own `greet()` (same pools and same
resume rule as the desktop: a plain line for a fresh voice chat, a "let's continue" line when the chat has history),
spoken by the gateway TTS to the owner as the first reply (`tts.start`, PCM, `tts.end`, plus a transcript line for the
bot). Once per call: not on rejoin, takeover or a second client. It waits 500 ms and is skipped if the person spoke
first, if the pool is empty or if `HERMES_BOT_HUB_GREETING=off`. A failure is one journal line and never ends the call.

- Counters: it is in `tts started` and in `greeting played=.. skipped=.. failed=..` of the `call stats` line.
- `greeting played=0 skipped=1` on a call where nothing was heard: the person spoke first, the owner had changed, or
  the pools are empty (the file `electron/voice-fillers.pools.json` must be in the deploy; the deploy set has it).
- `greeting played=1` but silence on the phone, with `tts failed=1`: the gateway TTS failed (`tts failed call=..` line).
- To turn it off without a code change: add `Environment=HERMES_BOT_HUB_GREETING=off` to the unit (or a drop-in),
  `systemctl --user daemon-reload`, restart the hub between calls.

### The ring (S27): the box calls the owner

`POST /call/internal/ring` on the hub's loopback port, only from the BFF: loopback, `x-hermes-hub-secret`, never
proxied (a request with `x-forwarded-for` or tailnet identity headers is refused). Body
`{bot_key, opener, reason_context?, ring_ms?}`: `opener` 1 to 200 printable characters with no em or en dash,
`reason_context` up to 300, `ring_ms` 10000 to 90000 (default 90000). Answers:

| Status | Body | Meaning |
|---|---|---|
| 200 | `{ok:true, call_id, expires_at}` | the ring call exists (`expires_at` in ms); the BFF now sends the VoIP push |
| 409 | `{ok:false, code:"call_exists"}` | the owner is already in a call with this bot: nothing must ring |
| 503 | `{ok:false, code:"unavailable"\|"limit_reached"}` | no voice agent for the bot, another gateway, the voice chat did not open, or the hub is full |
| 400 / 413 / 403 / 405 | `{ok:false, code}` | bad body, too large, wrong secret, not POST |

The ring call is a `free` call with NO owner and `origin: "ring"` in its summary (`call.state`, `hello.ok.calls`).
Its voice chat is opened before the answer, so a pickup is instant. Nobody taking it within `ring_ms` ends it
`no_answer`; a client sending `{type:"ring.decline", call_id}` ends it `declined` (answer `ring.declined`; a ring
already answered or gone is `not_found`). The first `call.take` makes that device the owner with epoch 1, stops the
ring timer and, 500 ms later, the bot speaks the `opener` once as its first reply (also with
`HERMES_BOT_HUB_GREETING=off`; a pool line never replaces it). `reason_context` rides once in the voice agent's next
context block, so "why did you call" gets a real answer. Neither text is ever written to the journal.

- `/call/health` has `rings: {created, answered, no_answer, declined, busy, failed}` since the hub started.
- Journal: `ring created call=<id> bot=<key> ring_ms=<n>`, `ring answered call=<id> epoch=1`,
  `ring ended call=<id> outcome=no_answer|declined`, `ring refused bot=<key> reason=<code>`.

### The call screen: the bot shows something on the owner's phone

`POST /call/internal/display` on the hub's loopback port: same auth and never-proxied rule as the ring and end
routes (loopback, `x-hermes-hub-secret`). Body `{bot_key, op: "show"|"clear", item?}`. Answers: 200 `{ok:true, call_id}`,
404 `{ok:false, code:"not_found"}` (no live call for that bot), 400 `{ok:false, code}` with `bad_request` (shape, op,
bot key), `bad_item`, `bad_id`, `bad_kind`, `bad_title`, `bad_body` or `bad_url` (the content is never echoed), 413 too
large, 403 wrong secret, 405 not POST. The item is `{id (uuid), kind: "markdown"|"url"|"image", title (1 to 80),
body (markdown only, up to 8000), url (url and image: https, up to 1000, no credentials, no localhost, private,
link-local, tailnet or IPv6-literal host)}`. The hub keeps at most 5 items per call (oldest dropped; the same `id`
replaces); the call end drops them. The journal gets `display shown call=<id> kind=<k> title_len=<n> size=<n>` only.

Hub to client frames (both persisted: in the replay ring and the stored events):

| Frame | Shape | Meaning |
|---|---|---|
| `call.display` | `{type, call_id, item, at, seq}` | put this item on the call screen |
| `call.display.clear` | `{type, call_id, at, seq}` | clear the call screen |

Sent to every participant of the call. A connection that joins or takes a call that has items also gets each current
item as a standalone `call.display` frame (oldest first) right after `call.joined` (or `call.taken`), because clients
that read only transcript rows from `call.joined.events` would miss them; the same events are also inside
`call.joined.events`, so a client applies a repeated `id` as a replace. The plugin is `Tools/hermes-bot-call-display`.

### Standby: the bot listens, nothing more

The voice agent calls `go_standby` (plugin `Tools/hermes-bot-call-owner`, voice profile only) when the owner goes quiet,
asks for quiet or the talk pauses; it never ends a call for that reason. The plugin posts `{kind:"standby"}` to the
BFF intake, which calls `POST /call/internal/standby {bot_key, on?}` on the hub (loopback, `x-hermes-hub-secret`, same
rules as end and display): 200 `{ok:true, call_id}`, 404 `not_found` (no live call), 400 `bad_request`, 403, 405.
While `ctx.standby` is on: every FINAL transcript without a wake word is dropped (never submitted, nothing spoken, no
filler, not in the persisted transcript), partials are not shown, and the line the agent was saying is finished (its
unfinished tail is flushed to speech) but nothing after it is spoken. A wake word turns standby off and the utterance
is submitted as usual (the word stays in the text); so does text the owner types. A wake word heard while the bot is
still speaking is ignored (its own line must not wake it through the microphone). Standby never ends a call: the 4 h
maximum and the ownerless timers are unchanged. Wake words, matched as whole folded tokens (lowercase, Turkish letters
to ASCII, letters and digits only): the bot's profile id (`hermesbot`), `hermes`, `hey hermes`, plus
`HERMES_BOT_WAKE_WORDS` (comma list, added to those; a phrase also matches folded into one word).

| Frame | Shape | Meaning |
|---|---|---|
| `call.standby` | `{type, call_id, on, at, seq}` | the bot is in standby (`on: true`) or back (`on: false`); persisted |

A connection that joins or takes a call that is in standby also gets the current `call.standby {on:true}` right after
`call.joined` (or `call.taken`); an awake call sends none. Shared samples: `call-standby-frames.json` (iOS fixtures).

### Rollback

`ssh oracle 'systemctl --user disable --now hermes-bot-call-hub'` and remove the two lines from `bff.env`
(then restart the BFF). The hub keeps no state any client needs; every client falls back to what it did before.

## The shared secret

The BFF is the only thing that may name a device to the hub, so the hub accepts a socket only from loopback
with `x-hermes-hub-secret` equal to its secret. By default the hub creates `hub-secret` (64 hex characters,
0600) in its state directory on first start and the BFF reads that file (lazily: a hub that starts after the
BFF still works; `kill -HUP` re-reads it after a rotation). To rotate: stop the hub, delete the file, start
the hub, `systemctl --user kill -s HUP hermes-bot-bff`. To pin the secret from the environment instead, put
`HERMES_BOT_HUB_SECRET=<hex>` in a 0600 file, list it as an `EnvironmentFile` in the unit and set
`BFF_CALL_HUB_SECRET` the same way for the BFF. The value is never in the repo, in a log or in an audit line.

## BFF side

| Key (`bff.env`) | Default | Meaning |
|---|---|---|
| `BFF_CALL_HUB_URL` | unset | `http://127.0.0.1:<port>` of the hub. Unset (or not loopback http) means the route does not exist (404). |
| `BFF_CALL_HUB_GATEWAY_ID` | the default gateway's id (`oracle`) | The one gateway the hub fronts; only that id is routed. |
| `BFF_CALL_HUB_SECRET_FILE` | `$HERMES_HOME/runtime/bot-hub/hub-secret` | The hub's secret file. Set it explicitly: the BFF's `HERMES_HOME` is a profile directory on this box. |
| `BFF_CALL_HUB_SECRET` | unset | The secret itself (instead of the file). |

Auth is the gateway upgrade's: tailnet identity from loopback, or `Authorization: Bearer <device token>`;
a cookie alone never authorizes an upgrade, it only names the caller. A browser `Origin`, when sent, must be
the app's own https origin. The hub is told `x-hermes-device` (the device's public handle, or `id-` plus 16 hex
characters of a SHA-256 of the login for the desktop), `x-hermes-device-kind` (`ios` for a Bearer device, `pwa`
for a cookie device, `desktop` for identity alone) and `x-hermes-device-label`. Every client header and the whole
query string are dropped. Limits per caller: 30 opens a minute and 4 sockets at once (429 beyond). Audit lines
`call.ws.open` and `call.ws.refuse` carry the actor (`device:<6>` or `desktop`) and a reason, nothing else.
Revoking a device closes its call socket.

## Environment of the hub (all set by the unit)

| Variable | Value on the box | Note |
|---|---|---|
| `HERMES_BOT_HUB_PORT` | 8792 | Loopback only; there is no setting that widens the bind. |
| `HERMES_BOT_HUB_GATEWAY_URL` | `http://127.0.0.1:9130` | |
| `HERMES_BOT_HUB_GATEWAY_ID` | `oracle` | Must be the gateway part of every bot key served. |
| `HERMES_BOT_HUB_STATE_DIR` | `/home/ubuntu/.hermes/runtime/bot-hub` | Calls, events (90 day retention), `hub-secret`. |
| `HERMES_DASHBOARD_SESSION_TOKEN` / `HERMES_GATEWAY_TOKEN` | from the env file | The gateway token; scrubbed from every log line. |
| `BFF_EVENT_URL` | unset (off) | S22: `http://127.0.0.1:8790/bff/internal/push-event`. The hub posts `call.state` (call id, bot key, state, owner handle, start time; never audio or text) so the BFF can morph the owner's always-on Live Activity. Loopback http only, fail quiet. The shared secret is read from `BFF_EVENT_SECRET_FILE` (default `$HERMES_HOME/runtime/bff/push-intake-secret`, created by the BFF when APNs is configured). |
| `HERMES_BOT_VOICE_AGENTS` | unset | The same JSON map the desktop reads; unset uses the built-in default. |
| `HERMES_BOT_WAKE_WORDS` | unset | Extra standby wake words (comma list), besides the bot's id, `hermes` and `hey hermes`. Restart the hub to change it. |
| `HERMES_BOT_HUB_GREETING` | unset (on) | The call-start greeting. `off`, `0`, `false` or `no` turns it off; read at start, so restart the hub to change it. |
| `HERMES_BOT_HUB_BUILD_FILE` | `<deploy root>/build.json` | |

## Clients that go to the background (iPhone locked)

The hub tolerates a client whose socket stalls or drops; the audio session that keeps the app alive is the
client's job. The rules a client follows:

- The hub sends a WebSocket ping every 20 s and drops a socket after 45 s without any frame. A client may also
  send `{"type":"ping"}` at least every 20 s (it answers `pong`); that keeps NAT and Tailscale paths warm.
- A dropped owner keeps the call for 15 s with the same `owner_epoch`. To resume, reconnect (same device
  handle, which the BFF derives from the credential), wait for `hello.ok`, then `call.join {call_id, since}`;
  `hello.ok.yours` already lists the call, the role and the current epoch. A new connection of the same device
  replaces the old socket at once (the old one is closed with 4009), so a quick reconnect never waits for the
  old socket to time out and keeps the role without an epoch change.
- After the 15 s the owner is released and the epoch moves on. The call lives on (ownerless, nothing spoken)
  for up to 5 minutes. The client rejoins with the same `call_id`, sees `you.role = listener`, and calls
  `call.take` to speak again; it then gets a fresh epoch. A client never reuses an epoch it held before a
  reconnect: it always takes the epoch from `call.joined.you`, `call.taken` or `hello.ok.yours`. Audio sent with
  an old epoch is dropped with `stale_epoch` and the error carries the current one.
- Audio frames before `call.join` on a new socket are refused (`not_found`); join first.

## Live checks (the lead runs these; the probe is never run by CI or a cloud session)

`scripts/probe-call-hub-live.mjs` answers L1 to L3 of the spec against a throwaway copy profile on its own
`hermes serve` (never the live port 9119, never the live voice profile, the bot chat is faked in the probe):

```
ssh oracle 'hermes profile create hermesvoice-test --no-skills --no-alias'      # skip if it exists
ssh oracle 'cp ~/.hermes/profiles/hermesvoice/{config.yaml,SOUL.md,profile.yaml,.env} ~/.hermes/profiles/hermesvoice-test/'
ssh oracle 'cp -r ~/.hermes/profiles/hermesvoice/plugins ~/.hermes/profiles/hermesvoice-test/'
ssh oracle 'nohup hermes -p hermesvoice-test serve --isolated --host 127.0.0.1 --port 9188 --skip-build >/tmp/probe-serve.log 2>&1 &'
ssh -N -L 19188:127.0.0.1:9188 oracle &
VOICE_PROBE_PROFILE=hermesvoice-test node scripts/probe-call-hub-live.mjs
```

It needs no deployed hub (it runs one in process on the Mac) and costs a few model, STT and TTS calls. Use
`--only L2,L3` to skip the model turn of L1, `--dry-run` to see it pass over fakes. `PROBE_CANNED_PCM=<file>`
(PCM16 mono 16 kHz) replaces the audio L3 takes from L2. Exit 0 means every selected check passed; the last
line is `RESULT {json}`. Afterwards stop the tunnel and the throwaway serve.

## Tests

`node --test box/call-hub/tests/*.test.mjs` (CI job `box-call-hub`; also in `tests/cloud-node-tests.txt`).
Fakes only: no audio, no real STT, TTS or OpenAI connection, nothing beyond loopback.
