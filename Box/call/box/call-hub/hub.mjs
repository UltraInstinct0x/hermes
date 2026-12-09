// box/call-hub/hub.mjs: the call registry and orchestrator (S19). It owns every call, who drives it
// (owner and owner_epoch), the participants, the fan-out of events, persistence, and the wiring from a
// call to its brain (voice agent) and its audio. It speaks to clients only through `connection` objects:
//
//   { id, clientId, kind, label, sendJson(obj), sendBinary(buf), bufferedAmount, close(code, reason) }
//
// so it is tested with fakes and the WebSocket server is a thin shell around it. Time and timers are
// injected for the same reason.
import crypto from 'node:crypto'

import { splitBotKey } from '../../electron/runtime-core.mjs'
import { createCallAudio } from './call-audio.mjs'
import { createCallStats, describeStats } from './call-stats.mjs'
import {
  addParticipant,
  callRecord,
  callSummary,
  checkEpoch,
  createCall,
  isFinal,
  removeParticipant,
  setOwner,
  transition,
} from './call-machine.mjs'
import { createDelegationLedger } from './delegation-ledger.mjs'
import { DISPLAY_MAX_ITEMS, encodeDown, errorFrame, decodeUp } from './protocol.mjs'

export const DEFAULT_LIMITS = Object.freeze({
  maxCalls: 4,
  maxParticipants: 8,
  maxConnections: 16,
  /** a client whose socket holds more than this unsent is a slow consumer and is dropped */
  maxBufferedJson: 2 * 1024 * 1024,
  /** PCM down is dropped (not queued) for a client above this */
  maxBufferedAudio: 1024 * 1024,
  ringEvents: 500,
  replayDefault: 100,
})

/** The bot's own hang-up (end_call) lets its goodbye finish: it looks back this far for speech that just started, waits up to this long. */
const GOODBYE_LOOKBACK_MS = 5000
const HANGUP_FIRST_LOOK_MS = 700
const HANGUP_TAIL_MS = 400
const HANGUP_MAX_WAIT_MS = 12_000

/** S27: how long a ring waits for the owner by default, and the bounds a caller may ask for. */
export const RING_DEFAULT_MS = 90_000
export const RING_MIN_MS = 10_000
export const RING_MAX_MS = 90_000
/** What the bot was told about why it rang (rides once in the voice agent's next context block). */
export function ringIdentity(reasonContext, briefingContext) {
  const base = 'You called the owner yourself; this call was not started by them.'
  const why = typeof reasonContext === 'string' ? reasonContext.trim() : ''
  const brief = typeof briefingContext === 'string' ? briefingContext.trim() : ''
  const head = why ? `${base} Why you called: ${why}` : base
  // The findings the routine gathered before it rang. The chat message of that routine lands after the call opens,
  // so this block is the only way the voice agent knows them. Told in its own words, never read out word for word.
  return brief ? `${head} What you owe him once he answers, in your own words and never word for word: ${brief}` : head
}

/** Words that wake a call out of standby besides the bot's own id: matched as whole folded tokens of what the owner said. */
export const FIXED_WAKE_WORDS = Object.freeze(['hermes', 'hey hermes'])
const TURKISH_FOLD = { ç: 'c', ğ: 'g', ı: 'i', ö: 'o', ş: 's', ü: 'u' }

/** Lowercase, Turkish letters to ASCII, then only letters and digits: the tokens of a phrase ('Hermes Bot' -> ['hermes','bot']). */
export function foldTokens(text) {
  return String(text ?? '')
    .replace(/İ/g, 'i')
    .toLowerCase()
    .replace(/[çğıöşü]/g, (c) => TURKISH_FOLD[c])
    .split(/[^a-z0-9]+/)
    .filter(Boolean)
}

/** `HERMES_BOT_WAKE_WORDS`: a comma list of extra wake words. */
export function parseWakeWords(raw) {
  return String(raw ?? '').split(',').map((w) => w.trim()).filter(Boolean)
}

/** Wake word patterns (arrays of tokens): each phrase as its tokens AND folded into one token ('Hermes Bot' -> hermes bot, hermesbot). */
export function wakePatterns(phrases) {
  const seen = new Set()
  const out = []
  for (const phrase of phrases) {
    const tokens = foldTokens(phrase)
    for (const pattern of tokens.length > 1 ? [tokens, [tokens.join('')]] : [tokens]) {
      const key = pattern.join(' ')
      if (pattern.length && !seen.has(key)) {
        seen.add(key)
        out.push(pattern)
      }
    }
  }
  return out
}

/** True when the transcript holds one of the patterns as consecutive whole tokens ('hermesten' is not 'hermes'). */
export function hasWakeWord(text, patterns) {
  const tokens = foldTokens(text)
  return patterns.some((p) => tokens.some((_, i) => p.every((w, j) => tokens[i + j] === w)))
}

const REPLAYABLE = new Set(['call.transcript', 'call.delegation', 'call.clarify', 'call.clarify.done', 'call.handover', 'call.display', 'call.display.clear', 'call.standby'])
const defaultTimers = {
  setTimer: (fn, ms) => {
    const t = setTimeout(fn, ms)
    t.unref?.()
    return t
  },
  clearTimer: (h) => clearTimeout(h),
}

/**
 * @param {object} o
 * @param {object} o.store                       store.mjs
 * @param {(args: object) => object} o.brainFactory   ({ call, voiceProfile, ledger, sinks }) => brain (call-brain shape)
 * @param {(kind: string, profile: string) => Promise<object>} o.connectAudio   gateway audio socket factory
 * @param {Record<string, string>} o.voiceAgents bot key -> voice profile (parseVoiceAgents)
 * @param {string} o.gatewayId                   the one gateway this hub fronts (the gateway part of every bot key)
 */
