# Box/call

Moved from hermes-bot-app@c2862193 on 2026-12-09.

Everything for server-held calls lives here. This folder mirrors the tree that the deploy script puts in `~/hermes-bot/call-hub` on the box. The hub imports `../../electron/*` and `../../vendor/*` and reads `../../electron/voice-fillers.pools.json`, and the systemd unit runs `box/call-hub/server.mjs`. So every path in this tree, including the ones in `box/call-hub/README.md` and `box/call-hub/deploy-files.txt`, is relative to `Box/call/`, not to the repo root.

| Path | What it is | Source in hermes-bot-app |
| --- | --- | --- |
| `box/call-hub/` | The call hub (S19): the server, call model, store, unit file and tests. | `box/call-hub/` |
| `electron/` | The pure voice modules that the hub shares with the old desktop app: voice agent, fillers, greeting pools, runtime helpers and the server alias. Only the files in the hub's import graph are here. | `electron/` |
| `vendor/hermes-shared.mjs` | The bundled Hermes gateway client (from hermes-agent `apps/shared`). | `vendor/` |
| `scripts/deploy-call-hub.sh` | Stages, checks and promotes the file set to the box. It restarts nothing. | `scripts/` |
| `scripts/probe-call-hub-live.mjs` | A live probe that the lead runs from the Mac. CI never runs it. | `scripts/` |
| `tests/fixtures/fake-gateway.mjs` | The loopback fake gateway that the hub tests use. | `tests/fixtures/` |
| `tests/probe-guard.mjs` | The guard the live probe uses to refuse the live voice profile. | `tests/` |

The call-display and standby frame tests read Neo's shared fixtures in `Packages/HermesBox/Tests/HermesBoxTests/Fixtures/`. Those files are identical to the hermes-bot-app copies.

## Call plugins (Hermes plugins under `Tools/`)

| Plugin | Role in a call |
| --- | --- |
| `Tools/hermes-bot-call-display` | Lets the bot show a note, link or image on the call screen. |
| `Tools/hermes-bot-call-owner` | Lets a bot ring the owner's iPhone and hang up (`call_owner`, `end_call`, `go_standby`). |
| `Tools/hermes-bot-voice` | `app_voice`: switches the voice engine and ends a call, on the person's request. |
| `Tools/hermes-bot-voice-delegate` | `voice_delegate` and the call persona (`SOUL.hermesvoice.md`). |
| `Tools/hermes-bot-grok-live` | The Grok Live relay, xAI's voice as a Talk engine. |
| `Tools/box-voice` | Box speech-to-text and text-to-speech, the transcript alias table and the gateway patch. |

The BFF side of calls (the `/call` route, ring and VoIP push) is in `Box/bff/`.

## Test

```sh
cd Box/call && node --test box/call-hub/tests/*.test.mjs
```

The hub needs a recent Node and no install. `deploy-kit.test.mjs` needs a git checkout.

## Deploy

Read `box/call-hub/README.md` ("Deploy") first. From a clean checkout, from the repo root:

```sh
Box/call/scripts/deploy-call-hub.sh --dry-run      # validates the file list, no ssh
DEPLOY_HOST=<box-ssh-host> Box/call/scripts/deploy-call-hub.sh
```

The script prints the restart and verify commands but runs none of them.
