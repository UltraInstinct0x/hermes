// box/call-hub/server.mjs: the call hub process (S19). A dependency-free Node (>=22) HTTP + WebSocket
// service bound to LOOPBACK only. Clients reach it through the BFF (`/call/ws`, see the allowlist
// proposal in specs/S19-call-hub.md section 11); the BFF is the only thing that can name a device.
//
//   client --TLS--> tailscale serve --> BFF /call/ws --(loopback, shared secret, device headers)--> hub
//   hub --(loopback, gateway token)--> Hermes gateway: JSON-RPC /api/ws, audio sockets
//
// Run: `node box/call-hub/server.mjs` (env below). Never launch it in tests against a real gateway.
import crypto from 'node:crypto'
import fs from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { splitBotKey } from '../../electron/runtime-core.mjs'
import { parseVoiceAgents } from '../../electron/voice-agent.mjs'
import { resetVoiceChat } from '../../electron/voice-agent-core.mjs'
import { createFillerPicker, poolsFromJson } from '../../electron/voice-fillers.mjs'
import { createCallBrain } from './call-brain.mjs'
import { createBffEventPoster, resolveBffEvents } from './bff-events.mjs'
import { RING_DEFAULT_MS, RING_MAX_MS, RING_MIN_MS, createCallHub, parseWakeWords } from './hub.mjs'
import { createGatewayLink } from './gateway-link.mjs'
import { createAudioConnector } from './gateway-sockets.mjs'
import { CLIENT_KINDS, errorFrame, parseClientMessage, validateDisplayItem } from './protocol.mjs'
import { createStore } from './store.mjs'
import { acceptWebSocket } from './ws-server.mjs'

const DEFAULT_PORT = 8791
export const WS_PATH = '/call/ws'
/** S27: the BFF asks the hub to ring the owner (loopback, hub secret). */
export const RING_PATH = '/call/internal/ring'
/** S27: the BFF asks the hub to hang up a bot's call (loopback, hub secret). */
export const END_PATH = '/call/internal/end'
/** The bot puts an item on the owner's call screen, or clears it (loopback, hub secret). */
export const DISPLAY_PATH = '/call/internal/display'
/** The bot goes to standby (listens for a wake word only), or back (loopback, hub secret). */
export const STANDBY_PATH = '/call/internal/standby'
/** `/voice-new`: the BFF asks the hub to set a bot's voice chat aside, so the next call starts a new one (loopback, hub secret). */
export const VOICE_RESET_PATH = '/call/internal/voice-reset'
const DISPLAY_BODY_LIMIT = 64 * 1024
export const OPENER_MAX = 200
export const REASON_CONTEXT_MAX = 300
export const BRIEFING_CONTEXT_MAX = 1200
const RING_BODY_LIMIT = 8 * 1024
const PING_EVERY_MS = 20_000
const DEAD_AFTER_MS = 45_000
const PRUNE_EVERY_MS = 24 * 3_600_000
const MSG_BURST = 120
const MSG_PER_SEC = 60

/** Same rule as Box/bff/server.mjs resolveGatewayToken (copied on purpose: the hub must not import the BFF). */
const looksUnexpanded = (v) => typeof v === 'string' && /\$\{?[A-Za-z_][A-Za-z0-9_]*\}?/.test(v)
export function resolveGatewayToken(env = process.env) {
  const direct = env.HERMES_GATEWAY_TOKEN
  if (direct && !looksUnexpanded(direct)) return direct
  const fallback = env.HERMES_DASHBOARD_SESSION_TOKEN
  if (fallback && !looksUnexpanded(fallback)) return fallback
  return ''
}

/**
 * A server request (clarify, approval, ...) reaches EVERY client attached to its session, and the hub is attached to a bot's chat while a
 * call delegates to it. What the hub does not own is somebody else's to answer: it says "no window of mine shows this" (a decline) and never
 * "I cannot" (an error), because the gateway withdraws a request for good when ANY client answers with an error: the owner's question was
 * cancelled the moment it appeared, on every screen (seen 2026-10-13: `cancel_reason client_error`). Always accepted (true) so the shared
 * client never falls back to its `-32601` error.
 */
