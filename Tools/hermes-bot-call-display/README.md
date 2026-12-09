# hermes-bot-call-display (box plugin)

Moved from hermes-bot-app@c2862193 on 2026-12-09.

Lets a bot put rich content on the owner's call screen. It adds two tools in the `call_display` toolset:

- `show_on_screen(kind, title, content)`: `kind` is `markdown` (`content` is the text, up to 8000 characters), `url`
  or `image` (`content` is a public https address, no login in it). `title` is up to 80 characters. The tool
  description is the policy: only during a call, when the owner asked to see something or something is much clearer
  shown than said (a link, a short table or list, an image); never for the spoken answer itself; one item per request.
- `clear_screen()`: clears the screen.

Both post one small JSON request to the call hub's loopback route `POST /call/internal/display` with the hub secret
(`x-hermes-hub-secret`, read from `~/.hermes/runtime/bot-hub/hub-secret`) and return the decision at once as
`{"decision": ...}`: `shown`, `cleared` or `refused: <why>`. The hub does the strict validation and sends the
`call.display` / `call.display.clear` frames to the call's participants (see `Box/call/box/call-hub/README.md`).

- Fail quiet: a dead hub, a missing secret, a non-loopback URL or no live call is a refused result and at most one
  journal line, never an exception. Titles, text, links and the secret are never logged here.
- The bot key is `gatewayId::profileId` from the Hermes home. The hub files a call under the BOT (`oracle::hermesbot`),
  not under its voice profile (`hermesvoice`), so when the plugin runs in a voice profile it looks the bot up in the
  voice-agent map (`HERMES_BOT_VOICE_AGENTS`, the same JSON the hub reads; default `oracle::hermesbot -> hermesvoice`).
  Enable the plugin in the voice profile as well as in the bot profile.

## Configuration (all optional)

| Variable | Default |
| --- | --- |
| `HERMES_BOT_CALL_DISPLAY_URL` | `http://127.0.0.1:8792/call/internal/display` (must be loopback) |
| `HERMES_BOT_HUB_SECRET_FILE` | `<hermes root>/runtime/bot-hub/hub-secret` |
| `HERMES_BOT_CALL_DISPLAY_BOT` | the full bot key, when the lookup is wrong |
| `HERMES_BOT_GATEWAY_ID` | `oracle` |
| `HERMES_BOT_VOICE_AGENTS` | the default map above |

## Install and test

Copy the directory to `<hermes home>/plugins/hermes-bot-call-display/` in the bot profile and the voice profile and
enable it, like `hermes-bot-call-owner`. Tests (no Hermes needed, fake hub on loopback): `pytest` in this directory.
