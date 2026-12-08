# Neo: Realtime on the box's Codex sign-in

Talk's Realtime normally comes from the gateway's own GPT-Live (`GET /api/audio/voice-live/status`
says `gpt-live` and `available`), which needs an OpenAI API key on the box. A Bot whose gateway has
no key can still call in Realtime when the box runs the `talk-desktop` plugin
(Synero/hermes-live-voice): it brokers `gpt-live-1-codex` with the box's Codex sign-in
(`codex app-server`), and the audio still goes by WebRTC from the device to OpenAI.

## 1. When the lane is used

- Realtime is the chosen engine (Settings → Voice & Audio), and the gateway's own GPT-Live isn't
  available for the Bot.
- `GET /api/plugins/talk-desktop/codex/status` answers `ok` with `codexOauth` `valid`, or `expired`
  (the Codex CLI renews the token when the session starts).
- iPhone and iPad only. The lane has no mute event, and only there does Talk zero the microphone
  itself when muted; on a Mac a muted call would still reach OpenAI.

Otherwise nothing changes: the gateway's own Realtime when it has a key, Hermes Voice when neither
is there. If the lane can't connect, the call carries on as Hermes Voice, as it does today
("Realtime couldn't connect. Using Hermes Voice.").

## 2. How it fits

- `RealtimeTalk` (shared) has one seam, `RealtimeLane`: who answers the SDP offer and how events
  map each way. `RealtimeTalk.alternateLane` is set once by `NeoAppFeatures.start`.
- `CodexLiveLane` (`Neo/App/`) answers through `POST codexlive/session {offer, profile, language}`
  and stops the thread with `codexlive/stop` when the call ends (once, however often it finishes).
  `language` is `en`: the plugin only has English and Spanish instruction sets, anything but `en`
  gets the Spanish ones, and the spoken language comes from the box's directive (§3).
- `CodexLiveEvents` (HermesKit) maps GPT-Live's v3 events to the ones `RealtimeTalk` already reads:
  `input_transcript.added` / `output_transcript.added` → `session.input/output_transcript.delta`,
  `delegation.created` → `session.delegation.created`, carrying the task in the voice's own words
  (`item.content[].text`) as its `prompt`. Hermes gets the person's own last words, as Conduit
  found the voice's summary can lose their start or be a stray word; the task stands in only when
  Talk heard nothing since the last handoff (an older request never stands in for a new one), and a hang-up is judged on the person's words alone; going
  out, `session.commentary.append` → `delegation.context.append`. Progress (`session.thinking.append`),
  mute and close have no Codex event and are dropped; so are incoming events it doesn't know.
- On this lane Talk sends a result once, whole, when Hermes is done (`RealtimeLane.wantsWholeResult`):
  one `delegation.context.append`, at most 3,500 characters, as the plugin's desktop half does. The
  first live calls sent pieces as the reply streamed, and the voice left some of them unspoken while
  they showed in the transcript. It is the finished turn's spoken script, never pieces taken while it
  streamed (`DelegatedSpeech`): Hermes clears narration it streamed before a tool, so early
  sentences can be words the answer no longer has.
- Barge-in is the client's job on this lane: while the voice speaks for more than 600 ms, three
  100 ms ticks of input level above 0.11 send `codexlive/interrupt {turnId, threadId}`, once per
  voice turn (the values the plugin's desktop half uses). The level must also clear the gate Talk
  learned from the room (`TalkEars.nearThreshold`), so a sound the gate keeps out of the call doesn't
  cut the reply.

## 3. On the box

- The plugin lives in `~/.hermes/plugins/talk-desktop`, enabled in `plugins.enabled`, mounted by
  `hermes serve` at `/api/plugins/talk-desktop/`. Its routes go through the BFF like any `/api/*`.
- It finds `codex` on `PATH`, `~/.npm-global/bin`, `/usr/local/bin` or `~/.local/bin`; it needs a
  Codex CLI with `realtime_conversation`, signed in with ChatGPT.
- Its voice speaks the language set in `language_directive.txt` (used verbatim when it differs
  from the shipped ones). A plugin update replaces the file: set the directive again after one.
- `codex/login/start` lets any paired device start a Codex sign-in on the box.

## 4. The mock

`Tools/mock-hermes/codex_live.py`: every plugin route answers 404 until
`POST /api/mock/codex-live {"installed": true}`; `{"signed_in": false}` makes `codex/status` say
`missing` and `codexlive/session` answer 502; `{"expired": true}` says `expired` and still opens
one. `GET /api/mock/codex-live` lists the calls made. The mock's SDP answer can't connect, so a mock
call (on the iOS simulator: the lane is off on the Mac) shows the lane being asked and then the fall
back to Hermes Voice; the WebRTC audio, the event mapping on a live session and barge-in need a real
box.

## 5. Captions

- Talk's big captions show the sentence being said, as they do for Hermes Voice: the one still coming in, with the
  one before it while it's under three words, at most 160 characters (`RealtimeCaption`). Sentences and words split by
  the language's rules (`NLTokenizer`), so "Dr." doesn't end one and "。" does. They used to show the
  last 160 characters of the whole reply, so it ran on into one long block.
- A pause of the voice's words over 3.5 s starts a new reply (the old one never carries on); a shorter pause (between
  sentences, when the level drops) keeps the caption up for 2 s instead of blanking it, and it clears at that deadline
  by itself even when nothing else changes (`RealtimeTalk.holdsLastWords`).
- Debug builds write the lane's events by shape (time, type, turn role, text length, whether the voice is heard),
  never their words, to the app's `Library/Caches/codex-events.log`, to trace caption timing on a device.