export function answerOrDecline(handle, request) {
  let handled = false
  try {
    handled = handle(request)
  } catch {
    // intentional: a handler that crashes must DECLINE too, not fall through to the shared client's error answer
    handled = false
  }
  if (handled) return true
  request.decline?.('The call hub shows no windows; this request belongs to a chat window.')
  return true
}

/** `off`, `0`, `false`, `no` (any case) turn a flag off; unset or anything else keeps `fallback`. */
export function parseFlag(value, fallback = true) {
  const v = String(value ?? '').trim().toLowerCase()
  if (['off', '0', 'false', 'no'].includes(v)) return false
  if (['on', '1', 'true', 'yes'].includes(v)) return true
  return fallback
}

/** The desktop's greeting pools (electron/voice-fillers.pools.json, shipped with the hub). Empty pools when unreadable: no greeting, no failure. */
export function loadGreetingPools(file = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'electron', 'voice-fillers.pools.json')) {
  try {
    return poolsFromJson(JSON.parse(fs.readFileSync(file, 'utf8')))
  } catch {
    // intentional: a missing or broken pool file means "nothing to say", never a hub that cannot start
    return poolsFromJson({})
  }
}

export function loadConfig(env = process.env) {
  const hermesHome = env.HERMES_HOME || path.join(os.homedir(), '.hermes')
  const stateDir = env.HERMES_BOT_HUB_STATE_DIR || path.join(hermesHome, 'runtime', 'bot-hub')
  return {
    port: Number(env.HERMES_BOT_HUB_PORT || DEFAULT_PORT),
    // loopback only, by construction: there is deliberately no setting that widens it
    host: '127.0.0.1',
    gatewayUrl: env.HERMES_BOT_HUB_GATEWAY_URL || 'http://127.0.0.1:19119',
    gatewayId: env.HERMES_BOT_HUB_GATEWAY_ID || 'oracle',
    gatewayToken: resolveGatewayToken(env),
    hermesHome,
    stateDir,
    secretFile: env.HERMES_BOT_HUB_SECRET_FILE || path.join(stateDir, 'hub-secret'),
    secret: env.HERMES_BOT_HUB_SECRET || '',
    voiceAgents: parseVoiceAgents(env.HERMES_BOT_VOICE_AGENTS),
    // extra wake words for standby (comma list), besides the bot's id, "hermes" and "hey hermes"
    wakeWords: parseWakeWords(env.HERMES_BOT_WAKE_WORDS),
    // the call-start greeting (default ON): HERMES_BOT_HUB_GREETING=off turns it off
    greeting: parseFlag(env.HERMES_BOT_HUB_GREETING, true),
    // S22: optional call events to the BFF (always-on Live Activity morph). Unset = off.
    bffEvents: resolveBffEvents(env),
    // The deploy root (two levels above this file) holds build.json, like the BFF's build file.
    buildFile: env.HERMES_BOT_HUB_BUILD_FILE || path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'build.json'),
  }
}

/** The shared secret the BFF presents. From env, else a 0600 file that is created on first start. */
export function resolveHubSecret(config) {
  if (config.secret) return config.secret
  try {
    const existing = fs.readFileSync(config.secretFile, 'utf8').trim()
    if (existing.length >= 32) return existing
  } catch {
    // not there yet
  }
  const secret = crypto.randomBytes(32).toString('hex')
  fs.mkdirSync(path.dirname(config.secretFile), { recursive: true, mode: 0o700 })
  fs.writeFileSync(config.secretFile, `${secret}\n`, { mode: 0o600 })
  return secret
}

/** `{sha, builtAt}` from the deploy step's build.json (scripts/deploy-call-hub.sh), or null. Never throws; echoes two validated fields. */
export function readBuildInfo(file) {
  try {
    const raw = JSON.parse(fs.readFileSync(file, 'utf8'))
    const sha = typeof raw?.sha === 'string' ? raw.sha.trim().toLowerCase() : ''
    if (!/^[0-9a-f]{7,64}$/.test(sha)) return null
    return { sha, builtAt: typeof raw.builtAt === 'string' ? raw.builtAt.slice(0, 40) : null }
  } catch {
    return null
  }
}

