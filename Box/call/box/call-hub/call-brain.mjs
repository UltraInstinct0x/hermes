// box/call-hub/call-brain.mjs: the server-side brain of ONE call. It is electron/voice-agent.mjs (the
// same createVoiceAgent, not a copy) wired to the hub instead of to Electron main:
//
//   - the voice agent's own Bot Chat is opened and driven through the hub's gateway link,
//   - `voice.delegate` becomes an ordinary user message in the bot's Bot Chat, EXACTLY ONCE
//     (delegation-ledger.mjs claims it before the agent sees it),
//   - the bot's reply is relayed to speech as it streams (the agent's relay logic, unchanged),
//   - everything the agent publishes (call transcript rows, spoken text, delegation turns, clarify
//     cards) leaves through `sinks`, so the hub can fan it out to every participant.
//
// Nothing here knows about sockets of clients or about audio.
import { mapTranscript, splitBotKey } from '../../electron/runtime-core.mjs'
import { normalizeClarifyQuestions } from '../../electron/requests.mjs'
import { VOICE_DELEGATE_EVENT, createVoiceAgent } from '../../electron/voice-agent.mjs'
import { GREETING_KIND, RESUME_GREETING_KIND } from '../../electron/voice-fillers.mjs'

/** What the voice agent is told about where it is: the phone has no panels and no browser. Always the first thing in the identity. */
export const PHONE_SURFACE_NOTE =
  "This call is on the owner's phone. There are no panels or browser here: use show_on_screen (markdown, a link or an image) to put something on the phone screen and say so, never claim to open or close panels. When he says goodbye ('hoşça kal', 'görüşürüz', 'bye') or asks you to hang up, say one short goodbye AND call end_call in that same turn: a goodbye alone leaves the call open. Never hang up because he is quiet: say one short line and call go_standby. end_call, go_standby and show_on_screen are not in your direct tool list: find them with tool_search; never ask voice_delegate to end the call."

/** The error a desktop-only tool request (panels, preview, tour, terminal) gets on a phone call. Shown to the model as the tool result. */
export const PHONE_SURFACE_ERROR =
  "This call is on the owner's phone, which has no panels or browser, so nothing was opened, driven or read. Use show_on_screen (markdown, a link or an image) to put something on the phone screen and tell the owner what you showed. Do not retry this tool."

/** The desktop-only server requests the voice session's tools raise (tui_gateway/server.py: _app_action_request, _preview_action_request, tour, terminal.read, window.read). */
const DESKTOP_ONLY_REQUESTS = new Set(['app.action', 'preview.read', 'preview.act', 'tour', 'terminal.read', 'window.read'])

/** Two fillers closer than this are one too many. */
export const FILLER_GAP_MS = 8000

/**
 * @param {object} o
 * @param {string} o.botKey                       `gatewayId::profileId`
 * @param {string} o.voiceProfile                 the voice agent's Hermes profile (for example `hermesvoice`)
 * @param {{ request: Function }} o.gateway       the gateway JSON-RPC client (vendor/hermes-shared JsonRpcGatewayClient or a fake)
 * @param {object} o.ledger                       delegation-ledger
 * @param {object} o.sinks                        { say, flow, turns, clarify, clarifyDone, claimed }
 * @param {string} [o.identity]                   one line about the bot, for the voice agent's first message
 * @param {object} [o.greeting]                  { picker: createFillerPicker(...) }: the desktop's greeting pools; without it `greet()` plays nothing
 * @param {string} [o.opener]                    S27: a ring's first line ("why I called"); spoken by `greet()` instead of a pool line, once
 * @param {string} [o.source]                     the `source` sent on session.resume/create (default `desktop`: what voice_delegate needs, UNVERIFIED for other values)
 */
