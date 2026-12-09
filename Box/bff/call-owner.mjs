/**
 * Box/bff/call-owner.mjs: the bot calls the owner (S27), slice 1: the minimum of the ring path.
 *
 * - The device registers its PushKit VoIP token (`POST/DELETE /bff/push/voip/register`, stored in the S22
 *   registry `apns.json`, 0600).
 * - A ring is always: the call hub creates a server-held, ownerless ring call (`POST /call/internal/ring` on
 *   loopback with the hub secret), THEN one VoIP push per target device carries its call id. No hub call, no
 *   push: iOS requires every VoIP push to be reported as a call, so the box never pushes for a ring that does
 *   not exist. A ring that is gone by the time the app answers is reported by the hub's own state.
 * - `POST /bff/call-owner/test-ring`: the owner rings his own phone from Settings (6 per hour per device).
 *
 * OFF unless the S22 APNs configuration is complete AND `BFF_CALL_OWNER` is on: every route answers 404 and
 * nothing is written. The test ring also needs the call hub route (`BFF_CALL_HUB_URL`). The policy engine,
 * the plugin tools and alarms are later slices. Tokens, the hub secret, the opener and the reason never reach
 * a log line, an audit record or a push payload.
 */

import { visibleBotName } from './bot-name.mjs'
import http from 'node:http'

import { DEFAULT_WINDOW_CONFIG, createWindowConfigLoader, isInsideWindows } from './call-windows.mjs'

export const VOIP_REGISTER_PATH = '/bff/push/voip/register'
export const TEST_RING_PATH = '/bff/call-owner/test-ring'
/** Live rings, for the desktop (it has no incoming-call UI of its own yet). */
export const PENDING_PATH = '/bff/call-owner/pending'
/** `POST <PENDING_PATH>/<call_id>/answer|decline`: the desktop took or refused a ring (ends the hub ring). */
export const PENDING_ACTION_PATTERN = /^\/bff\/call-owner\/pending\/([A-Za-z0-9_-]{1,64})\/(answer|decline)$/
/** `POST`: the desktop app is running and can show a ring panel (memory only, not the Telegram presence file). */
export const DESKTOP_PRESENCE_PATH = '/bff/call-owner/desktop'
export const HUB_RING_PATH = '/call/internal/ring'
export const HUB_END_PATH = '/call/internal/end'
export const HUB_STANDBY_PATH = '/call/internal/standby'
export const HUB_VOICE_RESET_PATH = '/call/internal/voice-reset'
/** `/voice-new` from a device or the desktop: the BFF's own route (device-authenticated), forwarded to the hub. */
export const VOICE_RESET_PATH = '/bff/voice/reset'
/** A bot key as the voice reset route accepts it. */
export const VOICE_RESET_BOT_KEY = /^[A-Za-z0-9_.-]{1,64}::[A-Za-z0-9_.-]{1,64}$/
/** The box plugin posts `{kind:'call_owner'|'end_call'|'standby', ...}` here (loopback, intake secret, S27 R9). */
export const CALL_OWNER_INTAKE_PATH = '/bff/internal/call-owner'
export const CALL_OWNER_INTAKE_BODY_LIMIT = 4 * 1024
/** S27 5.1 defaults: 1 call per 10 minutes (urgent exempt from the spacing), 8 per day for everything. */
export const CALL_SPACING_MS = 10 * 60_000
export const CALLS_PER_DAY = 8
export const OPENER_MAX = 200
export const REASON_CONTEXT_MAX = 300
/** What the bot owes the owner once he answers (the findings of the routine that rang): rides in the voice agent's first context block. */
export const BRIEFING_CONTEXT_MAX = 1200
const DAY_MS = 86_400_000
export const VOIP_REGISTER_MAX_PER_MIN = 60
export const TEST_RING_MAX_PER_HOUR = 6
/** The test ring speaks this and nothing the caller sends. */
export const TEST_RING_OPENER = 'Merhaba, bu bir test araması. Beni duyabiliyor musun?'
export const TEST_RING_CONTEXT = 'This is a test ring the owner started from Settings to check that a call reaches the phone. Say so if asked.'
export const DESKTOP_FRESH_MS = 90_000
const HUB_TIMEOUT_MS = 20_000
const MINUTE_MS = 60_000
const HOUR_MS = 3_600_000
const BOT_KEY = /^[A-Za-z0-9_.-]{1,64}::[A-Za-z0-9_.-]{1,64}$/
const ON = new Set(['on', '1', 'true', 'yes'])