const LOOPBACK = new Set(['127.0.0.1', '::1', '::ffff:127.0.0.1'])
export const isLoopbackAddress = (addr) => LOOPBACK.has(String(addr ?? ''))

function safeEqual(a, b) {
  const x = Buffer.from(String(a))
  const y = Buffer.from(String(b))
  return x.length === y.length && crypto.timingSafeEqual(x, y)
}

const printable = (text, max) => String(text ?? '').replace(/[^\x20-\x7e -￿]/g, '').trim().slice(0, max)

/**
 * Who is calling, from what the BFF vouches for: the request must come from loopback AND present the
 * shared secret. The device handle, kind and label are headers the BFF sets itself (it strips any
 * client-sent copy). Returns `{ ok: true, client }` or `{ ok: false, status }`.
 */
export function authenticate(req, { secret }) {
  if (!isLoopbackAddress(req.socket?.remoteAddress)) return { ok: false, status: 403 }
  const presented = req.headers['x-hermes-hub-secret']
  if (typeof presented !== 'string' || !secret || !safeEqual(presented, secret)) return { ok: false, status: 403 }
  const handle = req.headers['x-hermes-device']
  if (typeof handle !== 'string' || !/^[A-Za-z0-9_-]{6,64}$/.test(handle)) return { ok: false, status: 403 }
  const kindHeader = String(req.headers['x-hermes-device-kind'] ?? '')
  const kind = CLIENT_KINDS.includes(kindHeader) ? kindHeader : 'other'
  const label = printable(req.headers['x-hermes-device-label'], 60) || kind
  return { ok: true, client: { clientId: handle, kind, label } }
}

/** A BFF-to-hub request: loopback, not proxied, and the shared secret (no device headers: the box itself asks). */
export function authenticateInternal(req, { secret }) {
  if (!isLoopbackAddress(req.socket?.remoteAddress)) return false
  if (req.headers['x-forwarded-for'] || req.headers['tailscale-user-login']) return false
  const presented = req.headers['x-hermes-hub-secret']
  return typeof presented === 'string' && Boolean(secret) && safeEqual(presented, secret)
}

const isBotKey = (v) => typeof v === 'string' && v.length <= 128 && v.includes('::') && !/[\s\0]/.test(v)
const CONTROL = /[\u0000-\u001f\u007f-\u009f]/
// UI copy rule: no em-dash (or en-dash) in anything the bot says aloud or shows
const DASHES = /[\u2013\u2014]/

/**
 * The ring request body `{bot_key, opener, reason_context?, briefing_context?, ring_ms?}`. Bounded and printable;
 * the reason and the briefing are only context for the voice agent. Returns `{ ok: true, ring }` or `{ ok: false }`
 * (the texts are never echoed).
 */
export function parseRingRequest(body) {
  if (!body || typeof body !== 'object' || Array.isArray(body)) return { ok: false }
  const { bot_key: botKey, opener, reason_context: reasonContext, briefing_context: briefingContext, ring_ms: ringMs } = body
  if (!isBotKey(botKey)) return { ok: false }
  const text = (v, max) => typeof v === 'string' && v.trim().length > 0 && v.length <= max && !CONTROL.test(v) && !DASHES.test(v)
  if (!text(opener, OPENER_MAX)) return { ok: false }
  if (reasonContext !== undefined && reasonContext !== null && !text(reasonContext, REASON_CONTEXT_MAX)) return { ok: false }
  if (briefingContext !== undefined && briefingContext !== null && !text(briefingContext, BRIEFING_CONTEXT_MAX)) return { ok: false }
  if (ringMs !== undefined && !(Number.isInteger(ringMs) && ringMs >= RING_MIN_MS && ringMs <= RING_MAX_MS)) return { ok: false }
  return {
    ok: true,
    ring: {
      botKey,
      opener: opener.trim(),
      reasonContext: reasonContext ? reasonContext.trim() : null,
      briefingContext: briefingContext ? briefingContext.trim() : null,
      ringMs: ringMs ?? RING_DEFAULT_MS,
    },
  }
}

