# hermes-bot-voice-delegate

Moved from hermes-bot-app@c2862193 on 2026-12-09.

The `voice_delegate` tool for the **voice agent**: the default voice-call layer of every bot (a
Hermes profile such as `hermesvoice`, not in the roster, not meant to be customised). It is a thin
layer that manages the call session only; the bot does the real work in its own Bot Chat.

How a request travels (the app side is `electron/voice-agent.mjs`):

1. the person speaks plainly; the voice agent speaks a one-line acknowledgement, then calls
   `voice_delegate(prompt)` with the request rewritten as the person would type it;
2. the tool emits the `voice.delegate` desktop event (like `app_layout` emits `layout.apply`);
3. the app submits `prompt` plus a one-line audience note to the bot's Bot Chat as an ordinary
   **user** message and records a voice turn (request = `prompt`, words = what was said), so the
   chat bubble toggles between the two;
4. when the bot's turn ends the app relays its reply while a call is open: a SHORT plain reply
   (about 280 characters, no code, links or markdown) is spoken verbatim by the app with no model
   turn, a long or structured one is handed to the voice agent in a message starting
   `[hermesbot result]` to summarise. This also covers replies nobody delegated.

Nothing the voice agent says reaches the bot's chat, and no agent-to-agent rows are created. It
only works when the Hermes Bot app is the live client of the turn.

Context the voice agent needs (who the bot is, a reply already spoken aloud, the seed of earlier
turns) rides in front of the next utterance in a `[voice context] ... [end context]` block. Hermes
has no RPC that appends a message without running a model turn, so this costs no extra call.

## Round 3 behaviour (persona v5)

- The voice agent answers anything that needs no tools or private data itself (jokes, quick facts,
  math, rephrasing) and runs the Hermes app with `app_layout` (the Hermes app only; never `app_voice`).
- `voice_delegate(prompt, delivery, context)`: `delivery` is `speak_full` (read the whole reply) or
  `summarize` (default); `context` (at most 300 characters) is appended to the delegated message when
  the request refers back to earlier talk. The delegated message always ends with an audience note
  that keeps the bot in the Hermes app.
- The bot's reply is spoken as it streams. Under `summarize`, once it turns long (over 280
  characters) or structured (code, link, list, table, path) the app stops after the last finished
  sentence and hands the whole reply to the voice agent to summarise; under `speak_full` all of it
  is read.
- At the start of a call the voice agent gets a bounded digest of what the bot wrote while no call
  was open (read from the bot's chat rows newer than the voice chat's last activity).
- A deterministic alias table (`src/features/voice-engine/transcript-aliases.data.ts`) corrects known
  mishears after speech recognition ("cat sayfasini ac" to "chat sayfasini ac"). A corrected turn
  carries a `[Transcript note]`; the persona confirms an action on it first. The raw words stay in
  the bubble.
- Probes (`tests/probe-live-voice-agent.mjs`) refuse the live profile: use a copy such as
  `hermesvoice-test`.

## Round 4 (persona v6)

- **The voice agent runs the in-app browser itself.** `desktop_preview` (open, close, read) and
  `drive_preview` (elements, click, type, scroll) are taken out of the profile's `tools.tool_search.defer`
  list so their schemas are visible (about +0.9k cached tokens); with `app_layout` that is the whole
  Hermes-app surface. No mac computer-control tool, no `app_voice`. The app attributes the voice
  session's `preview.open` / `layout.apply` events and its `preview.read` / `preview.act` requests to
  the bot the call is on.
- **Opening lines are pre-recorded.** `voice_delegate(kind, lang)` picks a pool in
  `electron/voice-fillers.pools.json` (kind x language, plain data); the model says nothing before the
  tool. `node scripts/generate-voice-fillers.mjs` (re)generates the clips with the gateway TTS; the app
  also generates missing ones in the background and speaks the phrase when a clip is missing.
- **Clarify.** `platform_toolsets.cli: [clarify]` enables the tool. The voice session's question is
  spoken and shown as a transient card in the voice bubble; the answer is a click or the person's voice.
  It never enters the bot's chat.
- After `voice_delegate` the voice turn is ended (`session.interrupt`), so no text about the hand-off is
  ever generated or stored in the voice chat.

## Voice flow and the context window (round 6)

- The chat icon in the voice bubble now opens the **voice flow**: a read-only running transcript of the
  call (the person's raw words and the voice's replies, live as they stream, plus the voice chat's
  history). No bubbles to click, no composer. The bot's own chat stays in the main window with the
  delegated requests and results. Without a voice agent the bubble keeps its old chat surface.
- A new call carries two backgrounds, both labelled as ended activity: the previous voice chat (only
  if it was active within `HERMES_BOT_VOICE_CONTEXT_MAX_AGE_HOURS`, default 12; an older one starts a
  fresh chat with no seed, but still shows in the flow) and the bot's recent text-chat context.

## Round 7 (persona v8)