/**
 * `BFF_CALL_OWNER` (`on` | `1` | `true` | `yes`) switches the feature on; `BFF_CALL_OWNER_BOT` is the bot the
 * test ring rings (`gatewayId::profileId`, default `<hub gateway id>::hermesbot`).
 */
export function resolveCallOwner(env = process.env, { log = () => {}, hubGatewayId = 'oracle' } = {}) {
  if (!ON.has(String(env.BFF_CALL_OWNER ?? '').trim().toLowerCase())) return { enabled: false }
  const asked = String(env.BFF_CALL_OWNER_BOT ?? '').trim()
  if (asked && !BOT_KEY.test(asked)) log('[bff] ERROR: BFF_CALL_OWNER_BOT must be a bot key like oracle::hermesbot; using the default.')
  return { enabled: true, defaultBotKey: asked && BOT_KEY.test(asked) ? asked : `${hubGatewayId}::hermesbot` }
}

/** The VoIP push body (S27 R4): ids and display facts only, never the reason. `expires_at` is in seconds. */
export function ringPayload({ callId, botKey, urgency, expiresAtMs }) {
  return {
    hermes: {
      v: 1,
      kind: 'ring',
      call_id: callId,
      bot_key: botKey,
      bot_name: visibleBotName(botKey),
      urgency,
      expires_at: Math.ceil(expiresAtMs / 1000),
    },
  }
}

/**
 * POST the ring to the hub on loopback. Resolves `{ ok: true, callId, expiresAt }` or `{ ok: false, code }`
 * (`call_exists`, `unavailable`, `limit_reached`, `hub_unreachable`, ...). Never throws, never logs the body.
 */
export function postHubRing({ host, port, secret, body, timeoutMs = HUB_TIMEOUT_MS }) {
  return postHub({ host, port, secret, body, timeoutMs, path: HUB_RING_PATH, accept: (parsed) => typeof parsed.call_id === 'string' && Number.isFinite(parsed.expires_at), pick: (parsed) => ({ callId: parsed.call_id, expiresAt: parsed.expires_at }) })
}

/** POST the hang-up to the hub on loopback. Resolves `{ ok: true, callId }` or `{ ok: false, code }` (`not_found`: no call). Never throws. */
export function postHubEnd({ host, port, secret, body, timeoutMs = HUB_TIMEOUT_MS }) {
  return postHub({ host, port, secret, body, timeoutMs, path: HUB_END_PATH, accept: (parsed) => typeof parsed.call_id === 'string', pick: (parsed) => ({ callId: parsed.call_id }) })
}

/** POST the standby switch to the hub on loopback. Resolves `{ ok: true, callId }` or `{ ok: false, code }` (`not_found`: no call). Never throws. */
export function postHubStandby({ host, port, secret, body, timeoutMs = HUB_TIMEOUT_MS }) {
  return postHub({ host, port, secret, body, timeoutMs, path: HUB_STANDBY_PATH, accept: (parsed) => typeof parsed.call_id === 'string', pick: (parsed) => ({ callId: parsed.call_id }) })
}

/** POST the voice chat reset to the hub on loopback. Resolves `{ ok: true, reset }` or `{ ok: false, code }`. Never throws. */
export function postHubVoiceReset({ host, port, secret, body, timeoutMs = 60_000 }) {
  return postHub({ host, port, secret, body, timeoutMs, path: HUB_VOICE_RESET_PATH, accept: (parsed) => typeof parsed.reset === 'boolean', pick: (parsed) => ({ reset: parsed.reset }) })
}

function postHub({ host, port, secret, body, timeoutMs, path, accept, pick }) {
  return new Promise((resolve) => {
    let settled = false
    const done = (value) => {
      if (settled) return
      settled = true
      resolve(value)
    }
    const data = JSON.stringify(body)
    const req = http.request(
      { host, port, path, method: 'POST', headers: { 'content-type': 'application/json', 'content-length': Buffer.byteLength(data), 'x-hermes-hub-secret': secret } },
      (res) => {
        const chunks = []
        res.on('data', (c) => chunks.push(c))
        res.on('end', () => {
          let parsed = null
          try {
            parsed = JSON.parse(Buffer.concat(chunks).toString('utf8'))
          } catch {
            // a non-JSON answer is not a ring
          }
          if (res.statusCode === 200 && parsed?.ok === true && accept(parsed)) {
            done({ ok: true, ...pick(parsed) })
          } else {
            done({ ok: false, code: typeof parsed?.code === 'string' ? parsed.code.slice(0, 40) : `status_${res.statusCode}` })
          }
        })
        res.on('error', () => done({ ok: false, code: 'hub_unreachable' }))
      },
    )
    req.setTimeout(timeoutMs, () => {
      req.destroy()
      done({ ok: false, code: 'hub_timeout' })
    })
    req.on('error', () => done({ ok: false, code: 'hub_unreachable' }))
    req.end(data)
  })
}