export function createCallBrain({ botKey, voiceProfile, gateway, ledger, sinks, identity, opener = null, source = 'desktop', greeting = null, now = Date.now, setTimer, clearTimer, log = {}, agentOptions = {} }) {
  const { gatewayId, id: botProfile } = splitBotKey(botKey)
  const captured = { voiceRuntimeId: null, voiceStoredId: null }
  let botRuntimeId = null
  let botStoredId = null
  let botRows = []
  let ended = false

  // The agent opens the voice chat itself; this thin client remembers the ids it was handed.
  const spyingClient = {
    async request(method, params, timeoutMs) {
      const result = await gateway.request(method, params, timeoutMs)
      if ((method === 'session.resume' || method === 'session.create') && params?.profile === voiceProfile && result?.session_id) {
        captured.voiceRuntimeId = result.session_id
        captured.voiceStoredId = result.stored_session_id ?? params?.session_id ?? null
      }
      return result
    },
  }

  async function attachBot() {
    if (botRuntimeId) return { ok: true }
    try {
      const list = await gateway.request('profiles.list', {}, 30000)
      const row = (Array.isArray(list?.profiles) ? list.profiles : []).find((p) => p?.name === botProfile)
      const canonical = row?.canonical_session
      // never invent the bot's chat: the desktop owns creating it
      if (!canonical?.id) return { ok: false, reason: 'the bot has no chat yet' }
      // lazy + no inline images: a cold resume of a long Bot Chat (4783 rows, 2026-11-27) took 48 s and the ring timed out
      // at the BFF; lazy builds the agent on the first delegation instead, images come back as "[image]" (3 s measured)
      const result = await gateway.request('session.resume', { session_id: canonical.id, profile: botProfile, source, lazy: true, inline_images: false }, 60000)
      if (!result?.session_id) return { ok: false, reason: 'the gateway returned no session for the bot' }
      botRuntimeId = result.session_id
      botStoredId = result.stored_session_id ?? canonical.id
      botRows = mapTranscript(result.messages)
      return { ok: true }
    } catch (err) {
      return { ok: false, reason: err?.message ?? String(err) }
    }
  }

  /** An ordinary user message in the bot's Bot Chat (the same submit the composer uses). */
  async function submitToBot(_key, text) {
    if (typeof text !== 'string' || !text.trim()) return { ok: false, reason: 'empty prompt' }
    const attached = await attachBot()
    if (!attached.ok) return attached
    try {
      await gateway.request('prompt.submit', { session_id: botRuntimeId, profile: botProfile, text }, 30000)
      return { ok: true }
    } catch (err) {
      return { ok: false, reason: err?.message ?? String(err) }
    }
  }

  // The greeting line: a ring's opener when there is one (it says why the bot called), else the desktop's pools.
  const openerText = typeof opener === 'string' && opener.trim() ? opener.trim() : null
  const pickPool = greeting?.picker ? (kind, lang) => greeting.picker.pick(kind, lang) : null
  // only the greeting kinds become the opener: every other line (delegation openings) stays the pool's
  const isGreetingKind = (kind) => kind === GREETING_KIND || kind === RESUME_GREETING_KIND
  const pickGreeting = openerText ? (kind, lang) => (isGreetingKind(kind) ? { kind, lang, text: openerText, key: 'ring-opener' } : (pickPool?.(kind, lang) ?? null)) : pickPool

  // A delegation filler is for silence only: not when the voice agent already spoke this turn, never two within FILLER_GAP_MS.
  let spokeThisTurn = false
  let lastFillerAt = -Infinity
  const pickFiller = pickGreeting
    ? (kind, lang) => {
        if (isGreetingKind(kind)) return pickGreeting(kind, lang)
        if (spokeThisTurn || now() - lastFillerAt < FILLER_GAP_MS) return null
        const line = pickGreeting(kind, lang)
        if (line) lastFillerAt = now()
        return line
      }
    : null
  const fullIdentity = [PHONE_SURFACE_NOTE, typeof identity === 'string' ? identity.trim() : ''].filter(Boolean).join(' ')

  const agent = createVoiceAgent({
    agents: { [botKey]: voiceProfile },
    clientForGateway: (id) => (id === gatewayId ? spyingClient : null),
    submitToBot,
    publishTurns: (_key, turns) => sinks.turns?.(turns),
    say: (_key, s) => {
      if (typeof s?.text === 'string' && s.text.trim()) spokeThisTurn = true
      sinks.say?.(s)
    },
    publishFlow: (_key, rows) => sinks.flow?.(rows),
    showClarify: (_key, card) => sinks.clarify?.(card),
    hideClarify: (_key, requestId) => sinks.clarifyDone?.(requestId),
    readBotTail: () => botRows,
    // the bot chat was read whole (session.resume): where its served history begins says whether it was compacted since the voice chat was born
    readBotHistoryStart: () => botRows.reduce((min, r) => (r.at > 0 && (min === 0 || r.at < min) ? r.at : min), 0),
    // the desktop's own greet(): same pools, same resume rule, same language guess. Here the line is
    // synthesized by the gateway TTS (the box keeps no pre-recorded clips) and handed to the hub as one reply.
    ...(pickFiller ? { pickFiller, playFiller: (_key, f) => sinks.filler?.(f), playGreeting: async (_key, g) => (await sinks.greeting?.(g)) === true } : {}),
    now,
    ...(setTimer ? { setTimer } : {}),
    ...(clearTimer ? { clearTimer } : {}),
    log,
    ...agentOptions,
  })

  return {
    botKey,
    voiceProfile,

    /** Open the voice agent's chat (and the bot's, best effort). `{ ok, reason? }` plus the stored session ids. */
    async open() {
      // the bot's chat first (best effort): the voice chat open reads it to tell whether it was compacted since
      const bot = await attachBot()
      if (!bot.ok) log.warn?.('call brain: bot chat not attached at open', { botKey, reason: bot.reason })
      const res = await agent.available(botKey, { identity: fullIdentity })
      if (!res.ok) return res
      return { ok: true, voiceSessionId: captured.voiceStoredId, botSessionId: botStoredId }
    },

    /** One thing the person said (or typed) during the call. `said` is the raw transcript. */
    submit: (text, said) => {
      spokeThisTurn = false
      return agent.submit(botKey, text, said)
    },
    interrupt: () => agent.interrupt(botKey),
    cancelPending: () => agent.cancelPending(botKey),
    answerClarify: (requestId, qid, answer) => agent.answerClarify(botKey, requestId, qid, answer),
    /** The call-start greeting, exactly the desktop's `greet`. True when one was handed to speech. Never throws. */
    greet: () => agent.greet(botKey),
    flow: () => agent.flow(botKey),
    setBusy: (busy) => agent.setBusy(botKey, busy),

    /**
     * One gateway event. True when it belonged to this call's voice session (consumed). A
     * `voice.delegate` is claimed in the ledger first: a duplicate never reaches the agent.
     */
    handleEvent(params) {
      if (ended) return false
      if (params?.type === 'request.cancel' && params?.payload?.id !== undefined) agent.cancelClarify(String(params.payload.id))
      if (params?.type === VOICE_DELEGATE_EVENT && agent.ownerOf(params.session_id) === botKey) {
        if (!ledger.claim(params)) {
          log.info?.('call brain: duplicate voice.delegate dropped', { botKey })
          return true
        }
        sinks.claimed?.({ session_id: params.session_id, seq: typeof params.seq === 'number' ? params.seq : null })
      }
      if (agent.handleEvent(params)) return true
      if (botRuntimeId && params?.session_id === botRuntimeId) {
        void Promise.resolve()
          .then(() => agent.onBotEvent(botKey, params))
          .catch((err) => log.warn?.('call brain: relaying a bot event failed', { botKey, error: err?.message ?? String(err) }))
        return true
      }
      return false
    },

    /** A `clarify` server request of the voice session. True when it is this call's (the hub then keeps it away from every other handler). */
    onClarifyRequest(request) {
      if (ended || request?.method !== 'clarify') return false
      return agent.onClarifyRequest({
        requestId: request.id,
        sessionId: request.params?.session_id,
        questions: normalizeClarifyQuestions(request.params?.questions),
      })
    },

    /**
     * A desktop-only server request (app.action, preview.read/act, tour, terminal.read, window.read) of this call's voice
     * session. Nobody on a phone can answer it, so it is answered AT ONCE with a clear error result instead of waiting out
     * the gateway's deadline (or, worse, a fake success). The answer is the tool result: `{ success:false, ok:false, error,
     * detail }` as a JSON string under `value`, the same envelope the desktop's own app.action answer uses.
     */
    onDesktopRequest(request) {
      if (ended || !DESKTOP_ONLY_REQUESTS.has(request?.method)) return false
      if (agent.ownerOf(request.params?.session_id) !== botKey) return false
      const value = JSON.stringify({ success: false, ok: false, action: '', error: PHONE_SURFACE_ERROR, detail: PHONE_SURFACE_ERROR })
      try {
        request.respond?.({ value })
      } catch (err) {
        log.warn?.('call brain: answering a desktop-only request failed', { botKey, error: err?.message ?? String(err) })
      }
      return true
    },

    /** The gateway link was lost: its runtime sessions are gone. */
    gatewayLost() {
      agent.reset(gatewayId)
    },

    end() {
      if (ended) return
      ended = true
      agent.endCall(botKey)
    },

    get ids() {
      return { voiceRuntimeId: captured.voiceRuntimeId, botRuntimeId }
    },
  }
}