export function createCallHub({
  store,
  brainFactory,
  connectAudio,
  voiceAgents,
  gatewayId,
  now = Date.now,
  setTimer = defaultTimers.setTimer,
  clearTimer = defaultTimers.clearTimer,
  makeId = () => crypto.randomUUID(),
  log = () => {},
  limits = {},
  ownerGraceMs = 15_000,
  idleEndMs = 5 * 60_000,
  /** an ownerless call nobody else is attached to ends after this (a crashed or abandoned phone) */
  ownerlessEndMs = 60_000,
  maxCallMs = 4 * 3_600_000,
  handoverTimeoutMs = 30_000,
  audioLimits = {},
  greeting = true,
  greetingDelayMs = 500,
  onCallState = null,
  /** extra wake words for standby (HERMES_BOT_WAKE_WORDS), besides the bot's id and FIXED_WAKE_WORDS */
  wakeWords = [],
}) {
  const lim = { ...DEFAULT_LIMITS, ...limits }
  /** connection id -> connection */
  const connections = new Map()
  /** client id -> its current connection */
  const byClient = new Map()
  /** call id -> context */
  const calls = new Map()
  /** bot key -> call id (live calls only) */
  const activeByBot = new Map()
  /** connection id -> call id the connection takes part in */
  const connCall = new Map()
  /** connection id -> { at, n } rate-limited error frames */
  const errorGate = new Map()
  const timers = { setTimer, clearTimer }
  /** the stats of the last few ended calls, newest last (for /call/health once the call is gone) */
  const recent = []
  /** binary frames from a connection that is in no call */
  let orphanFrames = 0
  /** S27: ring outcomes since the hub started (counts only, never an opener or a reason) */
  const rings = { created: 0, answered: 0, no_answer: 0, declined: 0, busy: 0, failed: 0 }

  // ---------------------------------------------------------------- sending

  function send(conn, frame) {
    if (conn.bufferedAmount > lim.maxBufferedJson) {
      log(`slow consumer dropped client=${conn.clientId}`)
      conn.close(1013, 'slow consumer')
      return
    }
    try {
      conn.sendJson(frame)
    } catch (err) {
      log(`send failed client=${conn.clientId}: ${err?.message ?? err}`)
    }
  }

  /** An error frame, at most one per second per connection and code (a noisy client must not flood itself). */
  function sendError(conn, code, extra = {}) {
    const gateKey = `${conn.id}:${code}`
    const last = errorGate.get(gateKey)
    if (last && now() - last < 1000 && extra.always !== true) return
    errorGate.set(gateKey, now())
    const { always, ...rest } = extra
    void always
    send(conn, errorFrame(code, rest))
  }

  const participantsOf = (ctx) => [...ctx.call.participants.keys()].map((id) => byClient.get(id)).filter(Boolean)

  const youFor = (ctx, conn) => {
    const p = ctx.call.participants.get(conn.clientId)
    return { role: p?.role ?? null, owner_epoch: ctx.call.owner_epoch }
  }

  function persistCall(ctx) {
    try {
      store.saveCall(callRecord(ctx.call))
    } catch (err) {
      log(`error internal: call record not saved: ${err?.message ?? err}`)
    }
  }

  /**
   * One call event: numbered, remembered (ring plus store) unless `persist: false`, sent to the call's
   * participants unless `fanout: false`; call STATE goes to every connection through `emitState`.
   */
  function emit(ctx, type, payload = {}, { persist = true, fanout = true } = {}) {
    const call = ctx.call
    const ev = { type, call_id: call.call_id, at: now(), ...payload }
    if (persist) {
      call.seq += 1
      ev.seq = call.seq
      ctx.ring.push(ev)
      if (ctx.ring.length > lim.ringEvents) ctx.ring.splice(0, ctx.ring.length - lim.ringEvents)
      try {
        store.appendEvent(call.call_id, ev)
      } catch (err) {
        log(`error internal: call event not stored: ${err?.message ?? err}`)
      }
    }
    if (!fanout) return ev
    for (const conn of participantsOf(ctx)) send(conn, ev)
    return ev
  }

  /** The state of a call, to every connected client (summary only: no text of what was said). */
  function emitState(ctx) {
    persistCall(ctx)
    const summary = callSummary(ctx.call)
    for (const conn of connections.values()) send(conn, { type: 'call.state', call: summary, you: youFor(ctx, conn) })
    try {
      onCallState?.(summary)
    } catch (err) {
      log(`call state observer failed: ${err?.message ?? err}`)
    }
    ctx.call.last_activity_at = now()
    try {
      store.appendEvent(ctx.call.call_id, { type: 'call.state', call_id: ctx.call.call_id, at: now(), seq: ++ctx.call.seq, state: ctx.call.state, owner_client_id: ctx.call.owner_client_id, owner_epoch: ctx.call.owner_epoch })
    } catch (err) {
      log(`error internal: call event not stored: ${err?.message ?? err}`)
    }
  }

  // ---------------------------------------------------------------- timers

  const clearCallTimer = (ctx, name) => {
    if (ctx.timers[name] !== undefined) {
      clearTimer(ctx.timers[name])
      delete ctx.timers[name]
    }
  }
  const setCallTimer = (ctx, name, ms, fn) => {
    clearCallTimer(ctx, name)
    ctx.timers[name] = setTimer(() => {
      delete ctx.timers[name]
      fn()
    }, ms)
  }

  /** Armed whenever nobody is driving the call: a call nobody picks up ends itself. */
  function armIdle(ctx) {
    // a ring nobody answered yet is governed by its own ring timer (S27)
    if (ctx.ringing) return clearCallTimer(ctx, 'idle')
    if (ctx.call.owner_client_id) return clearCallTimer(ctx, 'idle')
    // somebody else still attached (a desktop listening in) may pick the call up: they get the long wait
    const othersAttached = [...ctx.call.participants.values()].some((p) => p.connected)
    return setCallTimer(ctx, 'idle', othersAttached ? idleEndMs : ownerlessEndMs, () => endCall(ctx, othersAttached ? 'idle_timeout' : 'ownerless_timeout'))
  }

  // ---------------------------------------------------------------- lifecycle

  function leaveCurrent(conn) {
    const id = connCall.get(conn.id)
    if (!id) return
    connCall.delete(conn.id)
    const ctx = calls.get(id)
    if (ctx && !isFinal(ctx.call)) leaveCall(ctx, conn.clientId, 'left')
  }

  function leaveCall(ctx, clientId, why) {
    const call = ctx.call
    const wasOwner = call.owner_client_id === clientId
    if (!removeParticipant(call, clientId)) return
    const conn = byClient.get(clientId)
    if (conn && connCall.get(conn.id) === call.call_id) connCall.delete(conn.id)
    emit(ctx, 'call.participant', { client_id: clientId, change: why }, { fanout: false })
    if (wasOwner) {
      // a lost owner (not one that left on purpose) gets the call back at once when the same device connects again
      ctx.lastOwnerId = why === 'owner_lost' ? clientId : null
      if (why === 'owner_lost') ctx.stats.data.owner.lost += 1
      ctx.audio?.reset()
      armIdle(ctx)
    }
    emitState(ctx)
  }

  /** Close a call for good. Idempotent. */
  function endCall(ctx, reason, finalState = 'ended') {
    const call = ctx.call
    if (isFinal(call)) return
    if (ctx.ringing) {
      ctx.ringing = false
      if (reason === 'no_answer' || reason === 'declined') rings[reason] += 1
      log(`ring ended call=${call.call_id} outcome=${reason}`)
    }
    transition(call, finalState, reason, now())
    for (const name of Object.keys(ctx.timers)) clearCallTimer(ctx, name)
    try {
      ctx.brain?.end()
    } catch (err) {
      log(`call brain end failed: ${err?.message ?? err}`)
    }
    ctx.audio?.close()
    const finalStats = ctx.stats.snapshot()
    recent.push({ call_id: call.call_id, ended_at: now(), reason, stats: finalStats })
    if (recent.length > 5) recent.shift()
    log(`call stats id=${call.call_id} reason=${reason} ${describeStats(finalStats)}`)
    emit(ctx, 'call.stats', { stats: finalStats }, { fanout: false })
    emit(ctx, 'call.ended', { reason })
    emitState(ctx)
    activeByBot.delete(call.bot_key)
    for (const [connId, callId] of connCall) if (callId === call.call_id) connCall.delete(connId)
    calls.delete(call.call_id)
    call.participants.clear()
    log(`call ended id=${call.call_id} reason=${reason}`)
  }

  function sinksFor(ctx) {
    const owner = () => {
      const id = ctx.call.owner_client_id
      const conn = id ? byClient.get(id) : null
      const p = id ? ctx.call.participants.get(id) : null
      return conn && p?.connected ? conn : null
    }
    const setBusy = () => ctx.brain?.setBusy?.(ctx.speaking || ctx.playing > 0)
    return {
      brain: {
        say: (s) => ctx.audio?.say(s),
        flow: (rows) => {
          for (const row of rows) {
            emit(ctx, 'call.transcript', { row_id: row.id, speaker: row.speaker, text: row.text, final: row.final, row_at: row.at }, { persist: row.final })
          }
        },
        turns: (turns) => emit(ctx, 'call.delegation', { turns }),
        clarify: (card) => emit(ctx, 'call.clarify', { request_id: card.requestId, questions: card.questions }),
        clarifyDone: (requestId) => emit(ctx, 'call.clarify.done', { request_id: requestId }),
        claimed: (info) => emit(ctx, 'call.delegation.claimed', info, { fanout: false }),
        // one delegation filler ("bir bakayım") while the work is handed over: the same TTS path as the greeting, no stats
        filler: (f) => {
          try {
            if (!ctx.audio || !owner() || ctx.standby) return false
            ctx.audio.speak(f.text)
            return true
          } catch (err) {
            log(`filler failed call=${ctx.call.call_id}: ${err?.message ?? err}`)
            return false
          }
        },
        // the call-start greeting as ONE reply: the TTS pipeline numbers it, tts.start/chunks/end reach the owner only
        greeting: (g) => {
          try {
            if (!ctx.audio || !owner() || ctx.standby) return false
            ctx.greetingQueuedAt = now()
            ctx.audio.speak(g.text, 'greeting')
            ctx.stats.data.greeting.played += 1
            return true
          } catch (err) {
            ctx.stats.data.greeting.failed += 1
            log(`greeting failed call=${ctx.call.call_id}: ${err?.message ?? err}`)
            return false
          }
        },
      },
      audio: {
        partial: (text) => {
          if (ctx.standby) return
          ctx.stats.data.stt.partials += 1
          emit(ctx, 'call.transcript', { row_id: 'partial', speaker: 'person', text, final: false }, { persist: false })
        },
        sttOpened: () => {
          ctx.stats.data.stt.opened += 1
          if (ctx.stats.data.stt.opened === 1) log(`stt socket opened call=${ctx.call.call_id}`)
        },
        autoEos: () => {
          ctx.stats.data.eos.auto += 1
          log(`audio auto-eos call=${ctx.call.call_id}: no frames for a while and no audio.eos from the client`)
        },
        final: ({ text, raw, audio, index }) => {
          ctx.stats.data.stt.finals += 1
          // the partial slot is cleared by the person's final row the agent publishes; an empty final just clears it
          if (!text.trim()) {
            const heard = audio ?? {}
            ctx.stats.emptyFinal(heard.durationMs ?? 0)
            // counts and times only, never words: how long the audio was and when it started and ended
            log(
              `stt empty final call=${ctx.call.call_id} utt=${index ?? '?'} audio_ms=${heard.durationMs ?? 0} frames=${heard.frames ?? 0} ` +
                `first_frame_at=${heard.firstFrameAt ?? '-'} eos_at=${heard.eosAt ?? '-'} final_at=${now()}`,
            )
            return emit(ctx, 'call.transcript', { row_id: 'partial', speaker: 'person', text: '', final: true }, { persist: false })
          }
          if (ctx.standby && !wakesFromStandby(ctx, text)) {
            ctx.standbyDropped = (ctx.standbyDropped ?? 0) + 1
            return undefined
          }
          void submitUtterance(ctx, text, raw ?? text)
          return undefined
        },
        sttError: (reason) => {
          ctx.stats.data.stt.errors += 1
          log(`stt failed call=${ctx.call.call_id}: ${reason}`)
          emit(ctx, 'call.transcript', { row_id: 'partial', speaker: 'person', text: '', final: true }, { persist: false })
          const conn = owner()
          if (conn) sendError(conn, 'unavailable', { callId: ctx.call.call_id, always: true })
        },
        speaking: (on) => {
          ctx.speaking = on
          setBusy()
        },
        ttsStart: ({ replyId, sampleRate, text, tag }) => {
          ctx.stats.data.tts.started += 1
          ctx.lastTtsAt = now()
          ctx.playRate = sampleRate > 0 ? sampleRate : ctx.playRate
          ctx.playing += 1
          ctx.ttsReplies ??= new Map()
          ctx.ttsReplies.set(replyId, { tag: tag ?? 'reply', startedAt: now(), firstChunkSeen: false })
          setBusy()
          const conn = owner()
          if (conn) send(conn, { type: 'tts.start', call_id: ctx.call.call_id, reply_id: replyId, sample_rate: sampleRate, text })
        },
        ttsChunk: (replyId, pcm) => {
          const conn = owner()
          if (!conn || conn.bufferedAmount > lim.maxBufferedAudio) return
          try {
            conn.sendBinary(encodeDown(replyId, pcm))
            ctx.stats.data.tts.chunks += 1
            ctx.stats.data.tts.bytes += pcm.length
            noteFirstChunk(ctx, replyId)
            // when the phone will have played everything sent so far (PCM16 mono): the bot's own hang-up waits for it
            const at = now()
            ctx.lastTtsAt = at
            ctx.playUntil = Math.max(ctx.playUntil ?? 0, at) + (pcm.length / 2 / (ctx.playRate || 24_000)) * 1000
          } catch (err) {
            log(`pcm send failed client=${conn.clientId}: ${err?.message ?? err}`)
          }
        },
        ttsEnd: ({ replyId }) => {
          ctx.stats.data.tts.ended += 1
          ctx.ttsReplies?.delete(replyId)
          ctx.playing = Math.max(0, ctx.playing - 1)
          setBusy()
          const conn = owner()
          if (conn) send(conn, { type: 'tts.end', call_id: ctx.call.call_id, reply_id: replyId })
        },
        ttsError: ({ replyId, reason }) => {
          ctx.stats.data.tts.failed += 1
          ctx.ttsReplies?.delete(replyId)
          ctx.playing = Math.max(0, ctx.playing - 1)
          setBusy()
          log(`tts failed call=${ctx.call.call_id}: ${reason}`)
          const conn = owner()
          if (conn) send(conn, { type: 'tts.end', call_id: ctx.call.call_id, reply_id: replyId, failed: true })
        },
      },
    }
  }

  /**
   * The first PCM chunk of one reply (or of the greeting) left for the phone: one journal line with the time since
   * the gateway's TTS started, and the call stats stamp (epoch ms). Times only, never the text.
   */
  function noteFirstChunk(ctx, replyId) {
    const reply = ctx.ttsReplies?.get(replyId)
    if (!reply || reply.firstChunkSeen) return
    reply.firstChunkSeen = true
    const at = now()
    ctx.stats.ttsChunk(at, reply.tag === 'greeting')
    const queued = reply.tag === 'greeting' && ctx.greetingQueuedAt ? ` since_queued_ms=${at - ctx.greetingQueuedAt}` : ''
    log(`tts first chunk call=${ctx.call.call_id} kind=${reply.tag} reply=${replyId} after_ms=${at - reply.startedAt}${queued} at=${at}`)
  }

  // ---------------------------------------------------------------- standby

  /** The bot's own id (folded) plus the fixed and configured words. */
  const wakePatternsFor = (ctx) => wakePatterns([splitBotKey(ctx.call.bot_key).id, ...FIXED_WAKE_WORDS, ...wakeWords])

  /**
   * A final transcript heard in standby: a wake word turns standby off (true, the utterance is then submitted as usual).
   * Not while the bot itself is still speaking: its own line ("say my name to continue") must not wake it through the mic.
   */
  function wakesFromStandby(ctx, text) {
    if (ctx.playing > 0 || (ctx.playUntil ?? 0) > now()) return false
    if (!hasWakeWord(text, wakePatternsFor(ctx))) return false
    setStandby(ctx, false)
    return true
  }

  /** Standby on or off for a call; idempotent. Never ends the call. Logs the call id and the flag only. */
  function setStandby(ctx, on) {
    if (isFinal(ctx.call) || (ctx.standby === true) === on) return
    ctx.standby = on
    ctx.audio?.setMuted(on)
    emit(ctx, 'call.standby', { on })
    log(`standby ${on ? 'on' : 'off'} call=${ctx.call.call_id}${on ? '' : ` dropped=${ctx.standbyDropped ?? 0}`}`)
    if (!on) ctx.standbyDropped = 0
  }

  /** The bot goes to standby (or back): `{ ok: true, call_id }` or `{ ok: false, code: 'not_found' }` without a live call. */
  function standby({ botKey, on = true }) {
    const id = botKey ? activeByBot.get(botKey) : undefined
    const ctx = id ? calls.get(id) : undefined
    if (!ctx || isFinal(ctx.call)) return { ok: false, code: 'not_found' }
    setStandby(ctx, on === true)
    return { ok: true, call_id: id }
  }

  async function submitUtterance(ctx, text, said) {
    if (isFinal(ctx.call) || !ctx.brain) return { ok: false, reason: 'no call' }
    ctx.call.last_activity_at = now()
    ctx.stats.data.turns.submitted += 1
    try {
      const res = await ctx.brain.submit(text, said)
      if (!res?.ok) ctx.stats.data.turns.notAccepted += 1
      if (!res?.ok) log(`utterance not accepted call=${ctx.call.call_id}: ${res?.reason ?? 'unknown'}`)
      return res
    } catch (err) {
      log(`error internal: utterance failed: ${err?.message ?? err}`)
      return { ok: false, reason: 'failed' }
    }
  }

  // ---------------------------------------------------------------- greeting

  /** Has the person said (or started saying) anything on this call? Then a greeting would talk over them. */
  const personSpoke = (ctx) => ctx.speaking || ctx.audio?.hasUtterance === true || ctx.stats.data.turns.submitted > 0

  /**
   * The call-start greeting, ONCE per call: it is scheduled when the call becomes active (never on rejoin,
   * takeover or a second client) and runs the voice agent's own `greet` after `greetingDelayMs`, so a person
   * who speaks first is not talked over. Nothing here can fail the call.
   */
  function scheduleGreeting(ctx) {
    // a ring's opener is why the bot called: it is spoken even when the pool greeting is switched off (S27)
    if ((!greeting && !ctx.opener) || ctx.greetingScheduled || ctx.call.engine !== 'free' || !ctx.brain?.greet) return
    ctx.greetingScheduled = true
    const epoch = ctx.call.owner_epoch
    setCallTimer(ctx, 'greeting', greetingDelayMs, () => void runGreeting(ctx, epoch))
  }

  async function runGreeting(ctx, epoch) {
    const g = ctx.stats.data.greeting
    try {
      const attached = ctx.call.owner_client_id && ctx.call.participants.get(ctx.call.owner_client_id)?.connected
      if (isFinal(ctx.call) || ctx.call.state !== 'active' || !attached || ctx.call.owner_epoch !== epoch || personSpoke(ctx)) {
        g.skipped += 1
        return
      }
      if (!(await ctx.brain.greet())) {
        if (g.failed === 0) g.skipped += 1
      }
    } catch (err) {
      g.failed += 1
      log(`greeting failed call=${ctx.call.call_id}: ${err?.message ?? err}`)
    }
  }

  // ---------------------------------------------------------------- client verbs

  async function startCall(conn, msg) {
    const { bot_key: botKey } = msg
    const engine = msg.engine ?? 'free'
    if (splitBotKey(botKey).gatewayId !== gatewayId) return sendError(conn, 'unavailable', { id: msg.id, detail: 'wrong gateway', always: true })
    const voiceProfile = engine === 'free' ? voiceAgents?.[botKey] : (voiceAgents?.[botKey] ?? null)
    if (engine === 'free' && !voiceProfile) return sendError(conn, 'unavailable', { id: msg.id, detail: 'no voice agent for this bot', always: true })
    const existing = activeByBot.get(botKey)
    if (existing) return sendError(conn, 'call_exists', { id: msg.id, callId: existing, always: true })
    const profileBusy = engine === 'free' && [...calls.values()].some((c) => c.call.engine === 'free' && c.call.voice_profile === voiceProfile)
    if (calls.size >= lim.maxCalls || profileBusy) return sendError(conn, 'limit_reached', { id: msg.id, always: true })

    leaveCurrent(conn)
    const call = createCall({ callId: makeId(), botKey, engine, voiceProfile, now: now() })
    const ctx = { call, brain: null, audio: null, ring: [], timers: {}, speaking: false, playing: 0, lastOwnerId: null, stats: createCallStats() }
    calls.set(call.call_id, ctx)
    activeByBot.set(botKey, call.call_id)
    addParticipant(call, conn, now())
    setOwner(call, conn.clientId)
    connCall.set(conn.id, call.call_id)
    emit(ctx, 'call.started', { bot_key: botKey, engine, client_id: conn.clientId }, { fanout: false })
    emitState(ctx)
    setCallTimer(ctx, 'max', maxCallMs, () => endCall(ctx, 'max_duration'))

    if (engine === 'free') {
      const opened = await openFreeCall(ctx, { identity: typeof msg.identity === 'string' ? msg.identity.slice(0, 400) : undefined })
      if (opened === 'gone') return undefined // ended while the voice chat was opening
      if (opened !== 'ok') {
        sendError(conn, opened, { id: msg.id, callId: call.call_id, always: true })
        return undefined
      }
    }
    transition(call, 'active', null, now())
    armIdle(ctx)
    emitState(ctx)
    send(conn, { type: 'call.started', id: msg.id, call_id: call.call_id, owner_epoch: call.owner_epoch, call: callSummary(call) })
    scheduleGreeting(ctx)
    return undefined
  }

  /**
   * Audio and brain of a free call: the voice chat is opened before anybody speaks. Returns `ok`, `gone` (the call
   * ended while it was opening), or the error code the caller reports (`unavailable`, `internal`); on an error
   * the call has been ended `open_failed`.
   */
  async function openFreeCall(ctx, { identity, opener } = {}) {
    const { call } = ctx
    const sinks = sinksFor(ctx)
    ctx.audio = createCallAudio({ connect: connectAudio, profile: call.voice_profile, sinks: sinks.audio, limits: audioLimits, now, timers })
    try {
      ctx.brain = brainFactory({ call, botKey: call.bot_key, voiceProfile: call.voice_profile, ledger: createDelegationLedger({ now }), sinks: sinks.brain, identity, opener })
      const res = await ctx.brain.open()
      if (isFinal(call)) return 'gone'
      if (!res?.ok) {
        log(`call failed to open id=${call.call_id}: ${res?.reason ?? 'unknown'}`)
        endCall(ctx, 'open_failed', 'failed')
        return 'unavailable'
      }
      call.voice_session_id = res.voiceSessionId ?? null
      call.bot_session_id = res.botSessionId ?? null
      return 'ok'
    } catch (err) {
      log(`error internal: call open threw: ${err?.message ?? err}`)
      endCall(ctx, 'open_failed', 'failed')
      return 'internal'
    }
  }

  /**
   * S27: the box rings the owner. A free call with NO owner and `origin: "ring"` is created and its voice chat
   * opened, so an answer is instant; nobody answering within `ringMs` ends it `no_answer`, `ring.decline` ends
   * it `declined`, and the first `call.take` makes that device the owner (epoch 1) and speaks `opener` once.
   * `reasonContext` rides in the voice agent's next context block. Neither text is ever logged.
   * Resolves `{ ok: true, call_id, expires_at }` or `{ ok: false, code }` (`call_exists`: the owner is already
   * in a call with this bot, so nothing must ring).
   */
  async function ring({ botKey, opener, reasonContext, briefingContext, ringMs = RING_DEFAULT_MS }) {
    const waitMs = Math.min(RING_MAX_MS, Math.max(RING_MIN_MS, Number.isFinite(ringMs) ? ringMs : RING_DEFAULT_MS))
    const refuse = (code, why) => {
      if (code === 'call_exists') rings.busy += 1
      else rings.failed += 1
      log(`ring refused bot=${botKey} reason=${why}`)
      return { ok: false, code }
    }
    if (splitBotKey(botKey).gatewayId !== gatewayId) return refuse('unavailable', 'wrong gateway')
    const voiceProfile = voiceAgents?.[botKey]
    if (!voiceProfile) return refuse('unavailable', 'no voice agent for this bot')
    if (activeByBot.has(botKey)) return refuse('call_exists', 'call_exists')
    const profileBusy = [...calls.values()].some((c) => c.call.engine === 'free' && c.call.voice_profile === voiceProfile)
    if (calls.size >= lim.maxCalls || profileBusy) return refuse('limit_reached', 'limit_reached')

    const call = createCall({ callId: makeId(), botKey, engine: 'free', voiceProfile, now: now(), origin: 'ring' })
    const ctx = { call, brain: null, audio: null, ring: [], timers: {}, speaking: false, playing: 0, lastOwnerId: null, stats: createCallStats(), ringing: true, opener }
    calls.set(call.call_id, ctx)
    activeByBot.set(botKey, call.call_id)
    emit(ctx, 'call.started', { bot_key: botKey, engine: 'free', origin: 'ring' }, { fanout: false })
    emitState(ctx)
    setCallTimer(ctx, 'max', maxCallMs, () => endCall(ctx, 'max_duration'))
    const opened = await openFreeCall(ctx, { identity: ringIdentity(reasonContext, briefingContext), opener })
    if (opened !== 'ok') return refuse('unavailable', opened === 'gone' ? 'ended while opening' : 'open failed')
    transition(call, 'active', null, now())
    const expiresAt = now() + waitMs
    setCallTimer(ctx, 'ring', waitMs, () => endCall(ctx, 'no_answer'))
    emitState(ctx)
    rings.created += 1
    log(`ring created call=${call.call_id} bot=${botKey} ring_ms=${waitMs}`)
    return { ok: true, call_id: call.call_id, expires_at: expiresAt }
  }

  /**
   * S27: the bot hangs up. Ends the live call of `botKey` (or the one with `callId`, which must belong to that bot
   * when both are given) with reason `ended_by_bot`. Resolves `{ ok: true, call_id }` or `{ ok: false, code: 'not_found' }`.
   */
  function endBotCall({ botKey, callId, reason, graceful = false } = {}) {
    const id = callId ?? (botKey ? activeByBot.get(botKey) : undefined)
    const ctx = id ? calls.get(id) : undefined
    if (!ctx || isFinal(ctx.call) || (botKey && ctx.call.bot_key !== botKey)) return { ok: false, code: 'not_found' }
    // the only other reasons a caller may give: the owner took (or declined) the ring on another surface
    const why = reason === 'answered_elsewhere' || reason === 'declined' ? reason : 'ended_by_bot'
    if (graceful && why === 'ended_by_bot' && speechIsPending(ctx)) {
      endAfterSpeech(ctx, why)
      return { ok: true, call_id: id, ending: 'after_speech' }
    }
    endCall(ctx, why)
    return { ok: true, call_id: id }
  }

  /** The bot is speaking, or its last words are still playing on the phone, or it spoke a moment ago (a goodbye may be about to start). */
  function speechIsPending(ctx) {
    return ctx.playing > 0 || ctx.speaking || (ctx.playUntil ?? 0) > now() || now() - (ctx.lastTtsAt ?? -Infinity) < GOODBYE_LOOKBACK_MS
  }

  /** A hang-up by the bot waits for its own last words (synthesis, then what the phone still has to play), at most HANGUP_MAX_WAIT_MS. */
  function endAfterSpeech(ctx, reason) {
    const startedAt = now()
    const check = () => {
      if (isFinal(ctx.call)) return
      const synthesizing = ctx.playing > 0 || ctx.speaking
      const remaining = Math.max(0, (ctx.playUntil ?? 0) - now())
      if ((!synthesizing && remaining === 0) || now() - startedAt >= HANGUP_MAX_WAIT_MS) return endCall(ctx, reason)
      setCallTimer(ctx, 'hangup', synthesizing ? 150 : Math.min(remaining + HANGUP_TAIL_MS, 500), check)
    }
    // a short first look: the goodbye the bot just wrote may not have started synthesizing yet
    setCallTimer(ctx, 'hangup', HANGUP_FIRST_LOOK_MS, check)
    log(`hang-up deferred until the bot has finished speaking call=${ctx.call.call_id}`)
  }

  /**
   * The bot puts one item on the call screen, or clears it (`op: 'show' | 'clear'`). The item must already be
   * validated (protocol `validateDisplayItem`). At most DISPLAY_MAX_ITEMS stay per call (oldest dropped); the call's
   * end drops them with the call. Logs the call id, kind and sizes only, never the title, body or URL.
   * Returns `{ ok: true, call_id }` or `{ ok: false, code: 'not_found' }`.
   */
  function display({ botKey, op, item }) {
    const id = botKey ? activeByBot.get(botKey) : undefined
    const ctx = id ? calls.get(id) : undefined
    if (!ctx || isFinal(ctx.call)) return { ok: false, code: 'not_found' }
    if (op === 'clear') {
      ctx.display = []
      emit(ctx, 'call.display.clear')
      log(`display cleared call=${id}`)
      return { ok: true, call_id: id }
    }
    const ev = emit(ctx, 'call.display', { item })
    ctx.display = [...(ctx.display ?? []).filter((e) => e.item.id !== item.id), ev].slice(-DISPLAY_MAX_ITEMS)
    log(`display shown call=${id} kind=${item.kind} title_len=${item.title.length} size=${(item.body ?? item.url).length} items=${ctx.display.length}`)
    return { ok: true, call_id: id }
  }

  /** The current screen items as standalone `call.display` frames (oldest first) for a connection that joined or took the call: clients that only read transcript rows from `call.joined.events` still get them. */
  function sendScreen(ctx, conn) {
    for (const ev of ctx.display ?? []) send(conn, ev)
    // the current standby state follows the screen (only while on: a call starts awake)
    if (ctx.standby) send(conn, { type: 'call.standby', call_id: ctx.call.call_id, on: true, at: now() })
  }

  /** Events a joining client missed (or the latest few), oldest first. */
  function replayFor(ctx, since) {
    const wanted = (ev) => REPLAYABLE.has(ev.type)
    if (since === undefined) {
      // a long call can push the screen's items out of the latest window: the kept items always come back
      const latest = ctx.ring.filter(wanted).slice(-lim.replayDefault)
      const missing = (ctx.display ?? []).filter((ev) => !latest.includes(ev))
      return missing.length ? [...missing, ...latest].sort((a, b) => a.seq - b.seq) : latest
    }
    const first = ctx.ring[0]?.seq ?? Infinity
    const source = since + 1 >= first ? ctx.ring : store.readEvents(ctx.call.call_id, { since })
    return source.filter((ev) => ev.seq > since && wanted(ev)).slice(-lim.ringEvents)
  }

  function joinCall(conn, msg) {
    const ctx = calls.get(msg.call_id)
    if (!ctx || isFinal(ctx.call)) return sendError(conn, 'not_found', { id: msg.id, callId: msg.call_id, always: true })
    const already = ctx.call.participants.has(conn.clientId)
    if (!already && ctx.call.participants.size >= lim.maxParticipants) return sendError(conn, 'limit_reached', { id: msg.id, always: true })
    if (connCall.get(conn.id) !== msg.call_id) leaveCurrent(conn)
    const p = addParticipant(ctx.call, conn, now())
    connCall.set(conn.id, msg.call_id)
    const resumed = p.role === 'owner'
    armIdle(ctx) // re-armed with the right wait whether somebody owns the call or not
    emit(ctx, 'call.participant', { client_id: conn.clientId, change: resumed ? 'resumed' : 'joined' }, { fanout: false })
    emitState(ctx)
    send(conn, { type: 'call.joined', id: msg.id, call_id: msg.call_id, you: youFor(ctx, conn), resumed, events: replayFor(ctx, msg.since) })
    sendScreen(ctx, conn)
  }

  function takeCall(conn, msg) {
    const ctx = calls.get(msg.call_id)
    if (!ctx || isFinal(ctx.call)) return sendError(conn, 'not_found', { id: msg.id, callId: msg.call_id, always: true })
    const call = ctx.call
    if (call.state === 'starting') return sendError(conn, 'not_ready', { id: msg.id, always: true })
    if (!call.participants.has(conn.clientId)) {
      if (call.participants.size >= lim.maxParticipants) return sendError(conn, 'limit_reached', { id: msg.id, always: true })
      leaveCurrent(conn)
      addParticipant(call, conn, now())
      connCall.set(conn.id, call.call_id)
    }
    const { epoch, previous, changed } = setOwner(call, conn.clientId)
    ctx.lastOwnerId = null
    if (!changed) {
      send(conn, { type: 'call.taken', id: msg.id, call_id: call.call_id, owner_epoch: epoch, changed: false })
      return sendScreen(ctx, conn)
    }
    // S27: the first take answers a ring: its timer stops and the bot will say why it called
    const answeredRing = ctx.ringing === true
    if (answeredRing) {
      ctx.ringing = false
      clearCallTimer(ctx, 'ring')
      rings.answered += 1
      log(`ring answered call=${call.call_id} epoch=${epoch}`)
    }
    // the old owner's half-said words and half-played speech belong to the old epoch
    ctx.audio?.reset()
    clearCallTimer(ctx, 'idle')
    const oldConn = previous ? byClient.get(previous) : null
    if (call.engine === 'live') {
      // GPT-Live is owner-bound: end-and-restart with history. Until the new owner reports `live.started` the call is in handover.
      if (call.state === 'active') transition(call, 'handover', null, now())
      call.handover = { from_client_id: previous, to_client_id: conn.clientId, started_at: now(), from_epoch: epoch - 1 }
      setCallTimer(ctx, 'handover', handoverTimeoutMs, () => endCall(ctx, 'handover_timeout'))
      emit(ctx, 'call.handover', { mode: 'restart', from_client_id: previous, to_client_id: conn.clientId, owner_epoch: epoch, history: liveHistory(ctx) })
    } else {
      emit(ctx, 'call.handover', { mode: 'switch', from_client_id: previous, to_client_id: conn.clientId, owner_epoch: epoch })
      if (oldConn) send(oldConn, { type: 'tts.stop', call_id: call.call_id })
    }
    emitState(ctx)
    send(conn, { type: 'call.taken', id: msg.id, call_id: call.call_id, owner_epoch: epoch, changed: true })
    sendScreen(ctx, conn)
    if (answeredRing) scheduleGreeting(ctx)
    return undefined
  }

  /** The call's final transcript rows as chat history for a GPT-Live restart. */
  function liveHistory(ctx) {
    return ctx.ring
      .filter((ev) => ev.type === 'call.transcript' && ev.final && ev.text)
      .slice(-40)
      .map((ev) => ({ role: ev.speaker === 'person' ? 'user' : 'assistant', text: ev.text }))
  }

  const ctxFor = (conn, callId) => {
    const ctx = calls.get(callId)
    return ctx && !isFinal(ctx.call) && ctx.call.participants.has(conn.clientId) ? ctx : null
  }

  /** Resolve the call of a fenced verb: the caller must be the owner AND carry the current epoch. */
  function fenced(conn, msg) {
    const ctx = ctxFor(conn, msg.call_id)
    if (!ctx) {
      sendError(conn, 'not_found', { id: msg.id, callId: msg.call_id, always: true })
      return null
    }
    const verdict = checkEpoch(ctx.call, conn.clientId, msg.epoch)
    if (verdict !== 'ok') {
      if (msg.type === 'audio.eos') ctx.stats.data.eos.refused += 1
      log(`${msg.type} refused call=${msg.call_id} reason=${verdict} sent_epoch=${msg.epoch} owner_epoch=${ctx.call.owner_epoch}`)
      sendError(conn, verdict, { id: msg.id, callId: msg.call_id, owner_epoch: ctx.call.owner_epoch })
      return null
    }
    return ctx
  }

  async function dispatch(conn, msg) {
    switch (msg.type) {
      case 'ping':
        return send(conn, { type: 'pong', id: msg.id, at: now() })
      case 'hello':
        return send(conn, helloOk(conn))
      case 'call.list':
        return send(conn, { type: 'call.list.ok', id: msg.id, calls: liveSummaries() })
      case 'call.start':
        return startCall(conn, msg)
      case 'call.join':
        return joinCall(conn, msg)
      case 'call.leave': {
        const ctx = ctxFor(conn, msg.call_id)
        if (!ctx) return sendError(conn, 'not_found', { id: msg.id, callId: msg.call_id, always: true })
        connCall.delete(conn.id)
        leaveCall(ctx, conn.clientId, 'left')
        return send(conn, { type: 'call.left', id: msg.id, call_id: msg.call_id })
      }
      case 'call.take':
        return takeCall(conn, msg)
      case 'call.end': {
        const ctx = ctxFor(conn, msg.call_id)
        if (!ctx) return sendError(conn, 'not_found', { id: msg.id, callId: msg.call_id, always: true })
        return endCall(ctx, 'ended_by_client')
      }
      case 'ring.decline': {
        const ctx = calls.get(msg.call_id)
        if (!ctx || isFinal(ctx.call) || !ctx.ringing) return sendError(conn, 'not_found', { id: msg.id, callId: msg.call_id, always: true })
        endCall(ctx, 'declined')
        return send(conn, { type: 'ring.declined', id: msg.id, call_id: msg.call_id })
      }
      case 'call.say_text': {
        const ctx = ctxFor(conn, msg.call_id)
        if (!ctx) return sendError(conn, 'not_found', { id: msg.id, callId: msg.call_id, always: true })
        if (ctx.call.state !== 'active' || !ctx.brain) return sendError(conn, 'not_ready', { id: msg.id, always: true })
        setStandby(ctx, false) // the owner typed: he is here
        const res = await submitUtterance(ctx, msg.text.trim(), msg.text.trim())
        return res.ok ? send(conn, { type: 'call.said', id: msg.id, call_id: msg.call_id }) : sendError(conn, 'unavailable', { id: msg.id, callId: msg.call_id, always: true })
      }
      case 'call.clarify.answer': {
        const ctx = ctxFor(conn, msg.call_id)
        if (!ctx?.brain) return sendError(conn, 'not_found', { id: msg.id, callId: msg.call_id, always: true })
        const res = await ctx.brain.answerClarify(String(msg.request_id), String(msg.question_id), msg.answer)
        return res?.ok ? undefined : sendError(conn, 'not_found', { id: msg.id, callId: msg.call_id, always: true })
      }
      case 'audio.eos': {
        const ctx = fenced(conn, msg)
        if (!ctx) return undefined
        ctx.stats.data.eos.received += 1
        if (ctx.audio?.eos()) ctx.stats.data.eos.ended += 1
        else ctx.stats.data.eos.noUtterance += 1
        return undefined
      }
      case 'audio.barge_in': {
        const ctx = fenced(conn, msg)
        if (!ctx) return undefined
        ctx.stats.data.turns.bargeIns += 1
        ctx.audio?.bargeIn()
        send(conn, { type: 'tts.stop', call_id: msg.call_id })
        await ctx.brain?.interrupt()
        return undefined
      }
      case 'text.final': {
        const ctx = fenced(conn, msg)
        if (!ctx) return undefined
        if (ctx.call.state !== 'active' || !ctx.brain) return sendError(conn, 'not_ready', { id: msg.id, always: true })
        setStandby(ctx, false) // the owner typed: he is here
        await submitUtterance(ctx, msg.text.trim(), (msg.said ?? msg.text).trim())
        return undefined
      }
      case 'live.transcript': {
        const ctx = fenced(conn, msg)
        if (!ctx) return undefined
        if (ctx.call.engine !== 'live') return sendError(conn, 'bad_request', { id: msg.id, always: true })
        emit(ctx, 'call.transcript', { row_id: msg.row_id, speaker: msg.speaker, text: msg.text, final: msg.final }, { persist: msg.final })
        return undefined
      }
      case 'live.started': {
        const ctx = fenced(conn, msg)
        if (!ctx) return undefined
        if (ctx.call.engine !== 'live' || ctx.call.state !== 'handover') return sendError(conn, 'not_ready', { id: msg.id, always: true })
        clearCallTimer(ctx, 'handover')
        ctx.call.handover = null
        transition(ctx.call, 'active', null, now())
        emitState(ctx)
        return undefined
      }
      default:
        return sendError(conn, 'bad_request', { id: msg.id, always: true })
    }
  }

  const liveSummaries = () => [...calls.values()].map((c) => callSummary(c.call))

  function helloOk(conn) {
    const mine = []
    for (const ctx of calls.values()) {
      const p = ctx.call.participants.get(conn.clientId)
      if (p) mine.push({ call_id: ctx.call.call_id, role: p.role, owner_epoch: ctx.call.owner_epoch })
    }
    return {
      type: 'hello.ok',
      proto: 1,
      client_id: conn.clientId,
      server_time: now(),
      limits: { max_participants: lim.maxParticipants, audio: { rate: 16000, format: 'pcm16le-mono', max_utterance_s: 60 } },
      calls: liveSummaries(),
      yours: mine,
    }
  }

  /**
   * The same device that lost a call (a crash, a restart, a dead socket) is back and the call has nobody driving it:
   * hand the call back at once, with a fresh epoch (setOwner bumps it), so the phone never sits in it as a mute listener.
   * Returns the contexts that changed. A call another device already took is never touched.
   */
  function reclaimOwnerless(conn) {
    const out = []
    for (const ctx of calls.values()) {
      const call = ctx.call
      if (isFinal(call) || call.state !== 'active' || call.engine !== 'free') continue
      if (call.owner_client_id || ctx.lastOwnerId !== conn.clientId) continue
      if (!call.participants.has(conn.clientId) && call.participants.size >= lim.maxParticipants) continue
      addParticipant(call, conn, now())
      setOwner(call, conn.clientId)
      ctx.lastOwnerId = null
      connCall.set(conn.id, call.call_id)
      clearCallTimer(ctx, 'idle')
      ctx.stats.data.owner.reclaimed += 1
      log(`owner reclaimed call=${call.call_id} client=${conn.clientId} epoch=${call.owner_epoch}`)
      emit(ctx, 'call.participant', { client_id: conn.clientId, change: 'reclaimed' }, { fanout: false })
      out.push(ctx)
    }
    return out
  }

  // ---------------------------------------------------------------- public surface

  return {
    /**
     * Register a connection. A newer connection of the SAME client replaces the older (a phone that
     * changed network): the call membership moves over unchanged. `{ ok: false, code }` when full.
     */
    attach(conn) {
      const previous = byClient.get(conn.clientId)
      if (!previous && connections.size >= lim.maxConnections) return { ok: false, code: 'limit_reached' }
      connections.set(conn.id, conn)
      byClient.set(conn.clientId, conn)
      if (previous) {
        const callId = connCall.get(previous.id)
        connCall.delete(previous.id)
        connections.delete(previous.id)
        if (callId) {
          connCall.set(conn.id, callId)
          const ctx = calls.get(callId)
          const p = ctx?.call.participants.get(conn.clientId)
          if (p) p.connected = true
          if (ctx && p?.role === 'owner') armIdle(ctx)
          if (ctx) clearCallTimer(ctx, 'grace')
        }
        previous.close(4009, 'replaced')
      }
      const reclaimed = reclaimOwnerless(conn)
      send(conn, helloOk(conn))
      for (const ctx of reclaimed) emitState(ctx)
      return { ok: true }
    },

    /** The socket went away. A listener leaves at once; the owner keeps the call for `ownerGraceMs`. */
    detach(conn) {
      connections.delete(conn.id)
      errorGate.delete(conn.id)
      if (byClient.get(conn.clientId) !== conn) {
        connCall.delete(conn.id) // replaced already: its call moved to the newer connection
        return
      }
      byClient.delete(conn.clientId)
      const callId = connCall.get(conn.id)
      connCall.delete(conn.id)
      const ctx = callId ? calls.get(callId) : null
      if (!ctx || isFinal(ctx.call)) return
      const p = ctx.call.participants.get(conn.clientId)
      if (!p) return
      if (p.role !== 'owner') return leaveCall(ctx, conn.clientId, 'disconnected')
      p.connected = false
      ctx.audio?.reset()
      emitState(ctx)
      setCallTimer(ctx, 'grace', ownerGraceMs, () => {
        const still = ctx.call.participants.get(conn.clientId)
        if (still && !still.connected && !isFinal(ctx.call)) leaveCall(ctx, conn.clientId, 'owner_lost')
      })
      return undefined
    },

    /** One text message already parsed and validated (protocol.parseClientMessage). */
    async handleMessage(conn, msg) {
      try {
        await dispatch(conn, msg)
      } catch (err) {
        log(`error internal: ${msg?.type} failed: ${err?.stack ?? err}`)
        sendError(conn, 'internal', { id: msg?.id })
      }
    },

    /** One binary frame: uplink PCM of the call the connection owns. Never throws. */
    handleBinary(conn, buf) {
      const ctx = calls.get(connCall.get(conn.id))
      if (!ctx || isFinal(ctx.call)) {
        orphanFrames += 1
        if (orphanFrames === 1) log(`uplink frame from a connection that is in no call client=${conn.clientId}`)
        return sendError(conn, 'not_found')
      }
      const stats = ctx.stats
      const id = ctx.call.call_id
      const drop = (reason, code, detail, extra = {}) => {
        if (stats.dropped(reason)) log(`uplink frame dropped call=${id} reason=${reason} ${detail} (first of its kind; counts are in the call stats)`)
        return sendError(conn, code, { callId: id, ...extra })
      }
      stats.frame(Buffer.isBuffer(buf) ? buf.length : 0, now())
      const frame = decodeUp(buf)
      if (!frame) return drop('bad_frame', 'bad_request', `bytes=${buf?.length} tag=0x${Buffer.isBuffer(buf) && buf.length ? buf[0].toString(16) : '??'}`)
      const verdict = checkEpoch(ctx.call, conn.clientId, frame.epoch)
      if (verdict !== 'ok') return drop(verdict, verdict, `sent_epoch=${frame.epoch} owner_epoch=${ctx.call.owner_epoch}`, { owner_epoch: ctx.call.owner_epoch })
      if (ctx.call.state !== 'active' || ctx.call.engine !== 'free' || !ctx.audio) return drop('not_active', 'not_ready', `state=${ctx.call.state} engine=${ctx.call.engine}`)
      ctx.call.last_activity_at = now()
      if (ctx.audio.pushPcm(frame.pcm) === 'limited') return drop('rate_limited', 'rate_limited', `bytes=${frame.pcm.length}`)
      stats.accepted(frame.pcm.length)
      if (stats.data.uplink.accepted === 1) log(`uplink audio started call=${id} epoch=${frame.epoch} first_frame_bytes=${frame.pcm.length}`)
      return undefined
    },

    /** One gateway event: true when a call's brain consumed it (the voice session or the bot session of a call). */
    handleGatewayEvent(params) {
      for (const ctx of calls.values()) if (ctx.brain?.handleEvent(params)) return true
      return false
    },

    /** One gateway server request: true when it is a call's own clarify, or a desktop-only tool request of its voice session (answered with an error at once). */
    handleGatewayRequest(request) {
      for (const ctx of calls.values()) if (ctx.brain?.onClarifyRequest(request) || ctx.brain?.onDesktopRequest?.(request)) return true
      return false
    },

    /** The gateway link dropped: the runtime sessions of every call are gone. */
    gatewayLost() {
      for (const ctx of [...calls.values()]) {
        ctx.brain?.gatewayLost()
        endCall(ctx, 'gateway_lost')
      }
    },

    /** At startup: a call that was live when the hub stopped cannot continue (its brain was memory). Then prune. */
    recover() {
      let closed = 0
      for (const record of store.loadCalls()) {
        if (record.state === 'ended' || record.state === 'failed') continue
        const at = now()
        const done = { ...record, state: 'ended', ended_at: at, ended_reason: 'hub_restart', participants: [] }
        store.saveCall(done)
        store.appendEvent(record.call_id, { type: 'call.ended', call_id: record.call_id, at, seq: (record.seq ?? 0) + 1, reason: 'hub_restart' })
        closed += 1
      }
      return { closed, pruned: store.prune() }
    },

    prune: () => store.prune(),

    async shutdown(reason = 'hub_stopped') {
      for (const ctx of [...calls.values()]) endCall(ctx, reason)
      for (const conn of connections.values()) conn.close(1001, 'going away')
    },

    /** `live` and `recent` are the per-call counters (no text of what was said): where did the audio stop? */
    stats: () => ({
      calls: calls.size,
      rings: { ...rings },
      connections: connections.size,
      clients: byClient.size,
      orphan_uplink_frames: orphanFrames,
      live: [...calls.values()].map((c) => ({ call_id: c.call.call_id, state: c.call.state, engine: c.call.engine, owner_epoch: c.call.owner_epoch, started_at: c.call.started_at, stats: c.stats.snapshot() })),
      recent: recent.map((r) => structuredClone(r)),
    }),
    summaries: liveSummaries,
    ring,
    endBotCall,
    display,
    standby,
    /** test and diagnostics access */
    _ctx: (callId) => calls.get(callId),
  }
}
