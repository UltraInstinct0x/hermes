# Neo: Grok Live, xAI's voice on the box's SuperGrok sign-in

Grok Live is a third Talk engine beside Realtime (GPT-Live) and Hermes Voice. The voice is xAI's
realtime model (`grok-voice-latest`); the call is billed to the box's SuperGrok sign-in
(`hermes auth add xai-oauth`), or to its `XAI_API_KEY` when there's no sign-in. The credential stays
on the box: the box's `hermes-bot-grok-live` plugin (hermes-bot-app, `box/hermes-bot-grok-live`)
opens `wss://api.x.ai/v1/realtime` with it and relays the frames unchanged. The design follows
Hermes Conduit (MIT), whose wire format and relay this ports.

## 1. How it fits

- Choose it in Settings → Voice & Audio → Talk engine. A call then tries Grok Live whenever it has a
  box to ask; when the box isn't ready, the call says why and goes on as Hermes Voice (§4).
- `TalkLiveEngine` (`Neo/App/`) is what a call needs from a live voice: levels, what was heard and
  said, `onDelegation`, `think`/`speak`, mute, close. `RealtimeTalk` conforms unchanged (an
  extension); `GrokLiveTalk` is the new engine. `TalkSession` holds either in its Realtime slot, so
  the call screen, the phases and the delegation path are shared. `NeoTalkEngines` picks the engine.
- Grok Live isn't a `RealtimeLane` (the Codex lane's seam, `docs/neo-codex-live.md`): a lane answers
  an SDP offer and maps data-channel events, while Grok is a WebSocket on which the app owns the
  session, and the audio rides the same socket as base64 PCM16.
- The wire format is `GrokLiveProtocol` (HermesKit): `session.update` (server turn detection, PCM16
  at 24 kHz both ways, `grok-transcribe`, reasoning off, xAI's own `web_search` and `x_search`, and
  `ask_hermes`), `input_audio_buffer.append`, `conversation.item.create`, `response.create` out; audio
  and transcript deltas, transcripts of what the person said, function calls and `response.done`
  back. Instructions carry the delegation rule, the "never claim work you didn't see done" rule, the
  phone's clock (Grok has none) and the chat's last messages as context.

## 2. Audio

`GrokLiveAudio` runs on the call's `AudioGraph`, the one Realtime uses, so voice processing hears the
voice and keeps it out of the microphone.

- The microphone tap is converted to 24 kHz PCM16 mono and sent in 100 ms chunks. Muted, the chunks
  are silence: the relay closes a socket with no client frame for 60 s, and xAI's turn detection
  ends the person's turn on it.
- The voice's deltas play on a player in the same graph. When xAI hears the person start
  (`input_audio_buffer.speech_started`), playback stops at once and the cancelled response's late
  audio is dropped until the next response starts.
- The voice "is speaking" while its audio plays and for 0.4 s after, for the call's face and phase.

## 3. Handing work to Hermes

- The voice has one function, `ask_hermes {request}`. Its call is answered at once
  (`function_call_output` `{status: "sent"}`, then `response.create`), so the voice says it's on it;
  then the request becomes the chat's next message through `onDelegation`, exactly as a GPT-Live
  delegation does: Hermes gets the voice's wording of the task, the person's own last words decide a
  hang-up (`TalkSession.delegated`).
- Talk's progress (`think`) goes in as a note the voice keeps without answering, once per step. A
  result (`speak`) goes in as a "Hermes: ..." message followed by `response.create`, 600 ms later so
  pieces sent together are told as one, and never while a response is running (xAI refuses a second
  one; it's sent when the running one ends).
- The result is sent once, whole, when Hermes is done (`wantsWholeResult`, as the Codex lane does:
  `DelegatedSpeech`, `docs/neo-codex-live.md` §2). Hermes clears narration it streamed before a tool,
  so pieces sent early could be words the answer no longer has.
- The caption keeps the voice's words up between its sentences and clears 2 s after the last one
  (`holdsLastWords`, `docs/neo-codex-live.md` §5).
- A call that ends while Grok Live is still connecting opens nothing more: the start checks after each
  wait that it's still connecting, so no xAI session runs on after the call.
- Each function call is run once, whether it arrives as its arguments or as its finished item. A
  call by xAI's own tools is xAI's to run and never reaches the app.
- The phone-side tools of the #36 follow-up (show on screen, end the call, answer an approval) are
  not declared yet: they belong in one registry shared by every live engine, so each gets them at
  once rather than through a second bridge.

## 4. On the box, and its states

- `GET /api/plugins/hermes-bot-grok-live/status` → `{ok, model, voice, transport: "relay",
  available, auth, reason}`; `auth` is `subscription` or `api_key`, `reason` names the fix. No
  `?profile=`: the plugin serves the profile `hermes serve` started with, where the sign-in lives.
- `WS /api/plugins/hermes-bot-grok-live/socket` (the BFF passes this one path through, device-token
  authenticated, to the default gateway only). Close codes: 4401 the dashboard token was refused;
  4503 no xAI credential (its reason names `hermes auth add xai-oauth`); 4400 xAI refused the
  credential or the call; 4429 rate limited; 4502 xAI unreachable or dropped (worth a retry); 4500
  failed on the box; 1009 a client frame over 256 KiB; 1000 "Idle for too long".
- Settings → Setup shows a Grok Live row while it's the chosen engine (`docs/setup.md` §4.16):
  ready ("SuperGrok · Eve"), or not set up with the box's reason and the steps; the fallback is
  Hermes Voice. A call that can't start shows the relay's reason and goes on as Hermes Voice
  ("<reason> Using Hermes Voice."). xAI has no session resumption, so a socket that drops mid-call
  ends Grok Live and the call carries on as Hermes Voice ("Switched to Hermes Voice").
- The first Grok Live call says once where the voice goes: "Grok Live: your voice goes to xAI
  through your box's sign-in."

## 5. The mock

`Tools/mock-hermes/grok_live.py`: both routes answer 404 until `POST /api/mock/grok-live
{"installed": true}`. `{"signed_in": false}` makes the status say `available: false` with the fix and
the socket close 4503; `{"refuse": 4400 | 4429 | 4502}` closes with that code; `{"idle_seconds": n}`
shortens the idle close; a frame over 256 KiB closes 1009; a socket without the session token closes
4401. Otherwise the mock plays xAI: `session.updated`, then after about a second of microphone audio
the person "asks" ("what's on my calendar today") and the voice calls `ask_hermes`; the function's
output and a "Hermes: ..." message each get a short spoken answer (silent PCM). `GET
/api/mock/grok-live` lists the calls and each socket's client events (never audio).

What the mock can't show: whether SuperGrok's sign-in is entitled to the realtime voice, xAI's real
event timing and turn detection, the voice's own judgment of when to call `ask_hermes`, and echo cancellation on a device. Those need a call on a real box.
