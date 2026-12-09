# hermes-bot-call-owner (box plugin)

Moved from hermes-bot-app@c2862193 on 2026-12-09.

Lets a bot call the owner's iPhone and hang up (`specs/S27-bot-calls-owner.md`, R9). It adds these tools in the
`call_owner` toolset (`call_owner` and `end_call` in a bot profile, `end_call` and `go_standby` in the voice profile):

- `call_owner(reason, urgency?)`: rings the owner. The tool description is the policy: ONLY when the owner asked to
  be called or woken, a routine says so, or something time-critical needs him now; never for progress or routine
  status. `reason` is one short sentence the bot says first when he answers. `urgency` is `checkin` (default) or
  `urgent`.
- `end_call()`: hangs up the bot's call. ONLY when the owner explicitly asks to hang up or clearly says goodbye
  ('kapat', 'görüşürüz', 'bye'), after a short goodbye aloud. NEVER because the owner is silent, quiet or thinking or
  the topic is done; hanging up stays his decision. When in doubt the voice agent uses `go_standby`.
- `go_standby()` (voice profile only): the voice agent says one short line aloud, then calls this when the owner goes
  quiet, asks for quiet or the talk pauses. The BFF forwards it to the hub (`POST /call/internal/standby`): the call
  stays open, the microphone is still transcribed, nothing reaches the model and nothing is spoken until a wake
  word ('hermes', 'hey hermes', the bot's id, or `HERMES_BOT_WAKE_WORDS` on the hub) brings it back.

They post one small JSON request to the BFF intake `POST /bff/internal/call-owner` over loopback with the shared
intake secret (`x-hermes-push-secret`, the same file as `hermes-bot-push`), and return the BFF's decision at once
as `{"decision": ...}`: `ringing`, `ended`, `standby` or `refused: <why>`. They never wait for the owner to answer.

- No chat session is needed: the bot key is `gatewayId::profileId` taken from the Hermes home, so cron and routine
  turns (and `hermes serve` under the shared root) work like a chat turn.
- Fail quiet: a dead BFF, a missing secret, a non-loopback URL or a switched-off feature (404) is a refused result
  and one journal line, never an exception. The reason text and the secret are never logged here.
- The limits (1 call per 10 minutes, 8 per day, urgent still bound by the day cap) and the opener live in the BFF.
- Not done here: `set_alarm` (needs iOS AlarmKit and the pending-alarm list, a later slice of S27).

## Configuration (all optional)

| Variable | Default |
| --- | --- |
| `HERMES_BOT_CALL_OWNER_URL` | `http://127.0.0.1:8791/bff/internal/call-owner` (must be loopback) |
| `HERMES_BOT_PUSH_SECRET_FILE` | the BFF's `runtime/bff/push-intake-secret`, found in the profile home, the shared root or any profile |
| `HERMES_BOT_CALL_OWNER_BOT` | the full bot key, when the default below is wrong |
| `HERMES_BOT_GATEWAY_ID` | `oracle` (the gateway part of the bot key) |

The BFF side is off (every request answers 404, so the tools return `refused: calls are switched off`) until
`BFF_CALL_OWNER=on`, the S22 APNs setup and the call hub route are configured.

## Install and test

Copy the directory to `<hermes home>/plugins/hermes-bot-call-owner/` and enable it for the profile, like
`hermes-bot-push`. Tests (no Hermes needed, fake BFF on loopback): `python -m pytest` in this directory.
