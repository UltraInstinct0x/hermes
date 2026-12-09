// electron/voice-agent.mjs: the VOICE AGENT of a bot (a separate Hermes profile such as
// `hermesvoice`): a full conversational agent for the call that answers anything needing no tools or
// private data itself, controls the Hermes app, and hands real work to the bot. Two sessions stay
// separate: the voice call session (the voice profile's own Bot Chat) and the bot's Bot Chat, which
// keeps all the content.
//
// A free voice call talks to the voice agent instead of the bot. The voice agent hands work over
// with its `voice_delegate` tool (Tools/hermes-bot-voice-delegate), which emits the `voice.delegate`
// desktop event carrying the cleaned-up request. This module:
//
//   1. owns the voice agent's own permanent Bot Chat (resume the canonical one, else create it as a
//      titled `desktop` session),
//      and rolls it over to a fresh one, seeded with the last turns, when the persona changed or it
//      grew past a cap (a session keeps the system prompt it was created with),
//   2. sends each utterance to that session (never to the bot),
//   3. turns `voice.delegate` into an ordinary USER message in the bot's Bot Chat (submitToBot, with
//      an optional context line and a short audience note) plus a voice turn (request = corrected
//      prompt, raw = what the person actually said) so the chat bubble toggles between the two,
//   4. relays the bot's reply while a call is open, delegated or not. It is spoken AS IT STREAMS
//      (sentence by sentence, through the call's reply streamer) while it stays speakable; under
//      `delivery: summarize` a reply that grows long or structured stops after its lead and the rest
//      is handed to the voice agent to summarise; under `speak_full` everything is spoken,
//   5. relays the voice agent's own speech to the call (`say`).
//
// What the voice agent is told, by construction: it is never woken for something the app already
// spoke. Hermes has no RPC that appends a message without running a turn, so context (the identity
// of the bot, a reply sent to speech, the continuity seed, a digest of what the bot did while no call
// was open) rides in front of the NEXT utterance as a bracketed context block: no extra model call.
// Nothing the voice agent says is ever published to the bot's chat. Pure over its dependencies, so
// it is tested without Electron.
//
// The pure helpers live in voice-agent-core.mjs (shared with box/call-hub) and are re-exported here, so
// every existing import of this module keeps working unchanged.
import { mapTranscriptRow, splitBotKey } from './runtime-core.mjs'
import { GREETING_KIND, RESUME_GREETING_KIND, guessFiller } from './voice-fillers.mjs'
import {
  VOICE_DELEGATE_EVENT,
  SHORT_REPLY_MAX,
  CANONICAL_TITLE,
  DEFAULT_SEED_TURNS,
  DEFAULT_GREETING_COOLDOWN_MS,
  contextMaxAgeFromEnv,
  retireVoiceChat,
  resetVoiceChat,
  FLOW_MAX_ROWS,
  DEFAULT_ROLLOVER_MESSAGES,
  STOP_GRACE_MS,
  MAX_NOTE,
  MAX_NOTES,
  speakableText,
  sanitizeDelegation,
  buildDelegatedText,
  isStructured,
  classifyReply,
  leadOf,
  buildResultPrompt,
  describeActivity,
  buildProgressPrompt,
  extractCorrection,
  contextBlock,
  personaVersionOf,
  sessionPersonaVersion,
  needsRollover,
  sessionBotMarker,
  botChatTip,
  reportedToolNames,
  DEFAULT_EXPECTED_VOICE_TOOLS,
  SEED_HEADER,
  TEXT_CHAT_HEADER,
  buildSeedLines,
  flowRowsFromHistory,
  buildDigestLines,
  buildRecentAskLines,
} from './voice-agent-core.mjs'

/** The most the voice agent is told about itself and its surface per call (the hub's surface note plus a ring's reason). */
// The phone surface note alone is about 650 characters; a ring's "why" and its briefing ride in the same line.
const IDENTITY_MAX = 2600

export * from './voice-agent-core.mjs'

/**
 * @param {object} deps
 * @param {Record<string, string>} deps.agents               bot key -> voice agent profile
 * @param {(gatewayId: string) => ({ request: (method: string, params: object, timeoutMs?: number) => Promise<any> } | null)} deps.clientForGateway
 * @param {(botKey: string, text: string) => Promise<{ ok: boolean, reason?: string }>} deps.submitToBot  an ordinary user message in the bot's Bot Chat
 * @param {(botKey: string, turns: object[]) => void} deps.publishTurns                                  voice turns for the chat bubbles
 * @param {(botKey: string, say: { id: string, text: string, final: boolean }) => void} deps.say         speech for the call
 * @param {(botKey: string, greeting: { id: string, kind: string, lang: string, text: string }) => Promise<boolean>} [deps.playGreeting]  plays the pre-recorded greeting clip; false when there is none (it is then not spoken live)
 * @param {number} [deps.greetingCooldownMs]  a FRESH call (nothing said before) starting this soon after the last one ended is not greeted again; a continued call always gets its resume line
 * @param {(botKey: string) => Array<{ role: string, text: string, at?: number }>} [deps.readBotTail]   the bot's chat rows (for the late-delivery digest)
 * @param {(botKey: string) => number} [deps.readBotHistoryStart]  ms when the bot's WHOLE served history begins (0 = unknown): after the voice chat was born means the bot chat was compacted since. Only a full history read may answer (the hub does); a partial window must not
 * @param {number} [deps.contextMaxAgeMs]  a voice chat is continued only when its last turn is this recent (default 20 min, env HERMES_VOICE_CONTEXT_MAX_AGE_MS)
 * @param {() => number} [deps.now]
 * @param {number} [deps.seedTurns]          turns carried into a rolled-over chat (default 6)
 * @param {number} [deps.rolloverMessages]   rows after which the chat starts over (default 150)
 * @param {string[]} [deps.expectedVoiceTools]  tools the voice profile has now (default `end_call`): a resumed session that reports its tools and lacks one is rolled over
 * @param {{ info?: Function, warn?: Function }} [deps.log]
 */