- **Research is delegated by default.** Broad research, compare, investigate, learn and how-to requests
  go to `voice_delegate` (kind researching or planning) without the person having to ask. Opening a page
  is for "show me / open"; when both are asked, the voice opens the page first and delegates last.
- **One person, in every string.** The persona, the filler pools, the tool description and every
  string the app writes for the voice model are scanned by tests for hand-off wording (arka plan,
  background, gönder, "passed it on" and so on).
- **No double reading.** After the reply was read as it streamed, the voice is handed only the UNSAID
  rest and told what was already said: at most one short closing sentence, or `[SILENT]`; when the lead
  covered everything nothing is handed over at all.
- **Progress while work runs.** Each delegation gets a timer (first after 20 s, then every 35 s, at
  most 4; `HERMES_BOT_VOICE_PROGRESS_FIRST_S`, `_EVERY_S`, `_MAX`). It asks the voice, with one cheap
  model call, for ONE status sentence built from the live frames of the bot's session (subagent and
  tool frames: tool name, preview, step count, summary), never while the person speaks or the voice
  plays, cancelled when the result arrives, on Stop and on hang-up. "Where your work stands right now"
  also rides every utterance while work is pending, so "ee ne oldu" is answered from facts.
- Hermes' "Operation interrupted: waiting for model response" marker is never spoken, shown or carried.
- A corrected name ("brime agent değil prime agent") is noted for the call and the voice drops what it
  opened for the wrong one; `Tools/box-voice/data/aliases.json` also maps the known Prime Agent mishears.

## Round 8 (persona v9): clarify is used when typing is the way out

Measured on the box (`hermesvoice` state.db, read only): the voice session HAS the `clarify` tool in its tool
list, and it has never been called (0 of all tool calls; the tools used are `voice_delegate`, `desktop_preview`,
`app_action`). In the last turns the person said "dediğim şeyi anlayamıyorsun yazayım mı" and the voice answered
"Evet, yazın lütfen" and later "Tamam, sorayım" aloud: it invited typing but never opened the card, which is the
only place to type in a call. v9 rewrites the ASKING rule: clarify (one question, no choices, for a typed answer)
whenever typing, precision, several choices, "you do not understand me" or a twice-garbled word is involved, and
never "please type" without the clarify call. The app side (card in the voice bubble) is unchanged in meaning; it
is now an emphasised alert dialog with focus handling.

## Profile setup (voice agent only; never the bot's own profile)

```sh
cp -r Tools/hermes-bot-voice-delegate ~/.hermes/profiles/hermesvoice/plugins/
cp Tools/hermes-bot-voice-delegate/SOUL.hermesvoice.md ~/.hermes/profiles/hermesvoice/SOUL.md
# profile.yaml:  description: 'Hermes Voice persona v9: ...'   (the app reads "persona vN" from it)
# config.yaml:
#   plugins.enabled: [box-voice, hermes-bot-layout, hermes-bot-voice-delegate]   # app_layout: the voice runs the Hermes app
#   agent.bot_mode_protocol: false     # no injected message_agent (and about 1.3k tokens less)
#   platform_toolsets.cli: [clarify]   # clarify cards
#   tools.tool_search.defer: remove desktop_preview and drive_preview   # the voice runs the in-app browser
#   agent.reasoning_effort: none       # see "Thinking off" below
```

Never give the voice agent `app_voice`: it must not be able to switch or stop calls.

## Continuity across calls

A Hermes session keeps the system prompt it was created with. The app resumes the voice profile's
canonical Bot Chat; it starts a fresh one (the old one is renamed `Bot Chat (earlier DATE)`, the new
one is created as a `desktop` session and named `Bot Chat` with `session.title`) when the profile's
declared persona version is newer than the one marked in the chat's first message, or the chat has
grown past a cap. The fresh chat's first message carries the last N turns (default 6), framed as an ended earlier call. Knobs:
`HERMES_BOT_VOICE_SEED_TURNS`, `HERMES_BOT_VOICE_ROLLOVER_MESSAGES` (default 150),
`HERMES_BOT_VOICE_AGENTS` (JSON map of bot key to voice profile, `{}` turns the feature off).
Raise the `persona vN` number in `profile.yaml` whenever `SOUL.md` changes.

## Thinking off

`agent.reasoning_effort: none` (and `agent.reasoning_overrides`) are the native flags, but Hermes'
OpenRouter provider omits the reasoning field for Anthropic models it does not know as
"reasoning optional" (`plugins/model-providers/openrouter/__init__.py`,
`_ANTHROPIC_REASONING_OPTIONAL_SUBSTRINGS`; `claude-haiku-5.5` is not in the list, `claude-haiku-4.5`
is). Measured: native flags on `claude-haiku-5.5` give reasoning tokens (87 to 97 over three turns),
on `claude-haiku-4.5` they give 0, but 4.5 costs ten times as much. So the profile keeps a custom
provider entry (`providers.or-voice`, `extra_body.reasoning.enabled: false`) on 5.5. The upstream fix
is one more substring in that tuple.

## Tests

```sh
cd Tools/hermes-bot-voice-delegate && uvx pytest -q
```