function createWindowLimiter(now, max, windowMs) {
  const hits = new Map()
  return (key) => {
    const at = now()
    const recent = (hits.get(key) ?? []).filter((t) => at - t < windowMs)
    if (recent.length >= max) {
      hits.set(key, recent)
      return false
    }
    recent.push(at)
    hits.set(key, recent)
    return true
  }
}

/**
 * The opener the bot speaks first, built from the reason the bot gave: one calm line, no control characters, no
 * en or em dashes (the hub refuses them), at most OPENER_MAX characters. Null when nothing speakable is left.
 */
export function openerFromReason(reason) {
  const clean = String(reason ?? '')
    .replace(/[\u0000-\u001f\u007f-\u009f]+/g, ' ')
    .replace(/\s*[\u2013\u2014]\s*/g, ', ')
    .replace(/\s+/g, ' ')
    .trim()
  if (!clean) return null
  return clean.length <= OPENER_MAX ? clean : `${clean.slice(0, OPENER_MAX - 1).trimEnd()}.`
}

/**
 * The briefing the bot gave with its ring: printable, no en or em dashes (the hub refuses them), at most
 * BRIEFING_CONTEXT_MAX characters. Empty string when nothing is left. Never logged.
 */
export function briefingFromBody(value) {
  return String(value ?? '')
    .replace(/[\u0000-\u001f\u007f-\u009f]+/g, ' ')
    .replace(/\s*[–—]\s*/g, ', ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, BRIEFING_CONTEXT_MAX)
}

/**
 * The call limits of S27 5.1, in memory (a restart forgets them, which only ever allows one extra ring).
 * `reserve` books a slot before the hub is asked; `release` gives it back when no phone rang.
 */
export function createCallLimiter({ now, spacingMs = CALL_SPACING_MS, perDay = CALLS_PER_DAY }) {
  let booked = []
  const prune = () => {
    const at = now()
    booked = booked.filter((t) => at - t < DAY_MS)
  }
  return {
    reserve(urgency) {
      prune()
      if (booked.length >= perDay) return { ok: false, why: 'daily call limit reached' }
      const last = booked.at(-1)
      if (urgency !== 'urgent' && last !== undefined && now() - last < spacingMs) return { ok: false, why: 'called too recently, try again later' }
      const slot = now()
      booked.push(slot)
      return { ok: true, slot }
    },
    release(slot) {
      const i = booked.indexOf(slot)
      if (i >= 0) booked.splice(i, 1)
    },
  }
}

/**
 * Policy: allowed hours (`call-owner.json`, re-read at each intake). The PHONE rings first. When that ring ends
 * `no_answer` and the desktop heartbeat is fresh, ONE fresh hub ring is created so the desktop can join it
 * (`GET /bff/call-owner/pending`); no second VoIP push, no second slot. Answered and declined end the series.
 *
 * @param {object} o
 * @param {ReturnType<typeof resolveCallOwner>} o.config
 * @param {object} o.apns                         createApnsPush(...) (registry and client)
 * @param {object} [o.callHub]                    resolveCallHub(...) (host, port); without it nothing can ring
 * @param {() => string} [o.hubSecret]            the hub secret, read lazily
 * @param {(args: object) => Promise<object>} [o.hubRing]  injectable hub client (tests); defaults to postHubRing
 * @param {(args: object) => Promise<object>} [o.hubEnd]   injectable hub hang-up client (tests); defaults to postHubEnd
 * @param {(args: object) => Promise<object>} [o.hubStandby]  injectable hub standby client (tests); defaults to postHubStandby
 * @param {string} [o.stateDir]                   where `call-owner.json` lives; without it the default hours apply
 * @param {() => boolean} [o.desktopFresh]        is the desktop surface in presence (heartbeat within 90 s)
 */
export function createCallOwner({ config, apns, callHub, hubSecret = () => '', hubRing, hubEnd, hubStandby, stateDir, desktopFresh: presenceDesktopFresh = () => false, log = () => {}, now = Date.now }) {
  const enabled = Boolean(config?.enabled && apns?.enabled)
  if (!enabled) return { enabled: false, canRing: false }
  const canRing = Boolean(callHub?.enabled)
  const registerLimit = createWindowLimiter(now, VOIP_REGISTER_MAX_PER_MIN, MINUTE_MS)
  const testRingLimit = createWindowLimiter(now, TEST_RING_MAX_PER_HOUR, HOUR_MS)
  const askHub = hubRing ?? ((body) => postHubRing({ host: callHub.host, port: callHub.port, secret: hubSecret(), body }))
  const askHubStandby = hubStandby ?? ((body) => postHubStandby({ host: callHub.host, port: callHub.port, secret: hubSecret(), body }))
  const askHubEnd = hubEnd ?? ((body) => postHubEnd({ host: callHub.host, port: callHub.port, secret: hubSecret(), body }))
  const callLimit = createCallLimiter({ now })
  const loadHours = stateDir ? createWindowConfigLoader({ stateDir, log }) : () => DEFAULT_WINDOW_CONFIG
  /** Live rings by call id. `fallback` holds what a desktop ring needs (memory only, never logged). */
  const liveRings = new Map()
  const { registry, client } = apns
  /** The desktop app's own heartbeat (memory only): it must not count as "the owner is looking" for Telegram or push. */
  let desktopAppAt = 0
  const desktopFresh = () => now() - desktopAppAt < DESKTOP_FRESH_MS || presenceDesktopFresh()

  /** One VoIP push to one device. Never throws; a dead token is forgotten. */
  async function pushTo(handle, { callId, expiresAtMs, payload }) {
    const voip = registry.voipOf(handle)
    if (!voip) return { handle, sent: false, reason: 'no_voip_token' }
    const result = await client.send({
      token: voip.token,
      environment: voip.environment,
      pushType: 'voip',
      payload,
      priority: 10,
      // APNs never delivers it after the ring is over (and never stores it longer)
      expiration: Math.ceil(expiresAtMs / 1000),
      collapseId: callId,
      // the app that registered this token (absent: the box default app)
      ...(voip.topic ? { topic: voip.topic } : {}),
    })
    if (result.drop) {
      registry.dropToken(handle, voip.token)
      log(`voip token dropped device=${handle.slice(0, 6)} (${result.reason || result.status})`)
    }
    return { handle, sent: result.ok === true, reason: result.ok ? '' : result.reason || `status_${result.status}` }
  }

  /**
   * Ring: the hub call first, then the pushes. `outcome` is `ringing` (the hub holds the call; `sent` says how
   * many devices Apple accepted), `busy` (the owner already talks with the bot: nothing pushed) or `failed`
   * (no hub call: nothing pushed).
   */
  async function ring({ botKey, opener, reasonContext, briefingContext = '', urgency = 'checkin', targets, fallback = null }) {
    if (!canRing) return { ok: false, outcome: 'failed', reason: 'hub_off' }
    const hub = await askHub({
      bot_key: botKey,
      opener,
      ...(reasonContext ? { reason_context: reasonContext } : {}),
      ...(briefingContext ? { briefing_context: briefingContext } : {}),
    })
    if (!hub.ok) {
      const outcome = hub.code === 'call_exists' ? 'busy' : 'failed'
      log(`ring not started bot=${botKey} outcome=${outcome} reason=${hub.code}`)
      return { ok: false, outcome, reason: hub.code }
    }
    liveRings.set(hub.callId, { botKey, urgency, expiresAt: hub.expiresAt, channel: 'phone', fallback })
    const payload = ringPayload({ callId: hub.callId, botKey, urgency, expiresAtMs: hub.expiresAt })
    const results = await Promise.all(targets.map((handle) => pushTo(handle, { callId: hub.callId, expiresAtMs: hub.expiresAt, payload })))
    const sent = results.filter((r) => r.sent).length
    log(`ring started call=${hub.callId.slice(0, 6)} bot=${botKey} voip sent=${sent}/${results.length}`)
    return { ok: true, outcome: 'ringing', callId: hub.callId, expiresAt: hub.expiresAt, sent, attempted: results.length }
  }

  async function callOwner(botKey, body) {
    if (!canRing) return { ok: false, decision: 'refused: calls are not available' }
    const urgency = body.urgency === 'urgent' ? 'urgent' : 'checkin'
    const opener = openerFromReason(body.reason)
    if (!opener) return { ok: false, decision: 'refused: a reason is needed' }
    const hours = loadHours()
    if (!(urgency === 'urgent' && hours.urgentBreaksWindows) && !isInsideWindows(hours, now())) return { ok: false, decision: 'refused: outside the hours you allow calls' }
    const targets = registry.handles().filter((handle) => registry.voipOf(handle))
    if (targets.length === 0) return { ok: false, decision: 'refused: no phone is set up to receive calls' }
    const booking = callLimit.reserve(urgency)
    if (!booking.ok) return { ok: false, decision: `refused: ${booking.why}` }
    const reasonContext = String(body.reason).replace(/[\u0000-\u001f\u007f-\u009f]+/g, ' ').replace(/[\u2013\u2014]/g, ',').trim().slice(0, REASON_CONTEXT_MAX)
    const briefingContext = briefingFromBody(body.briefing)
    const result = await ring({ botKey, opener, reasonContext, briefingContext, urgency, targets, fallback: { opener, reasonContext, briefingContext } })
    if (!result.ok || result.sent === 0) callLimit.release(booking.slot)
    if (!result.ok) return { ok: false, decision: result.outcome === 'busy' ? 'refused: the owner is already in a call' : 'refused: the call could not be started' }
    if (result.sent === 0) return { ok: false, decision: 'refused: the phone could not be reached' }
    return { ok: true, decision: 'ringing' }
  }

  async function endCall(botKey) {
    if (!canRing) return { ok: false, decision: 'refused: calls are not available' }
    const result = await askHubEnd({ bot_key: botKey })
    if (result.ok) return { ok: true, decision: 'ended' }
    return { ok: false, decision: result.code === 'not_found' ? 'refused: there is no call to end' : 'refused: the call could not be ended' }
  }

  async function goStandby(botKey) {
    if (!canRing) return { ok: false, decision: 'refused: calls are not available' }
    const result = await askHubStandby({ bot_key: botKey, on: true })
    if (result.ok) return { ok: true, decision: 'standby' }
    return { ok: false, decision: result.code === 'not_found' ? 'refused: there is no call' : 'refused: standby could not be set' }
  }

  /** A phone ring that ended unanswered: ring once more on the hub when the desktop is here. Never throws. */
  async function fallbackToDesktop(ringInfo) {
    if (ringInfo.channel !== 'phone' || !ringInfo.fallback || !desktopFresh()) return
    const hub = await askHub({
      bot_key: ringInfo.botKey,
      opener: ringInfo.fallback.opener,
      ...(ringInfo.fallback.reasonContext ? { reason_context: ringInfo.fallback.reasonContext } : {}),
      ...(ringInfo.fallback.briefingContext ? { briefing_context: ringInfo.fallback.briefingContext } : {}),
    })
    if (!hub.ok) {
      log(`desktop fallback ring not started bot=${ringInfo.botKey} reason=${hub.code}`)
      return
    }
    liveRings.set(hub.callId, { botKey: ringInfo.botKey, urgency: ringInfo.urgency, expiresAt: hub.expiresAt, channel: 'desktop', fallback: null, opener: ringInfo.fallback.opener })
    log(`desktop fallback ring started call=${hub.callId.slice(0, 6)} bot=${ringInfo.botKey}`)
  }

  return {
    enabled: true,
    canRing,
    defaultBotKey: config.defaultBotKey,
    hasVoip: (handle) => registry.voipOf(handle) !== null,

    registerVoip(handle, body) {
      if (!registerLimit(handle)) return { ok: false, reason: 'rate_limited' }
      return registry.registerVoip(handle, body)
    },

    unregisterVoip: (handle) => registry.unregisterVoip(handle),

    ring,

    /**
     * A hub `call.state` event (`{callId, state, ownerHandle, endedReason}`). A ring that is answered or over
     * leaves the live list; only a phone ring that ended `no_answer` may start the desktop fallback. A
     * declined or answered ring never does. Unknown call ids (calls the owner started) are ignored.
     */
    async onCallEvent(event) {
      try {
        if (event?.type !== 'call.state') return
        const info = liveRings.get(event.callId)
        if (!info) return
        const over = event.state === 'ended' || event.state === 'failed'
        if (!over) {
          if (event.ownerHandle) liveRings.delete(event.callId)
          return
        }
        liveRings.delete(event.callId)
        if (event.endedReason === 'no_answer') await fallbackToDesktop(info)
      } catch {
        // an observer must never break the intake
      }
    },

    /** The desktop app's heartbeat: `active:false` (quit) clears it at once. */
    setDesktopPresent(active) {
      desktopAppAt = active ? now() : 0
    },

    /**
     * The desktop answers or declines a live ring. The hub ring ends (`answered_elsewhere` / `declined`), the ring
     * leaves the list, and an answer returns what the Mac call needs: `{ ok, bot_key, opener }`. The BFF never
     * joins the call: the Mac runs its normal voice call with the bot. `{ ok:false, code:'not_found' }` when the
     * ring is gone or over.
     */
    async resolveRing(callId, action) {
      const info = liveRings.get(callId)
      if (!info || info.expiresAt <= now()) {
        liveRings.delete(callId)
        return { ok: false, code: 'not_found' }
      }
      liveRings.delete(callId)
      const hub = await askHubEnd({ call_id: callId, reason: action === 'answer' ? 'answered_elsewhere' : 'declined' })
      if (!hub.ok && hub.code !== 'not_found') return { ok: false, code: 'hub_unreachable' }
      if (!hub.ok) return { ok: false, code: 'not_found' }
      return { ok: true, bot_key: info.botKey, bot_name: visibleBotName(info.botKey), ...(action === 'answer' && info.opener ? { opener: info.opener } : {}) }
    },

    /** Rings that can still be answered: `{call_id, bot_key, bot_name, urgency, channel, expires_at, opener?}` (epoch seconds; `opener` only on a desktop ring and only when asked for). */
    pendingRings({ withOpener = false } = {}) {
      const at = now()
      const rings = []
      for (const [callId, info] of liveRings) {
        if (info.expiresAt <= at) {
          liveRings.delete(callId)
          continue
        }
        rings.push({ call_id: callId, bot_key: info.botKey, bot_name: visibleBotName(info.botKey), urgency: info.urgency, channel: info.channel, expires_at: Math.ceil(info.expiresAt / 1000), ...(withOpener && info.channel === 'desktop' && info.opener ? { opener: info.opener } : {}) })
      }
      return rings
    },

    /**
     * The plugin intake (S27 R9): `{kind:'call_owner', bot_key, reason, urgency?}` or `{kind:'end_call', bot_key}`.
     * Answers at once with `{decision}`: `ringing`, `ended`, or `refused: <why>`. Never throws; the reason text is
     * used only for the opener and the hub's context, and is never logged or audited.
     */
    async handleIntake(body) {
      try {
        const botKey = typeof body?.bot_key === 'string' ? body.bot_key.trim() : ''
        if (!BOT_KEY.test(botKey)) return { ok: false, decision: 'refused: unknown bot' }
        if (body.kind === 'end_call') return await endCall(botKey)
        if (body.kind === 'standby') return await goStandby(botKey)
        if (body.kind === 'call_owner') return await callOwner(botKey, body)
        return { ok: false, decision: 'refused: unknown request' }
      } catch {
        return { ok: false, decision: 'refused: the call service failed' }
      }
    },

    /** The owner rings his own phone: a fixed opener, the default bot, this device only. */
    async testRing(handle) {
      if (!testRingLimit(handle)) return { ok: false, reason: 'rate_limited' }
      if (!registry.voipOf(handle)) return { ok: false, reason: 'no_voip_token' }
      const args = { botKey: config.defaultBotKey, opener: TEST_RING_OPENER, reasonContext: TEST_RING_CONTEXT, urgency: 'checkin', targets: [handle] }
      let result = await ring(args)
      // A stuck earlier call (a ring the phone never reached, or a call it lost) blocked every new test for up to its 90 s
      // ring: the owner's own test replaces it. The hub ends that bot's call, then the ring is tried again briefly.
      if (!result.ok && result.outcome === 'busy') {
        await askHubEnd({ bot_key: config.defaultBotKey })
        for (let i = 0; i < 6 && !result.ok && result.outcome === 'busy'; i += 1) {
          await new Promise((resolve) => setTimeout(resolve, 500))
          result = await ring(args)
        }
      }
      return result
    },
  }
}
