# hermes-bot-voice

Moved from hermes-bot-app@c2862193 on 2026-12-09.

The `app_voice` tool: lets the agent switch the app's voice engine and end a voice call, **on the
person's request**.

| action | does |
|---|---|
| `set_mode` + `mode` = `live` / `free` / `auto` | `live` GPT-Live (paid), `free` this Bot's own speech engines, `auto` GPT-Live else free. Applies to the **next** call. |
| `stop_call` | ends the voice call in progress |

**It cannot start a call.** Turning a microphone on is the person's decision, never a tool call's.
The app shows the person a notice for every change (`electron/voice-mode.mjs`,
`applyVoiceControl`), so nothing happens silently.

How it travels: tool -> `desktop_ui.emit_or_error("voice.control", …)` -> gateway event -> the
app's main process (`electron/main.mjs`, `case 'voice.control'`). Only works when the app is the
live client of the turn.

## Install on the box

```sh
cp -r Tools/hermes-bot-voice ~/.hermes/profiles/<profile>/plugins/hermes-bot-voice
# add `- hermes-bot-voice` under plugins.enabled in that profile's config.yaml, then restart
# the gateway unit that serves the profile (plugins are discovered at start-up)
```

## Tests

```sh
cd Tools/hermes-bot-voice && uvx pytest -q
```