function readBody(req, limit) {
  return new Promise((resolve) => {
    const chunks = []
    let size = 0
    req.on('data', (c) => {
      size += c.length
      if (size <= limit) chunks.push(c)
    })
    req.on('end', () => {
      if (size > limit) return resolve({ ok: false, code: 'too_large' })
      try {
        resolve({ ok: true, body: JSON.parse(Buffer.concat(chunks).toString('utf8') || 'null') })
      } catch {
        resolve({ ok: false, code: 'bad_request' })
      }
    })
    req.on('error', () => resolve({ ok: false, code: 'bad_request' }))
  })
}

const RING_STATUS = { call_exists: 409, unavailable: 503, limit_reached: 503, bad_request: 400, too_large: 413, unauthorized: 403 }

/**
 * @param {object} o
 * @param {ReturnType<typeof loadConfig>} o.config
 * @param {Function} [o.brainFactory]      defaults to the gateway-backed call brain
 * @param {Function} [o.connectAudio]      defaults to the gateway audio sockets
 * @param {Function} [o.ClientClass]       JsonRpcGatewayClient; when absent no gateway link is made (tests)
 */
export function createHubServer({ config, brainFactory, connectAudio, ClientClass, secret, voiceReset, log =(line) => process.stdout.write(`[call-hub] ${String(line).replace(/token=[^\s&"']+/gi, 'token=<redacted>')}\n`), now = Date.now, hubOptions = {} }) {
  const hubSecret = secret ?? resolveHubSecret(config)
  const store = createStore({ dir: config.stateDir, now })
  let hub = null
  let link = null
  const getToken = () => config.gatewayToken
  // one picker for the whole hub (greetings and delegation fillers): a line is never the same twice in a row, across calls too
  const greetingPicker = createFillerPicker({ pools: loadGreetingPools(config.greetingPoolsFile) })

  if (ClientClass) {
    link = createGatewayLink({
      baseUrl: config.gatewayUrl,
      getToken,
      ClientClass,
      onEvent: (params) => hub.handleGatewayEvent(params),
      onRequest: (request) => answerOrDecline((r) => hub.handleGatewayRequest(r), request),
      onLost: () => hub.gatewayLost(),
      log,
    })
  }

  const bffPoster = config.bffEvents ? createBffEventPoster({ ...config.bffEvents, fetchImpl: config.bffEventsFetch, log }) : null
  hub = createCallHub({
    store,
    onCallState: bffPoster ? (summary) => void bffPoster.post(summary) : null,
    gatewayId: config.gatewayId,
    voiceAgents: config.voiceAgents,
    connectAudio: connectAudio ?? createAudioConnector({ baseUrl: config.gatewayUrl, getToken }),
    brainFactory:
      brainFactory ??
      (({ botKey, voiceProfile, ledger, sinks, identity, opener }) =>
        createCallBrain({ botKey, voiceProfile, gateway: link, ledger, sinks, identity, opener, now, greeting: greetingPicker ? { picker: greetingPicker } : null, log: { info: (m) => log(m), warn: (m) => log(m) } })),
    now,
    log,
    greeting: config.greeting !== false,
    wakeWords: config.wakeWords ?? [],
    ...hubOptions,
  })

  const sockets = new Set()

  function answer(res, status, value) {
    res.writeHead(status, { 'content-type': 'application/json', 'cache-control': 'no-store' })
    res.end(JSON.stringify(value))
  }

  /** S27 `POST /call/internal/ring`: create the ring call; the BFF sends the VoIP push only after a 200. */
  async function handleRing(req, res) {
    if (!authenticateInternal(req, { secret: hubSecret })) {
      req.resume()
      log('error unauthorized: ring request refused')
      return answer(res, 403, { ok: false, code: 'unauthorized' })
    }
    if (req.method !== 'POST') {
      req.resume()
      return answer(res, 405, { ok: false, code: 'bad_request' })
    }
    const read = await readBody(req, RING_BODY_LIMIT)
    const parsed = read.ok ? parseRingRequest(read.body) : { ok: false }
    if (!parsed.ok) return answer(res, RING_STATUS[read.code] ?? 400, { ok: false, code: read.code ?? 'bad_request' })
    const result = await hub.ring(parsed.ring)
    if (!result.ok) return answer(res, RING_STATUS[result.code] ?? 503, { ok: false, code: result.code })
    return answer(res, 200, { ok: true, call_id: result.call_id, expires_at: result.expires_at })
  }

  /** S27 `POST /call/internal/end {bot_key?, call_id?}`: the bot hangs up. Same auth as the ring. */
  async function handleEnd(req, res) {
    if (!authenticateInternal(req, { secret: hubSecret })) {
      req.resume()
      log('error unauthorized: end request refused')
      return answer(res, 403, { ok: false, code: 'unauthorized' })
    }
    if (req.method !== 'POST') {
      req.resume()
      return answer(res, 405, { ok: false, code: 'bad_request' })
    }
    const read = await readBody(req, RING_BODY_LIMIT)
    const body = read.ok ? read.body : null
    const botKey = isBotKey(body?.bot_key) ? body.bot_key : undefined
    const callId = typeof body?.call_id === 'string' && body.call_id.length <= 64 && !/[\s\0]/.test(body.call_id) ? body.call_id : undefined
    if (!read.ok || (!botKey && !callId)) return answer(res, RING_STATUS[read.code] ?? 400, { ok: false, code: read.code ?? 'bad_request' })
    const result = hub.endBotCall({ botKey, callId, reason: typeof body?.reason === 'string' ? body.reason : undefined, graceful: true })
    if (!result.ok) return answer(res, 404, { ok: false, code: result.code })
    return answer(res, 200, { ok: true, call_id: result.call_id })
  }

  /** `POST /call/internal/display {bot_key, op: 'show'|'clear', item?}`: strict validation, 404 `not_found` without a live call. */
  async function handleDisplay(req, res) {
    if (!authenticateInternal(req, { secret: hubSecret })) {
      req.resume()
      log('error unauthorized: display request refused')
      return answer(res, 403, { ok: false, code: 'unauthorized' })
    }
    if (req.method !== 'POST') {
      req.resume()
      return answer(res, 405, { ok: false, code: 'bad_request' })
    }
    const read = await readBody(req, DISPLAY_BODY_LIMIT)
    if (!read.ok) return answer(res, RING_STATUS[read.code] ?? 400, { ok: false, code: read.code })
    const body = read.body
    const op = body?.op
    if (!body || typeof body !== 'object' || Array.isArray(body) || !isBotKey(body.bot_key) || !['show', 'clear'].includes(op)) return answer(res, 400, { ok: false, code: 'bad_request' })
    if (Object.keys(body).some((k) => !['bot_key', 'op', 'item'].includes(k))) return answer(res, 400, { ok: false, code: 'bad_request' })
    let item
    if (op === 'show') {
      const checked = validateDisplayItem(body.item)
      if (!checked.ok) return answer(res, 400, { ok: false, code: checked.code })
      item = checked.item
    } else if (body.item !== undefined) {
      return answer(res, 400, { ok: false, code: 'bad_request' })
    }
    const result = hub.display({ botKey: body.bot_key, op, item })
    if (!result.ok) return answer(res, 404, { ok: false, code: result.code })
    return answer(res, 200, { ok: true, call_id: result.call_id })
  }

  /** `POST /call/internal/standby {bot_key, on?}`: the bot's call goes to standby (default on) or back. 404 `not_found` without a live call. */
  async function handleStandby(req, res) {
    if (!authenticateInternal(req, { secret: hubSecret })) {
      req.resume()
      log('error unauthorized: standby request refused')
      return answer(res, 403, { ok: false, code: 'unauthorized' })
    }
    if (req.method !== 'POST') {
      req.resume()
      return answer(res, 405, { ok: false, code: 'bad_request' })
    }
    const read = await readBody(req, RING_BODY_LIMIT)
    if (!read.ok) return answer(res, RING_STATUS[read.code] ?? 400, { ok: false, code: read.code })
    const body = read.body
    if (!body || typeof body !== 'object' || Array.isArray(body) || !isBotKey(body.bot_key)) return answer(res, 400, { ok: false, code: 'bad_request' })
    if (Object.keys(body).some((k) => !['bot_key', 'on'].includes(k)) || (body.on !== undefined && typeof body.on !== 'boolean')) return answer(res, 400, { ok: false, code: 'bad_request' })
    const result = hub.standby({ botKey: body.bot_key, on: body.on ?? true })
    if (!result.ok) return answer(res, 404, { ok: false, code: result.code })
    return answer(res, 200, { ok: true, call_id: result.call_id })
  }

  /**
   * `POST /call/internal/voice-reset {bot_key}`: the bot's voice chat gives up its canonical title on the gateway, so the NEXT
   * call (this hub's or the desktop's) opens a new one. A call in progress is not cut. 404 when the bot has no voice agent here.
   */
  async function handleVoiceReset(req, res) {
    if (!authenticateInternal(req, { secret: hubSecret })) {
      req.resume()
      log('error unauthorized: voice reset request refused')
      return answer(res, 403, { ok: false, code: 'unauthorized' })
    }
    if (req.method !== 'POST') {
      req.resume()
      return answer(res, 405, { ok: false, code: 'bad_request' })
    }
    const read = await readBody(req, RING_BODY_LIMIT)
    const botKey = read.ok && isBotKey(read.body?.bot_key) ? read.body.bot_key : null
    if (!botKey) return answer(res, RING_STATUS[read.code] ?? 400, { ok: false, code: read.code ?? 'bad_request' })
    const profile = config.voiceAgents?.[botKey]
    if (!profile || splitBotKey(botKey).gatewayId !== config.gatewayId) return answer(res, 404, { ok: false, code: 'not_found' })
    const reset = voiceReset ?? ((p) => (link ? resetVoiceChat({ client: link, profile: p, now }) : { ok: false, reason: 'no gateway link' }))
    const result = await reset(profile)
    if (!result?.ok) {
      log(`voice reset failed bot=${botKey}: ${String(result?.reason ?? 'unknown').replace(/token=[^\s&"']+/gi, 'token=<redacted>').slice(0, 160)}`)
      return answer(res, 503, { ok: false, code: 'unavailable' })
    }
    return answer(res, 200, { ok: true, reset: result.reset === true })
  }

  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://localhost')
    if (url.pathname === VOICE_RESET_PATH) {
      handleVoiceReset(req, res).catch((err) => {
        log(`error internal: voice reset failed: ${err?.message ?? err}`)
        if (!res.headersSent) answer(res, 500, { ok: false, code: 'internal' })
      })
      return
    }
    if (url.pathname === STANDBY_PATH) {
      handleStandby(req, res).catch((err) => {
        log(`error internal: standby failed: ${err?.message ?? err}`)
        if (!res.headersSent) answer(res, 500, { ok: false, code: 'internal' })
      })
      return
    }
    if (url.pathname === DISPLAY_PATH) {
      handleDisplay(req, res).catch((err) => {
        log(`error internal: display failed: ${err?.message ?? err}`)
        if (!res.headersSent) answer(res, 500, { ok: false, code: 'internal' })
      })
      return
    }
    if (url.pathname === END_PATH) {
      handleEnd(req, res).catch((err) => {
        log(`error internal: end failed: ${err?.message ?? err}`)
        if (!res.headersSent) answer(res, 500, { ok: false, code: 'internal' })
      })
      return
    }
    if (url.pathname === RING_PATH) {
      handleRing(req, res).catch((err) => {
        log(`error internal: ring failed: ${err?.message ?? err}`)
        if (!res.headersSent) answer(res, 500, { ok: false, code: 'internal' })
      })
      return
    }
    if (req.method === 'GET' && url.pathname === '/call/health' && isLoopbackAddress(req.socket.remoteAddress)) {
      const body = JSON.stringify({ ok: true, ...hub.stats(), gateway: link ? (link.isLive ? 'up' : 'down') : 'none', build: readBuildInfo(config.buildFile ?? '') })
      res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-store' })
      res.end(body)
      return
    }
    res.writeHead(404, { 'content-type': 'application/json' })
    res.end('{"ok":false}')
  })

  server.on('upgrade', (req, socket, head) => {
    let url
    try {
      url = new URL(req.url, 'http://localhost')
    } catch {
      socket.destroy()
      return
    }
    if (url.pathname !== WS_PATH) {
      socket.write('HTTP/1.1 404 Not Found\r\n\r\n')
      socket.destroy()
      return
    }
    const auth = authenticate(req, { secret: hubSecret })
    if (!auth.ok) {
      log('error unauthorized: call socket refused')
      socket.write('HTTP/1.1 403 Forbidden\r\n\r\n')
      socket.destroy()
      return
    }
    const ws = acceptWebSocket(req, socket, head, { maxPayload: 128 * 1024 })
    if (!ws) return
    sockets.add(ws)
    const conn = {
      id: crypto.randomBytes(8).toString('hex'),
      ...auth.client,
      sendJson: (obj) => ws.sendText(JSON.stringify(obj)),
      sendBinary: (buf) => ws.sendBinary(buf),
      get bufferedAmount() {
        return ws.bufferedAmount
      },
      close: (code, reason) => ws.close(code, reason),
    }
    let lastSeen = Date.now()
    let tokens = MSG_BURST
    let refilled = Date.now()
    const ticker = setInterval(() => {
      if (Date.now() - lastSeen > DEAD_AFTER_MS) ws.terminate()
      else ws.ping()
    }, PING_EVERY_MS)
    ticker.unref?.()
    ws.on('pong', () => {
      lastSeen = Date.now()
    })
    ws.on('close', () => {
      clearInterval(ticker)
      sockets.delete(ws)
      hub.detach(conn)
    })
    ws.on('message', (data, isBinary) => {
      lastSeen = Date.now()
      if (isBinary) {
        hub.handleBinary(conn, data)
        return
      }
      const t = Date.now()
      tokens = Math.min(MSG_BURST, tokens + ((t - refilled) / 1000) * MSG_PER_SEC)
      refilled = t
      if (tokens < 1) {
        conn.sendJson(errorFrame('rate_limited'))
        return
      }
      tokens -= 1
      const parsed = parseClientMessage(data)
      if (!parsed.ok) {
        conn.sendJson(errorFrame(parsed.code))
        return
      }
      void hub.handleMessage(conn, parsed.msg)
    })
    const attached = hub.attach(conn)
    if (!attached.ok) {
      conn.sendJson(errorFrame(attached.code))
      ws.close(1013, 'busy')
    }
  })

  let pruneTimer = null
  return {
    server,
    hub,
    store,
    link,
    secret: hubSecret,
    /** Recover calls, connect the gateway link (non-blocking: it retries on its own), listen. */
    async listen(port = config.port, host = config.host) {
      if (host !== '127.0.0.1' && host !== '::1' && host !== 'localhost') throw new Error('the call hub only listens on loopback')
      const recovered = hub.recover()
      log(`recovered: ${recovered.closed} call(s) closed, ${recovered.pruned} pruned`)
      if (link) void link.connect()
      pruneTimer = setInterval(() => hub.prune(), PRUNE_EVERY_MS)
      pruneTimer.unref?.()
      return new Promise((resolve) => server.listen(port, host, () => resolve(server.address())))
    },
    async close() {
      clearInterval(pruneTimer)
      await hub.shutdown()
      link?.close()
      for (const ws of sockets) ws.terminate()
      await new Promise((resolve) => {
        server.close(() => resolve())
        server.closeAllConnections?.()
      })
    },
  }
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)

if (isMain) {
  const config = loadConfig()
  const shared = await import(path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'vendor', 'hermes-shared.mjs'))
  const app = createHubServer({ config, ClientClass: shared.JsonRpcGatewayClient })
  const stop = () => void app.close().then(() => process.exit(0))
  process.on('SIGTERM', stop)
  process.on('SIGINT', stop)
  const addr = await app.listen()
  process.stdout.write(`[call-hub] listening on ${addr.address}:${addr.port} -> ${config.gatewayUrl} (${config.gatewayId})\n`)
}