export function createVoiceAgent(deps) {
  const { agents, clientForGateway, submitToBot, publishTurns, say } = deps
  const { pickFiller, playFiller, playGreeting } = deps
  const now = deps.now ?? Date.now
  const greetingCooldownMs = Number.isFinite(deps.greetingCooldownMs) ? deps.greetingCooldownMs : DEFAULT_GREETING_COOLDOWN_MS
  const log = deps.log ?? {}
  const readBotTail = deps.readBotTail ?? (() => [])
  const seedTurns = Number.isFinite(deps.seedTurns) ? deps.seedTurns : DEFAULT_SEED_TURNS
  const rolloverMessages = Number.isFinite(deps.rolloverMessages) ? deps.rolloverMessages : DEFAULT_ROLLOVER_MESSAGES
  const expectedVoiceTools = Array.isArray(deps.expectedVoiceTools) ? deps.expectedVoiceTools : DEFAULT_EXPECTED_VOICE_TOOLS
  const contextMaxAgeMs = Number.isFinite(deps.contextMaxAgeMs) ? deps.contextMaxAgeMs : contextMaxAgeFromEnv()
  const callStartedAt = now()
  const setTimer =
    deps.setTimer ??
    ((fn, ms) => {
      const t = setTimeout(fn, ms)
      t.unref?.()
      return t
    })
  const clearTimer = deps.clearTimer ?? ((h) => clearTimeout(h))
  const progressFirstMs = Number.isFinite(deps.progressFirstMs) ? deps.progressFirstMs : 20_000
  const progressEveryMs = Number.isFinite(deps.progressEveryMs) ? deps.progressEveryMs : 35_000
  const progressMax = Number.isFinite(deps.progressMax) ? deps.progressMax : 4

  /** botKey -> { runtimeId, storedId, profile, gatewayId, prefix: { persona, lines } | null, heardAt } */
  const sessions = new Map()
  /** runtimeId -> botKey */
  const byRuntime = new Map()
  const opening = new Map()
  /** botKey -> { said } while a call utterance is in flight */
  const live = new Map()
  /** botKey -> the voice agent turn being spoken: { id, text, sawDelta } */
  const turns = new Map()
  /** botKeys whose current turn already handed work over: the rest of that turn is not spoken */
  const sealed = new Set()
  /** botKey -> delegations handed to the bot that have no reply yet: { prompt, delivery } */
  const pending = new Map()
  /** botKey -> the bot's turn being relayed: { id, text, sawDelta, mode, sayText, lead } */
  const botTurns = new Map()
  /** botKey -> a line about the bot, for the voice agent's next message */
  const identity = new Map()
  const identitySent = new Set()
  /** botKeys whose next message opens a call: it carries the digest of what the bot did meanwhile */
  const digestDue = new Set()
  /** excerpts of bot replies already relayed in this run (the digest does not repeat them) */
  const relayed = new Set()
  /** botKey -> context lines (replies sent to speech) for the voice agent's next message */
  const notes = new Map()
  /** botKey -> time before which a bot final is the interrupted turn's and is ignored */
  const ignoreFinalUntil = new Map()
  let turnCounter = 0
  let delegationCounter = 0
  let fillerCounter = 0
  /** the bot whose voice agent the current call opened (null once the call ends) */
  let callBot = null
  /** botKeys whose current call already got (or skipped) its greeting */
  const greeted = new Set()
  /** botKeys whose voice chat was started over for this call (compacted bot chat, expired continuity): the call is a fresh hello, never a resume */
  const startedFresh = new Set()
  /** botKeys whose voice chat was reset (`/voice-new`) during a call: it is forgotten once that call is over */
  const resetDuringCall = new Set()
  /** botKey -> when the last call ended (a call resumed within moments is not greeted again) */
  const lastCallEndedAt = new Map()
  /** botKeys whose current delegation already got its opening line from the tool's first sign */
  const fillerPlayed = new Set()
  let botTurnCounter = 0
  /** botKey -> { handle, count, startedAt } while a delegation has been running without a word */
  const progress = new Map()
  /** botKey -> the latest facts about the work in flight, from the bot session's own frames */
  const activity = new Map()
  /** botKeys whose person is speaking or whose voice is playing (the capsule says so) */
  const busy = new Set()
  /** botKey -> the call's read-only transcript rows (person / voice), bounded */
  const flows = new Map()
  let flowCounter = 0

  /** Add or update one transcript row and publish just that row. Empty text leaves no row. */
  function recordFlow(botKey, speaker, id, text, final) {
    const clean = speakableText(text).replace(/\s+/g, ' ').trim()
    if (!clean || clean.startsWith('[SILENT]')) return
    const list = flows.get(botKey) ?? []
    let row = list.find((r) => r.id === id)
    if (row) Object.assign(row, { text: clean, final })
    else {
      row = { id, speaker, text: clean, final, at: now() }
      list.push(row)
      if (list.length > FLOW_MAX_ROWS) list.splice(0, list.length - FLOW_MAX_ROWS)
    }
    flows.set(botKey, list)
    deps.publishFlow?.(botKey, [{ ...row }])
  }

  /** Everything the voice says goes to the call AND into the transcript. */
  const speak = (botKey, s) => {
    recordFlow(botKey, 'voice', s.id, s.text, s.final)
    say(botKey, s)
  }

  const profileFor = (botKey) => agents?.[botKey] ?? null

  async function openOnce(botKey, profile) {
    const gatewayId = splitBotKey(botKey).gatewayId
    const client = clientForGateway(gatewayId)
    if (!client) return { ok: false, reason: 'the gateway is not connected' }
    try {
      const list = await client.request('profiles.list', {}, 30000)
      const row = (Array.isArray(list?.profiles) ? list.profiles : []).find((p) => p?.name === profile)
      if (!row) return { ok: false, reason: `the voice agent profile "${profile}" does not exist on this gateway` }
      const declared = personaVersionOf(row.description)
      // the bot's chat tip now: it moves when that chat is compacted (a voice chat born before that holds stale context)
      const botTip = botChatTip((Array.isArray(list?.profiles) ? list.profiles : []).find((p) => p?.name === splitBotKey(botKey).id))
      let canonical = row?.canonical_session
      // a chat someone set aside (renamed old-...) is never resumed or seeded from, whatever points at it
      if (canonical && /^old-/i.test(String(canonical.title ?? canonical.root_title ?? ''))) canonical = null
      let result = null
      let seed = null
      let fresh = true
      let heardAt = 0
      if (canonical?.id) {
        result = await client.request('session.resume', { session_id: canonical.id, profile, source: 'desktop' }, 60000)
        const rows = Array.isArray(result?.messages) ? result.messages : []
        heardAt = rows.reduce((max, r, i) => Math.max(max, mapTranscriptRow(r, i).at || 0), 0)
        // what the call transcript view shows: the chat's history, whatever its age
        flows.set(botKey, flowRowsFromHistory(rows))
        // a voice chat idle past the window is not carried into this call: no resume, no seed
        const stale = contextMaxAgeMs > 0 && heardAt > 0 && now() - heardAt > contextMaxAgeMs
        const bornAt = rows.reduce((min, r, i) => {
          const at = mapTranscriptRow(r, i).at || 0
          return at > 0 && (min === 0 || at < min) ? at : min
        }, 0)
        const reason =
          needsRollover({
            declared,
            has: sessionPersonaVersion(rows),
            messageCount: canonical.message_count ?? rows.length,
            cap: rolloverMessages,
            reportedTools: reportedToolNames(result?.info),
            expectedTools: expectedVoiceTools,
            botTip,
            hasBot: sessionBotMarker(rows),
            botHeadAt: deps.readBotHistoryStart?.(botKey) ?? 0,
            voiceBornAt: bornAt,
          }) ?? (stale ? 'stale' : null)
        if (reason) {
          // an expired voice chat is not seeded; it and a compacted bot chat greet as a first hello, never "shall we continue"
          seed = stale ? [] : buildSeedLines(rows, seedTurns)
          if (stale || reason === 'compacted') startedFresh.add(botKey)
          // logged before the gateway is asked, so a refused retire still says why the chat had to start over
          log.info?.(`voice agent chat rolling over reason=${reason}`, { botKey, reason })
          // the old chat is retired (archived: it gives up the canonical title), a fresh one (new system prompt) takes it
          await retireVoiceChat({ client, sessionId: result?.session_id || canonical.id, profile, revision: result?.revision })
          result = null
          log.info?.(`voice agent chat rolled over reason=${reason} seeded=${seed.length}`, { botKey, reason, seeded: seed.length })
        } else fresh = false
      }
      if (!result) {
        result = await client.request('session.create', { profile, source: 'desktop', title: CANONICAL_TITLE }, 30000)
        // Legacy create queues the title until a turn; explicitly name the draft so it is discoverable now.
        if (result?.session_id && result.revision === undefined) {
          await client.request('session.title', { session_id: result.session_id, title: CANONICAL_TITLE }, 30000)
        }
      }
      const runtimeId = result?.session_id
      if (!runtimeId) return { ok: false, reason: 'the gateway returned no session' }
      const lines = seed && seed.length ? [SEED_HEADER, ...seed] : []
      sessions.set(botKey, {
        runtimeId,
        storedId: result?.stored_session_id ?? canonical?.id ?? '',
        profile,
        gatewayId,
        prefix: fresh ? { persona: declared, bot: botTip, lines } : null,
        heardAt,
      })
      byRuntime.set(runtimeId, botKey)
      digestDue.add(botKey)
      log.info?.('voice agent session ready', { botKey, profile, resumed: !fresh })
      return { ok: true, profile }
    } catch (err) {
      log.warn?.(`voice agent could not open its chat: ${err?.message ?? String(err)}`, { botKey, error: err?.message ?? String(err) })
      return { ok: false, reason: err?.message ?? String(err) }
    }
  }

  /**
   * Make sure the voice agent's Bot Chat is open. Resolves `{ ok, profile }` or `{ ok: false, reason }`.
   * `opts.identity` is the line about the bot this call speaks as (name, short persona).
   */
  async function available(botKey, opts = {}) {
    const profile = profileFor(botKey)
    if (!profile) return { ok: false, reason: 'no voice agent is configured for this bot' }
    if (typeof opts.identity === 'string' && opts.identity.trim()) identity.set(botKey, opts.identity.trim().slice(0, IDENTITY_MAX))
    // a voice chat this app kept open since an earlier call is only continued while that call ended recently
    if (sessions.has(botKey) && callBot !== botKey && (resetDuringCall.delete(botKey) || continuityExpired(botKey))) forgetSession(botKey)
    if (sessions.has(botKey)) {
      callBot = botKey
      return { ok: true, profile }
    }
    let flight = opening.get(botKey)
    if (!flight) {
      flight = openOnce(botKey, profile).finally(() => opening.delete(botKey))
      opening.set(botKey, flight)
    }
    const res = await flight
    if (res?.ok) callBot = botKey
    return res
  }

  /** The last call of this bot ended longer ago than the continuity window: its voice chat starts over on the next open. */
  const continuityExpired = (botKey) => {
    const endedAt = lastCallEndedAt.get(botKey)
    return contextMaxAgeMs > 0 && endedAt !== undefined && now() - endedAt > contextMaxAgeMs
  }

  /** Drop the in-memory handle of a bot's voice chat (the chat itself stays on the gateway); the next open decides what it becomes. */
  function forgetSession(botKey) {
    const session = sessions.get(botKey)
    if (session) byRuntime.delete(session.runtimeId)
    sessions.delete(botKey)
    digestDue.delete(botKey)
  }

  /**
   * `/voice-new`: set the bot's voice chat aside so the NEXT call (from this app or from the call hub: both open the voice
   * chat through the gateway's canonical `Bot Chat`) starts a new one with the normal greeting. A call in progress is not cut.
   */
  async function resetChat(botKey) {
    const profile = profileFor(botKey)
    const client = profile ? clientForGateway(splitBotKey(botKey).gatewayId) : null
    if (!profile) return { ok: false, reason: 'no voice agent is configured for this bot' }
    if (!client) return { ok: false, reason: 'the gateway is not connected' }
    const res = await resetVoiceChat({ client, profile, now })
    if (res.ok && callBot !== botKey) {
      forgetSession(botKey)
      flows.delete(botKey)
    } else if (res.ok && sessions.has(botKey)) resetDuringCall.add(botKey)
    return res
  }

  /** The call (opened through `available`, not yet ended) speaks for this bot: typed prompts join it. */
  const inCall = (botKey) => callBot === botKey && sessions.has(botKey)

  async function sendToVoice(botKey, text, extra = {}) {
    const session = sessions.get(botKey)
    const client = session ? clientForGateway(session.gatewayId) : null
    if (!session || !client) return { ok: false, reason: 'not attached' }
    try {
      await client.request('prompt.submit', { session_id: session.runtimeId, profile: session.profile, text, ...extra }, 30000)
      return { ok: true }
    } catch (err) {
      return { ok: false, reason: err?.message ?? String(err) }
    }
  }

  /** The context block that rides in front of the next utterance (marker, seed, identity, digest, spoken replies). */
  function takeContext(botKey) {
    const session = sessions.get(botKey)
    const lines = []
    if (identity.has(botKey) && !identitySent.has(botKey)) {
      lines.push(identity.get(botKey))
      identitySent.add(botKey)
    }
    let persona = null
    let bot = null
    if (session?.prefix) {
      persona = session.prefix.persona
      bot = session.prefix.bot ?? null
      lines.push(...session.prefix.lines)
      session.prefix = null
    }
    if (digestDue.delete(botKey) && session) {
      const rows = readBotTail(botKey)
      const background = [...buildRecentAskLines(rows), ...buildDigestLines(rows, session.heardAt, relayed)]
      if (background.length) lines.push(TEXT_CHAT_HEADER, ...background)
    }
    // "ee ne oldu": the answer comes from where the work really stands, not from a guess
    if ((pending.get(botKey)?.length ?? 0) > 0) {
      const where = describeActivity(activity.get(botKey))
      if (where) lines.push(`Where your work stands right now: ${where}.`)
    }
    lines.push(...(notes.get(botKey) ?? []))
    notes.delete(botKey)
    return contextBlock({ persona, bot, lines })
  }

  /** One thing the person said, to the voice agent. `said` is the raw transcript (without notes). */
  async function submit(botKey, text, said) {
    const ready = await available(botKey)
    if (!ready.ok) return ready
    const raw = typeof said === 'string' && said.trim() ? said.trim() : String(text ?? '').trim()
    // a question is waiting for an answer: what the person just said IS the answer (no new turn)
    recordFlow(botKey, 'person', `p${++flowCounter}`, raw, true)
    // a name the person corrects is kept for the call, so the same mishear is not acted on twice
    const correction = extractCorrection(raw)
    if (correction) {
      const note = correction.wrong
        ? `The person corrected a term: "${correction.wrong}" is wrong, they mean "${correction.right}". Use "${correction.right}" from now on, and drop anything you opened for the wrong one.`
        : `The person corrected a term: they mean "${correction.right}". Use it from now on, and drop anything you opened for the wrong one.`
      const list = notes.get(botKey) ?? []
      list.push(note)
      notes.set(botKey, list.slice(-MAX_NOTES))
    }
    const waiting = openClarify(botKey)
    if (waiting) {
      const q = waiting.questions.find((x) => !waiting.answered.has(x.qid))
      if (q) return answerClarify(botKey, waiting.requestId, q.qid, raw)
    }
    live.set(botKey, { said: raw })
    // a new utterance starts a clean turn: nothing of an interrupted one (sealed, half spoken) may linger
    sealed.delete(botKey)
    turns.delete(botKey)
    fillerPlayed.delete(botKey)
    return sendToVoice(botKey, `${takeContext(botKey)}${String(text ?? '')}`)
  }

  async function interrupt(botKey) {
    sealed.delete(botKey)
    turns.delete(botKey)
    await sendInterrupt(botKey)
  }

  async function sendInterrupt(botKey) {
    const session = sessions.get(botKey)
    const client = session ? clientForGateway(session.gatewayId) : null
    if (!session || !client) return
    try {
      await client.request('session.interrupt', { session_id: session.runtimeId, profile: session.profile }, 30000)
    } catch (err) {
      log.warn?.('voice agent interrupt failed', { botKey, error: err?.message ?? String(err) })
    }
  }

  function sayTurn(botKey, turn, final) {
    speak(botKey, { id: turn.id, text: speakableText(turn.text), final })
  }

  function startTurn(botKey) {
    turnCounter += 1
    const turn = { id: `vs${callStartedAt.toString(36)}${turnCounter}`, text: '', sawDelta: false }
    turns.set(botKey, turn)
    return turn
  }

  function clearProgress(botKey) {
    const p = progress.get(botKey)
    if (p?.handle) clearTimer(p.handle)
    progress.delete(botKey)
  }

  function scheduleProgress(botKey, ms) {
    const p = progress.get(botKey)
    if (p) p.handle = setTimer(() => void fireProgress(botKey), ms)
  }

  /** One status sentence while work runs: never over the person, never past the cap, gone with the result. */
  async function fireProgress(botKey) {
    const p = progress.get(botKey)
    if (!p) return
    p.handle = null
    const waiting = pending.get(botKey) ?? []
    if (waiting.length === 0 || !relayOpen(botKey)) {
      clearProgress(botKey)
      return
    }
    if (busy.has(botKey)) {
      scheduleProgress(botKey, 4000) // the person is talking or the voice is playing: look again soon, no update used
      return
    }
    p.count += 1
    const prompt = buildProgressPrompt({ request: waiting[0].prompt, seconds: (now() - p.startedAt) / 1000, activity: activity.get(botKey) })
    if (p.count < progressMax) scheduleProgress(botKey, progressEveryMs)
    else progress.delete(botKey)
    await sendToVoice(botKey, prompt, { queued: true })
  }

  function startProgress(botKey) {
    if (progress.has(botKey) || progressMax <= 0) return
    progress.set(botKey, { handle: null, count: 0, startedAt: now() })
    scheduleProgress(botKey, progressFirstMs)
  }

  /** The capsule says whether the person is speaking or the voice is playing. */
  function setBusy(botKey, isBusy) {
    if (isBusy) busy.add(botKey)
    else busy.delete(botKey)
  }

  /** Keep the freshest facts about the work in flight (subagent and tool frames of the bot's own session). */
  function noteActivity(botKey, type, payload) {
    if (!/^(subagent|tool)\./.test(String(type))) return
    const a = activity.get(botKey) ?? {}
    const pick = (...keys) => keys.map((k) => payload?.[k]).find((v) => typeof v === 'string' && v.trim())
    if (/^subagent\./.test(type)) {
      a.tool = pick('tool_name') ?? a.tool
      a.preview = pick('tool_preview') ?? a.preview
      if (Number.isFinite(payload?.tool_count)) a.count = payload.tool_count
      a.summary = pick('summary') ?? a.summary
      a.tail = pick('output_tail') ?? a.tail
    } else if (/^tool\.(start|progress|generating)$/.test(type)) {
      a.tool = pick('name', 'tool_name') ?? a.tool
      a.preview = pick('preview', 'context', 'summary') ?? a.preview
    }
    activity.set(botKey, a)
  }

  /** The opening line: picked for the kind and language, played by the app, never spoken by the model. */
  function playOpening(botKey, kind, lang) {
    try {
      const filler = pickFiller?.(kind, lang)
      if (filler) {
        const id = `vf${callStartedAt.toString(36)}${++fillerCounter}`
        recordFlow(botKey, 'voice', id, filler.text, true)
        playFiller?.(botKey, { id, ...filler })
      }
    } catch (err) {
      log.warn?.('opening line failed', { error: err?.message ?? String(err) })
    }
  }

  /** The language the call already speaks: the person's latest words in this chat, else Turkish. */
  function callLanguage(botKey) {
    const last = [...(flows.get(botKey) ?? [])].reverse().find((r) => r.speaker === 'person')
    return last ? guessFiller(last.text).lang : 'tr'
  }

  /**
   * Does this call CONTINUE an earlier conversation? Yes when the voice chat holds something the person said
   * and the latest of it is inside the context window (`contextMaxAgeMs`, 20 minutes by default): the same window
   * that decides whether a resumed chat is carried into the call or started fresh, so the greeting never
   * claims a continuation the voice agent itself does not have. A rollover that seeds the new chat with the
   * last turns is covered too (the rows are read before the old chat is set aside).
   */
  function callContinues(botKey) {
    if (startedFresh.has(botKey)) return false
    const said = (flows.get(botKey) ?? []).filter((r) => r.speaker === 'person')
    if (said.length === 0) return false
    const latest = said.reduce((max, r) => Math.max(max, r.at || 0), 0)
    // a history without times counts as continuing, as the open path does (it only treats a KNOWN old chat as stale)
    return !(contextMaxAgeMs > 0 && latest > 0 && now() - latest > contextMaxAgeMs)
  }

  /**
   * The instant greeting of a call: a pre-recorded line, no model turn and no live speech. It is a
   * call-bubble row only (like an opening line), never a chat row, a digest line or a seed turn.
   *
   * Two pools. A call that CONTINUES an earlier conversation (`callContinues`) gets a resume line
   * ("kaldığımız yerden devam edelim"), a fresh one gets the plain greeting ("merhaba"). The old rule skipped
   * every greeting within `greetingCooldownMs` (10 s) of the previous call, so a call picked up again right
   * after a hang-up was silent. Now: a continued call is ALWAYS given its resume line (that is exactly when
   * the person wants to hear "we are back"), and only a FRESH call that follows a call with nothing said in
   * it keeps the cooldown (a second "merhaba" to nobody would be noise). In both cases it is skipped when the
   * person already spoke first, when it already played in this call, and when the clip was never generated
   * (then it stays silent instead of paying for live speech). Resolves true when a greeting was played.
   */
  async function greet(botKey) {
    if (!pickFiller || !playGreeting) return false
    if (greeted.has(botKey) || live.has(botKey) || busy.has(botKey)) return false
    const continues = callContinues(botKey)
    const endedAt = lastCallEndedAt.get(botKey)
    if (!continues && endedAt !== undefined && now() - endedAt < greetingCooldownMs) return false
    greeted.add(botKey)
    const kind = continues ? RESUME_GREETING_KIND : GREETING_KIND
    try {
      const filler = pickFiller(kind, callLanguage(botKey))
      if (!filler || filler.kind !== kind) return false
      const id = `vg${callStartedAt.toString(36)}${++fillerCounter}`
      if (!(await playGreeting(botKey, { id, ...filler }))) return false
      recordFlow(botKey, 'voice', id, filler.text, true)
      return true
    } catch (err) {
      log.warn?.('greeting failed', { error: err?.message ?? String(err) })
      return false
    }
  }

  async function delegate(botKey, { prompt, delivery, context, kind, lang }) {
    // the first thing heard: a pre-recorded opening line (unless the first sign of the tool already played one)
    if (!fillerPlayed.delete(botKey)) playOpening(botKey, kind, lang)
    delegationCounter += 1
    const request = live.get(botKey)
    publishTurns(botKey, [
      {
        id: `vd${callStartedAt.toString(36)}${delegationCounter}`,
        speaker: 'user',
        raw: request?.said || prompt,
        request: prompt,
        final: true,
        at: now(),
        engine: 'free',
      },
    ])
    const entry = { prompt, delivery }
    const list = pending.get(botKey) ?? []
    list.push(entry)
    pending.set(botKey, list)
    startProgress(botKey)
    const res = await submitToBot(botKey, buildDelegatedText({ prompt, context, said: request?.said }))
    if (!res?.ok) {
      pending.set(botKey, (pending.get(botKey) ?? []).filter((p) => p !== entry))
      if (!(pending.get(botKey) ?? []).length) clearProgress(botKey)
      await sendToVoice(botKey, buildResultPrompt({ request: prompt, failure: res?.reason ?? 'unknown error' }), { queued: true })
    }
  }

  // --- the bot's reply, relayed to the call as it streams ----------------------

  const relayOpen = (botKey) => live.has(botKey) && sessions.has(botKey) && now() >= (ignoreFinalUntil.get(botKey) ?? 0)
  const deliveryOf = (botKey) => pending.get(botKey)?.[0]?.delivery ?? 'summarize'

  function startBotTurn(botKey) {
    botTurnCounter += 1
    const bt = { id: `vr${callStartedAt.toString(36)}${botTurnCounter}`, text: '', sawDelta: false, mode: 'speak', sayText: '', lead: '' }
    botTurns.set(botKey, bt)
    return bt
  }

  /** Under `summarize`: stop reading after the lead once the reply is long or structured. */
  function evaluateStream(botKey, bt) {
    const toomuch = deliveryOf(botKey) !== 'speak_full' && (bt.text.trim().length > SHORT_REPLY_MAX || isStructured(bt.text))
    if (!toomuch) {
      bt.sayText = bt.text
      speak(botKey, { id: bt.id, text: bt.text, final: false })
      return
    }
    bt.mode = 'handoff'
    bt.lead = leadOf(bt.sayText)
    speak(botKey, { id: bt.id, text: bt.lead, final: true })
  }

  function onBotDelta(botKey, chunk) {
    if (!chunk) return
    let bt = botTurns.get(botKey) ?? startBotTurn(botKey)
    if (!relayOpen(botKey)) {
      bt.mode = 'dropped'
      return
    }
    if (bt.mode === 'dropped') return
    bt.text += chunk
    bt.sawDelta = true
    if (bt.mode === 'speak') evaluateStream(botKey, bt)
  }

  function onBotTool(botKey) {
    const bt = botTurns.get(botKey)
    // the text before a tool call is a finished segment: give the call a sentence boundary to act on
    if (!bt || bt.mode !== 'speak' || !bt.text || /\s$/.test(bt.text) || !relayOpen(botKey)) return
    bt.text += '\n'
    evaluateStream(botKey, bt)
  }

  const noteSpoken = (botKey, text) => {
    const list = notes.get(botKey) ?? []
    list.push(`You said this aloud as your own answer (the person may have stopped you early; a later note says how far they heard): "${text.slice(0, MAX_NOTE)}"`)
    notes.set(botKey, list.slice(-MAX_NOTES))
    relayed.add(text.replace(/\s+/g, ' ').trim().slice(0, 200))
  }

  /**
   * The bot finished a turn. While a call is open its reply is relayed, delegated or not. What was
   * streamed has been spoken already; this closes it, or hands the long or structured rest to the
   * voice agent to summarise.
   */
  async function onBotTurnComplete(botKey, text) {
    clearProgress(botKey)
    activity.delete(botKey)
    const bt = botTurns.get(botKey) ?? null
    botTurns.delete(botKey)
    const waiting = pending.get(botKey) ?? []
    if (!live.has(botKey) || !sessions.has(botKey)) {
      pending.delete(botKey)
      return
    }
    if (now() < (ignoreFinalUntil.get(botKey) ?? 0) || bt?.mode === 'dropped') {
      pending.delete(botKey)
      return
    }
    pending.delete(botKey)
    const request = waiting.length === 0 ? undefined : waiting.length === 1 ? waiting[0].prompt : waiting.map((w) => w.prompt).join(' / ')
    const delivery = waiting[0]?.delivery ?? 'summarize'
    // the complete event carries only the LAST segment of a turn; the deltas hold the whole of it
    const full = bt?.sawDelta ? bt.text : String(text ?? '')
    if (bt?.mode === 'handoff') {
      relayed.add(full.replace(/\s+/g, ' ').trim().slice(0, 200))
      // only what was NOT read out goes on; when the lead covered everything there is nothing to hand over
      const lead = bt.lead.trim()
      const rest = lead && full.startsWith(bt.lead) ? full.slice(bt.lead.length).trim() : full.trim()
      if (lead && !rest) return
      await sendToVoice(botKey, buildResultPrompt({ request, reply: rest, heard: lead }), { queued: true })
      return
    }
    const kind = delivery === 'speak_full' ? (full.trim() ? 'verbatim' : 'empty') : classifyReply(full)
    if (kind === 'verbatim') {
      const id = bt?.id ?? startBotTurn(botKey).id
      botTurns.delete(botKey)
      speak(botKey, { id, text: full, final: true })
      noteSpoken(botKey, full.trim())
      return
    }
    if (kind === 'empty' && request === undefined) return
    await sendToVoice(botKey, buildResultPrompt({ request, reply: kind === 'empty' ? '' : full }), { queued: true })
  }

  /** One event of the bot's own session (main routes them here while a call may be open). */
  function onBotEvent(botKey, params) {
    const payload = params?.payload && typeof params.payload === 'object' ? params.payload : {}
    if (pending.get(botKey)?.length) noteActivity(botKey, params?.type, payload)
    switch (params?.type) {
      case 'message.start':
        startBotTurn(botKey)
        return undefined
      case 'message.delta':
        onBotDelta(botKey, typeof payload.text === 'string' ? payload.text : '')
        return undefined
      case 'tool.generating':
      case 'tool.start':
        onBotTool(botKey)
        return undefined
      case 'message.complete':
        return onBotTurnComplete(botKey, typeof payload.text === 'string' ? payload.text : '')
      default:
        return undefined
    }
  }

  // --- clarify: a question of the voice agent, spoken AND shown as a transient card ------------

  /** requestId -> { botKey, requestId, questions, answered: Set<qid> } */
  const clarifies = new Map()
  let clarifyCounter = 0

  function openClarify(botKey) {
    for (const c of clarifies.values()) if (c.botKey === botKey) return c
    return null
  }

  function askNext(c) {
    const q = c.questions.find((x) => !c.answered.has(x.qid))
    if (!q) return
    clarifyCounter += 1
    const options = q.choices?.length ? ` ${q.choices.join(', ')}` : ''
    speak(c.botKey, { id: `vc${callStartedAt.toString(36)}${clarifyCounter}`, text: `${q.question}${options}`, final: true })
  }

  function closeClarify(c) {
    clarifies.delete(c.requestId)
    deps.hideClarify?.(c.botKey, c.requestId)
  }

  /**
   * A clarify request of a voice session: spoken and shown as a card in the voice bubble. Returns true
   * when it is the voice agent's (the caller then keeps it OUT of any bot's chat).
   */
  function onClarifyRequest({ requestId, sessionId, questions }) {
    const botKey = byRuntime.get(sessionId)
    if (!botKey || !Array.isArray(questions) || questions.length === 0) return false
    const c = { botKey, requestId: String(requestId), questions, answered: new Set() }
    clarifies.set(c.requestId, c)
    deps.showClarify?.(botKey, { requestId: c.requestId, questions })
    askNext(c)
    return true
  }

  /** An answer, by click or by voice: resolves one question on the voice session (`clarify.lock`). */
  async function answerClarify(botKey, requestId, qid, answer) {
    const c = clarifies.get(String(requestId))
    const session = sessions.get(botKey)
    const client = session ? clientForGateway(session.gatewayId) : null
    if (!c || c.botKey !== botKey || !client) return { ok: false, reason: 'that question is no longer open' }
    try {
      await client.request('clarify.lock', { request_id: c.requestId, question_id: String(qid), answer }, 30000)
    } catch (err) {
      return { ok: false, reason: err?.message ?? String(err) }
    }
    c.answered.add(String(qid))
    if (c.questions.every((x) => c.answered.has(x.qid))) closeClarify(c)
    else askNext(c)
    return { ok: true }
  }

  /** The question was withdrawn (timeout, interrupt): the card goes. */
  function cancelClarify(requestId) {
    const c = clarifies.get(String(requestId))
    if (c) closeClarify(c)
  }

  /** The person pressed Stop: the bot's work was interrupted, so its pending answer is dropped. */
  function cancelPending(botKey) {
    pending.delete(botKey)
    clearProgress(botKey)
    activity.delete(botKey)
    const bt = botTurns.get(botKey)
    if (bt) bt.mode = 'dropped'
    ignoreFinalUntil.set(botKey, now() + STOP_GRACE_MS)
  }

  /** The call ended: nothing pending may leak into the next one. The voice agent's chat itself stays. */
  function endCall(botKey) {
    const keys = botKey === undefined ? [...new Set([...live.keys(), ...pending.keys(), ...turns.keys(), ...notes.keys(), ...identitySent, ...sessions.keys()])] : [botKey]
    for (const key of keys) {
      const session = sessions.get(key)
      if (callBot === key) callBot = null
      if (session && live.has(key)) session.heardAt = now()
      if (greeted.delete(key) || session) lastCallEndedAt.set(key, now())
      startedFresh.delete(key)
      live.delete(key)
      pending.delete(key)
      clearProgress(key)
      activity.delete(key)
      busy.delete(key)
      turns.delete(key)
      botTurns.delete(key)
      sealed.delete(key)
      notes.delete(key)
      identitySent.delete(key)
      ignoreFinalUntil.delete(key)
      for (const c of [...clarifies.values()]) if (c.botKey === key) closeClarify(c)
      if (session) digestDue.add(key)
    }
  }

  /** The call's read-only transcript (history plus what is said now), opening the voice chat if needed. */
  async function flow(botKey) {
    const ready = await available(botKey)
    if (!ready.ok) return ready
    return { ok: true, rows: (flows.get(botKey) ?? []).map((r) => ({ ...r })) }
  }

  /** The voice profile of a bot whose voice agent chat is open (null before / without one). */
  const activeProfile = (botKey) => sessions.get(botKey)?.profile ?? null

  /** A gateway reconnected: its runtime session ids are stale, resume again on the next call. */
  function reset(gatewayId) {
    for (const [botKey, session] of [...sessions]) {
      if (session.gatewayId !== gatewayId) continue
      byRuntime.delete(session.runtimeId)
      sessions.delete(botKey)
      endCall(botKey)
      digestDue.delete(botKey)
    }
  }

  /** The bot a voice agent runtime session belongs to (null for any other session). */
  const ownerOf = (sessionId) => byRuntime.get(sessionId) ?? null

  /** The voice session's chat stream is the call itself; its app events (layout, preview, panes) are not. */
  const isCallStream = (type) =>
    /^(message|tool|reasoning|thinking|subagent)\./.test(String(type)) || type === 'status.update' || type === VOICE_DELEGATE_EVENT

  /**
   * One gateway event. Returns true when it belongs to the voice agent's call stream (and so was
   * consumed). Events that drive the app (layout.apply, preview.open, pane.reveal, notices) return
   * false: the voice agent runs the Hermes app itself, so they must reach it, attributed via `ownerOf`.
   */
  function handleEvent(params) {
    const botKey = byRuntime.get(params?.session_id)
    if (!botKey) return false
    if (!isCallStream(params?.type)) return false
    const payload = params?.payload && typeof params.payload === 'object' ? params.payload : {}
    switch (params.type) {
      case 'message.start':
        startTurn(botKey)
        break
      case 'message.delta': {
        if (!live.has(botKey) || sealed.has(botKey)) break
        const chunk = typeof payload.text === 'string' ? payload.text : ''
        if (!chunk) break
        const turn = turns.get(botKey) ?? startTurn(botKey)
        turn.text += chunk
        turn.sawDelta = true
        sayTurn(botKey, turn, false)
        break
      }
      case 'message.complete': {
        const wasSealed = sealed.delete(botKey)
        if (!live.has(botKey)) {
          turns.delete(botKey)
          break
        }
        const turn = turns.get(botKey) ?? startTurn(botKey)
        // The complete event carries only the LAST segment of a turn; the deltas already hold the whole of it.
        if (!wasSealed && !turn.sawDelta && typeof payload.text === 'string') turn.text = payload.text
        sayTurn(botKey, turn, true)
        turns.delete(botKey)
        break
      }
      case 'tool.generating':
      case 'tool.start': {
        // The text before a tool call is a finished segment: "Tamam, bakiyorum." has no whitespace
        // after its full stop, so without a break it would wait for the end of the whole turn.
        // The first sign of voice_delegate also starts the opening line, when the person's words say
        // what kind it is (the model's own kind arrives with the finished call, half a second later).
        if (payload?.name === 'voice_delegate' && live.has(botKey) && !fillerPlayed.has(botKey)) {
          const guess = guessFiller(live.get(botKey).said)
          if (guess.kind) {
            fillerPlayed.add(botKey)
            playOpening(botKey, guess.kind, guess.lang)
          }
        }
        const turn = turns.get(botKey)
        if (!live.has(botKey) || sealed.has(botKey) || !turn || !turn.text || /\s$/.test(turn.text)) break
        turn.text += '\n'
        sayTurn(botKey, turn, false)
        break
      }
      case VOICE_DELEGATE_EVENT: {
        const delegation = sanitizeDelegation(payload)
        if (!delegation || !live.has(botKey)) {
          if (delegation) log.info?.('voice agent delegation ignored: no call utterance in flight', { botKey })
          break
        }
        // The acknowledgement already spoken was the answer: whatever the model adds after the tool is dropped.
        sealed.add(botKey)
        void delegate(botKey, delegation)
        // ... and the turn is ended right here: no continuation call is made, so no text about the
        // hand-off is ever generated or stored in the voice chat (where it would teach the model)
        void sendInterrupt(botKey)
        break
      }
      default:
        break
    }
    return true
  }

  return {
    profileFor,
    activeProfile,
    available,
    resetChat,
    inCall,
    flow,
    setBusy,
    submit,
    greet,
    interrupt,
    handleEvent,
    ownerOf,
    onBotEvent,
    onBotTurnComplete,
    cancelPending,
    onClarifyRequest,
    answerClarify,
    cancelClarify,
    endCall,
    reset,
  }
}
