/**
 * Box/bff/server.mjs — the phone PWA's box-side Backend-For-Frontend.
 *
 * Responsibilities (phone-client-spec §B/§C):
 *   1. serve the built PWA (SPA fallback + correct manifest/SW headers)
 *   2. authenticated reverse proxy: /api/* (REST) and /api/ws (JSON-RPC WS) and
 *      SSE streams, holding the gateway token the browser never sees
 *   3. POST /bff/presence -> the shared runtime/presence.json heartbeat file
 *   4. POST /bff/link-preview -> server-side SSRF-guarded preview (reused module)
 *   5. Web Push: VAPID + subscribe/unsubscribe/test + presence-gated notifyIfAbsent
 *   6. GET /bff/health
 *
 * Auth (owner decision): a request is accepted only when it arrives from
 * loopback (i.e. via `tailscale serve`) AND carries `Tailscale-User-Login`
 * equal to env `BFF_ALLOWED_LOGIN`. Everything else is 403.
 *
 * Run: `node Box/bff/server.mjs` (env in README). Exports createServer for tests.
 */

import fs from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { createAuditLog } from './audit.mjs'
import {
  HUB_UPSTREAM_PATH,
  createCallSocketLimiter,
  describeCaller,
  hubHeaders,
  matchCallRoute,
  readHubSecretFile,
  resolveCallHub,
} from './call-hub-route.mjs'
import { INTAKE_PATH, INTAKE_SECRET_HEADER, createApnsPush, resolveApns } from './apns-push.mjs'
import { CALL_OWNER_INTAKE_BODY_LIMIT, CALL_OWNER_INTAKE_PATH, DESKTOP_PRESENCE_PATH, PENDING_ACTION_PATTERN, PENDING_PATH, TEST_RING_PATH, VOICE_RESET_BOT_KEY, VOICE_RESET_PATH, VOIP_REGISTER_PATH, createCallOwner, postHubVoiceReset, resolveCallOwner } from './call-owner.mjs'
import { authorizeRequest, isLoopback } from './auth.mjs'
import { GATEWAY_PAIR_PATH, createGatewayPairGuard, verifyGatewayLogin } from './gateway-login.mjs'
import { GATEWAY_REASONS, createGatewayRegistry, isTlsUrl, probeAllGateways, resolveGateways } from './gateways.mjs'
import { createPairing, clearDeviceCookie, timingSafeEqualStr } from './pair.mjs'
import { writePresence, readPresence, freshSurfaces, isDesktopActive } from './presence.mjs'
import { createPusher } from './push.mjs'
import { createWidgetRequests } from './widget-requests.mjs'
import { createSealedPushRelay, resolveSealedPushRelay } from './sealed-push-relay.mjs'
import { DEFAULT_MAX_BYTES, createNodeFetch, proxyRequest } from './proxy.mjs'
import { buildGatewayRoster, buildSnapshot } from './snapshot.mjs'
import { buildLedger, ledgerPageParams } from './ledger.mjs'
import { serveStatic } from './static.mjs'
import { bridgeWebSocket } from './ws-bridge.mjs'

/** A short stable id of one `states` answer (FNV-1a over its JSON), for the long poll's `known`. */
function runningVersion(json) {
  let h = 0x811c9dc5
  for (let i = 0; i < json.length; i++) h = Math.imul(h ^ json.charCodeAt(i), 0x01000193) >>> 0
  return h.toString(16)
}

const DEFAULT_PORT = 8790
/** The deploy step writes this file next to the code (see README, "Deploy truth"); health reports it. */
const DEFAULT_BUILD_FILE = path.join(path.dirname(fileURLToPath(import.meta.url)), 'build.json')
/** The WebSocket paths the upgrade handler bridges (bare, or behind `/gw/<id>`). */
const UPGRADE_PATHS = new Set(['/api/ws', '/api/display/ws'])
/**
 * Grok Live's relay on the box (`Tools/hermes-bot-grok-live`): the box's own gateway only (bare, or `/gw/<default id>`),
 * since the plugin and the xAI sign-in live there. Same auth and token injection as the sockets above.
 */
export const GROK_LIVE_SOCKET_PATH = '/api/plugins/hermes-bot-grok-live/socket'
const BUILD_SHA_PATTERN = /^[0-9a-f]{7,64}$/
export const STATUS_MAX_PER_MIN = 120
const STATUS_WINDOW_MS = 60_000
const JSON_BODY_LIMIT = 64 * 1024

/** The closed error vocabulary (S07 R8): code -> HTTP status and the only message a caller ever sees. */
export const ERROR_TABLE = {
  bad_request: [400, 'The request could not be understood.'],
  unauthorized: [403, 'You are not allowed to do that.'],
  forbidden: [403, 'You are not allowed to do that.'],
  invalid_pairing_token: [403, 'invalid or expired pairing token'],
  not_found: [404, 'That was not found.'],
  method_not_allowed: [405, 'That method is not allowed.'],
  too_large: [413, 'That is too large.'],
  rate_limited: [429, 'Too many attempts. Try again in a minute.'],
  internal: [500, 'Something went wrong on the server.'],
  gateway_unavailable: [502, 'The server could not reach the gateway.'],
  snapshot_unavailable: [502, 'The snapshot is not available right now.'],
  gateway_token_missing: [503, 'The server is not configured to reach the gateway.'],
}
const MSG_REVOKE_SELF = 'A device may only revoke itself.'
const MSG_NEEDS_DESKTOP = 'This action needs the desktop.'
const MSG_NEEDS_DEVICE = 'This action needs a paired device.'
const INTAKE_BODY_LIMIT = 16 * 1024
const MSG_BAD_ORIGIN = 'This request did not come from the app.'
const MUTATING_METHODS = new Set(['POST', 'DELETE', 'PUT', 'PATCH'])
const PLACEHOLDER_LINE = '[bff] ERROR: gateway token looks like an unexpanded placeholder; set HERMES_GATEWAY_TOKEN to a real value.'
const NO_TOKEN_LINE = '[bff] ERROR: no usable gateway token; set HERMES_GATEWAY_TOKEN (or HERMES_DASHBOARD_SESSION_TOKEN).'

/**
 * A token string that still contains a `${VAR}` / `$VAR` reference is an
 * unexpanded systemd placeholder, NOT a real credential. Attaching it is worse
 * than attaching nothing (the gateway answers 401 and the failure looks like a
 * proxy bug), so treat it as absent and fail closed.
 */
export function looksUnexpanded(value) {
  return typeof value === 'string' && /\$\{?[A-Za-z_][A-Za-z0-9_]*\}?/.test(value)
}

/**
 * Resolve the gateway token. `HERMES_GATEWAY_TOKEN` wins when it holds a real
 * value; because systemd's `Environment=` does NOT expand variables that come
 * from an `EnvironmentFile=`, a unit that writes
 * `Environment=HERMES_GATEWAY_TOKEN=${HERMES_DASHBOARD_SESSION_TOKEN}` leaves
 * the literal placeholder in the process env. Fall back to the underlying
 * `HERMES_DASHBOARD_SESSION_TOKEN` so the BFF works with either wiring.
 */
export function resolveGatewayToken(env = process.env) {
  const direct = env.HERMES_GATEWAY_TOKEN
  if (direct && !looksUnexpanded(direct)) return direct
  const fallback = env.HERMES_DASHBOARD_SESSION_TOKEN
  if (fallback && !looksUnexpanded(fallback)) return fallback
  return ''
}

/**
 * `{sha, builtAt}` from the deploy step's build file, or null when the file is absent or malformed.
 * Never throws and never echoes anything but the two validated fields.
 */
export function readBuildInfo(file) {
  try {
    const raw = JSON.parse(fs.readFileSync(file, 'utf8'))
    const sha = typeof raw?.sha === 'string' ? raw.sha.trim().toLowerCase() : ''
    if (!BUILD_SHA_PATTERN.test(sha)) return null
    const builtAt = typeof raw.builtAt === 'string' ? raw.builtAt.slice(0, 40) : null
    return { sha, builtAt }
  } catch {
    return null
  }
}

function stdoutLog(line) {
  process.stdout.write(`${String(line).replace(/token=[^\s&"']+/gi, 'token=<redacted>')}\n`)
}

export function loadConfig(env = process.env, { log = stdoutLog } = {}) {
  const hermesHome = env.HERMES_HOME || path.join(os.homedir(), '.hermes')
  const gatewayToken = resolveGatewayToken(env)
  // S08: the gateway list. With BFF_GATEWAYS unset this is exactly today's single gateway.
  const gateways = resolveGateways(env, log)
  const stateDir = env.BFF_STATE_DIR || path.join(hermesHome, 'runtime', 'bff')
  const config = {
    port: Number(env.BFF_PORT || DEFAULT_PORT),
    host: env.BFF_HOST || '127.0.0.1',
    gateways,
    gatewayUrl: gateways[0].url,
    gatewayToken,
    gatewayTokenPlaceholder:
      !gatewayToken && (looksUnexpanded(env.HERMES_GATEWAY_TOKEN) || looksUnexpanded(env.HERMES_DASHBOARD_SESSION_TOKEN)),
    allowedLogin: env.BFF_ALLOWED_LOGIN || '',
    publicHost: env.BFF_PUBLIC_HOST || '',
    staticDir: env.BFF_STATIC_DIR || '',
    stateDir,
    hermesHome,
    maxBytes: DEFAULT_MAX_BYTES,
    buildFile: env.BFF_BUILD_FILE || DEFAULT_BUILD_FILE,
    // S19: the call hub route. Unset BFF_CALL_HUB_URL = route disabled.
    callHub: resolveCallHub(env, { log, defaultGatewayId: gateways[0].id }),
    // S22: APNs push. Unset = disabled: the routes and the intake answer 404 and nothing is written.
    apns: resolveApns(env, { log, stateDir }),
    sealedPush: resolveSealedPushRelay(env, { log }),
  }
  // S27: the bot calls the owner (needs APNs too). Unset BFF_CALL_OWNER = every route 404.
  config.callOwner = resolveCallOwner(env, { log, hubGatewayId: config.callHub.enabled ? config.callHub.gatewayId : gateways[0].id })
  return config
}

function sendJson(res, status, value) {
  const body = JSON.stringify(value)
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'content-length': Buffer.byteLength(body),
    'cache-control': 'no-store',
  })
  res.end(body)
}

/** Write the stable envelope. The detail goes to the log only, never to the caller. */
function sendErrorWith(log, res, code, { message, detail } = {}) {
  const [status, generic] = ERROR_TABLE[code] ?? ERROR_TABLE.internal
  log(`error ${code}: ${detail ?? generic}`)
  sendJson(res, status, { ok: false, error: { code, message: message ?? generic } })
}

/** Map any thrown error to a safe code. Raw `err.message` is only ever logged. */
function codeForError(err) {
  if (err?.status === 400) return 'bad_request'
  if (err?.status === 413) return 'too_large'
  return 'gateway_unavailable'
}

async function readJsonBody(req, maxBytes) {
  const chunks = []
  let bytes = 0
  for await (const chunk of req) {
    bytes += chunk.length
    if (bytes > maxBytes) {
      const err = new Error('body too large')
      err.status = 413
      throw err
    }
    chunks.push(chunk)
  }
  if (!chunks.length) return {}
  try {
    return JSON.parse(Buffer.concat(chunks).toString('utf8'))
  } catch {
    const err = new Error('invalid json')
    err.status = 400
    throw err
  }
}

export function createServer(config = loadConfig()) {
  const defaultLog = (msg) => {
    // Defensive redaction: never let a `token=<value>` ever reach the log line.
    const safe = String(msg).replace(/token=[^\s&"']+/gi, 'token=<redacted>')
    process.stdout.write(safe.startsWith('[bff]') ? `${safe}\n` : `[bff] ${safe}\n`)
  }
  const log = config.log ?? defaultLog

  const pusher = createPusher({
    stateDir: config.stateDir,
    hermesHome: config.hermesHome,
    fetchImpl: config.fetchImpl,
    sendImpl: config.sendImpl,
  })
  const pairing = createPairing({
    stateDir: config.stateDir,
    now: config.now,
  })
  // Hermes Neo pairs by its gateway login; refused logins are counted (gateway-login.mjs)
  const gatewayPairGuard = createGatewayPairGuard({ now: config.now })
  if (pairing.migrated) log(`devices hashed: ${pairing.migrated} record(s) migrated to secretHash`)
  if (pairing.migrationFailed) log('error internal: devices.json could not be migrated to hashed ids; legacy devices must pair again')
  const audit = createAuditLog({ stateDir: config.stateDir, now: config.now })
  // S08: every gateway the BFF fronts. A config without a list (older callers, tests) is one gateway.
  const gatewayList = config.gateways ?? [{ id: 'oracle', label: 'Oracle', url: config.gatewayUrl }]
  const registry = createGatewayRegistry({ gateways: gatewayList, tokenFallback: config.gatewayToken ?? '' })
  const defaultGateway = registry.defaultGateway
  // Upstream calls use a transport that can set Host (global fetch cannot); verification stays on.
  const upstreamFetch = config.fetchImpl ?? createNodeFetch({ ca: config.gatewayCa })
  // S22: APNs push. A disabled config yields an inert object (no files, no timers, every route 404).
  const apns = createApnsPush({
    config: config.apns,
    stateDir: config.stateDir,
    log,
    now: config.now,
    client: config.apnsClient,
    authorityFor: config.apnsAuthorityFor,
    // Phone alerts: only the desktop's activity silences them; the phone hides its own banner in front.
    presenceFresh: () => isDesktopActive(readPresence(config.hermesHome), (config.now ?? Date.now)()),
    probe: () => probeAllGateways(registry.entries, { fetchImpl: upstreamFetch }),
    liveHandles: () => pairing.listDevices().map((d) => d.id),
  })
  // Widget questions join the request Live Activity: read from the widget store, as Needs You reads them.
  const widgetRequests = apns.enabled
    ? createWidgetRequests({ hermesHome: config.hermesHome, intake: (event) => apns.intake(event), now: config.now, log })
    : null
  let sealedPushRelay
  if (config.sealedPush && apns.enabled) {
    try {
      sealedPushRelay = createSealedPushRelay({
        topics: config.apns.topics ?? [config.apns.topic], stateDir: config.stateDir, send: apns.sendSealedPush, now: config.now, log,
      })
    } catch {
      log('sealed push relay disabled: installation state could not be read')
    }
  } else if (config.sealedPush) {
    log('sealed push relay disabled: APNs is not configured')
  }
  // S27: VoIP token and the ring path. Disabled unless APNs is on AND BFF_CALL_OWNER is set (every route 404).
  const callOwner = createCallOwner({
    config: config.callOwner,
    apns,
    callHub: config.callHub,
    // the hub secret is read lazily from its file, like the call socket route does (declared below)
    hubSecret: () => currentHubSecret(),
    hubRing: config.hubRingImpl,
    hubEnd: config.hubEndImpl,
    stateDir: config.stateDir,
    desktopFresh: () => freshSurfaces(readPresence(config.hermesHome), (config.now ?? Date.now)()).includes('desktop'),
    log,
    now: config.now,
  })
  const tokenMissingFor = (gateway) => !gateway.token
  const isDefaultTokenMissing = () => tokenMissingFor(defaultGateway)
  config.gatewayTokenMissing = isDefaultTokenMissing()

  /** Log the token state of every gateway: the named line for the default, one line per extra. Never a value. */
  function logGatewayTokens() {
    if (!isDefaultTokenMissing()) log('gateway token loaded')
    else log(config.gatewayTokenPlaceholder ? PLACEHOLDER_LINE : NO_TOKEN_LINE)
    for (const gateway of registry.entries.slice(1)) {
      if (tokenMissingFor(gateway)) log(`[bff] ERROR: no usable token for gateway ${gateway.id}; check its tokenFile.`)
      else log(`gateway token loaded (${gateway.id})`)
    }
  }
  logGatewayTokens()

  /** Re-read every token file (SIGHUP): rotation without a restart. */
  function reloadGatewayTokens() {
    registry.reload()
    config.gatewayTokenMissing = isDefaultTokenMissing()
    logGatewayTokens()
    hubSecret = config.callHub?.secret || '' // re-read from the hub's file on the next call upgrade
    apns.reloadKey?.()
  }

  /** Split `/gw/<id>/api/...` into the gateway id and the `/api/...` remainder, else null. */
  function parseGatewayRoute(pathname) {
    const match = /^\/gw\/([^/]+)(\/api(?:\/.*)?)$/.exec(pathname)
    if (!match) return null
    let id
    try {
      id = decodeURIComponent(match[1])
    } catch {
      id = ''
    }
    return { id, rest: match[2] }
  }

  const sendError = (res, code, options) => sendErrorWith(log, res, code, options)
  const clock = () => (config.now ?? Date.now)()
  const statusHits = []
  const statusMax = config.statusMaxPerMin ?? STATUS_MAX_PER_MIN

  function statusRateLimited() {
    const at = clock()
    while (statusHits.length && at - statusHits[0] > STATUS_WINDOW_MS) statusHits.shift()
    if (statusHits.length >= statusMax) return true
    statusHits.push(at)
    return false
  }

  /**
   * The paired device behind a request: the `bff_device` cookie, else `Authorization: Bearer <deviceToken>`.
   * Same rule for both: a wrong or revoked credential is simply "no device", so the request then needs
   * tailnet identity (and is refused with the closed envelope without it).
   */
  function resolveDevice(req) {
    return pairing.authFromCookie(req.headers.cookie) ?? pairing.authFromBearer(req.headers)
  }

  /** The device behind a cookie, used only to NAME an already-authorized upgrade (never to authorize it). */
  function resolveCookieDevice(req) {
    return pairing.authFromCookie(req.headers.cookie)
  }

  /** Open upgraded sockets by device handle, so revoking a device can close them (S18 R2). */
  const deviceSockets = new Map()

  function trackDeviceSocket(handle, socket) {
    const set = deviceSockets.get(handle) ?? new Set()
    set.add(socket)
    deviceSockets.set(handle, set)
    socket.on('close', () => {
      set.delete(socket)
      if (!set.size) deviceSockets.delete(handle)
    })
  }

  function closeDeviceSockets(handle) {
    for (const socket of deviceSockets.get(handle) ?? []) socket.destroy()
  }

  /** `Origin`, when present, must be this app's own https origin (S07 R10d). */
  function originMatches(req) {
    const origin = req.headers.origin
    if (origin === undefined) return true
    try {
      const parsed = new URL(String(origin))
      if (parsed.protocol !== 'https:') return false
      const allowed = [config.publicHost, req.headers.host].filter(Boolean).map((h) => String(h).toLowerCase())
      return allowed.includes(parsed.host.toLowerCase())
    } catch {
      return false
    }
  }

  const handler = async (req, res) => {
    let url
    try {
      url = new URL(req.url, 'http://localhost')
    } catch {
      sendError(res, 'bad_request', { detail: 'unparseable request url' })
      return
    }

    // Health is reachable from loopback without an identity header (systemd
    // ExecCondition / probes). Never from a non-loopback peer.
    if (url.pathname === '/bff/health') {
      if (!isLoopback(req.socket.remoteAddress)) {
        sendError(res, 'unauthorized', { detail: 'health from a non-loopback peer' })
        return
      }
      sendJson(res, 200, {
        ok: true,
        uptime: Math.round(process.uptime()),
        gateway: config.gatewayUrl,
        gatewayToken: isDefaultTokenMissing() ? 'missing' : 'present',
        presence: readPresence(config.hermesHome),
        pushSubscriptions: pusher.list().length,
        build: readBuildInfo(config.buildFile ?? DEFAULT_BUILD_FILE),
        callHub: config.callHub?.enabled ? 'enabled' : 'disabled',
        apns: apns.enabled ? 'enabled' : 'disabled',
      })
      return
    }

    // S22: the loopback intake for request and call events (the box plugin and the call hub). 404 while APNs
    // is off. It needs loopback AND the shared secret, and refuses anything that came through `tailscale
    // serve` (which also arrives from loopback but carries the tailnet identity headers).
    if (url.pathname === INTAKE_PATH) {
      if (!apns.enabled) {
        sendError(res, 'not_found', { detail: `${req.method} ${url.pathname}` })
        return
      }
      if (req.method !== 'POST') {
        sendError(res, 'method_not_allowed', { detail: `${req.method} ${url.pathname}` })
        return
      }
      const viaServe = Boolean(req.headers['tailscale-user-login'] || req.headers['x-forwarded-for'])
      if (!isLoopback(req.socket.remoteAddress) || viaServe || !apns.secretMatches(req.headers[INTAKE_SECRET_HEADER])) {
        audit.record('push.intake.refuse', { reason: viaServe ? 'proxied' : 'unauthorized' })
        sendError(res, 'unauthorized', { detail: 'push intake refused' })
        return
      }
      let body
      try {
        body = await readJsonBody(req, INTAKE_BODY_LIMIT)
      } catch (err) {
        sendError(res, codeForError(err), { detail: String(err?.message ?? err) })
        return
      }
      const result = await apns.intake(body)
      if (!result.ok) {
        sendError(res, 'bad_request', { detail: `push intake rejected: ${result.reason}` })
        return
      }
      // S27: the call hub's ring outcome decides the desktop fallback (a phone ring that ended no_answer)
      if (callOwner.enabled) await callOwner.onCallEvent(body)
      sendJson(res, 200, { ok: true })
      return
    }

    // S27 R9: the bot plugin asks to call the owner or hang up. Same rules as the push intake (loopback, the
    // intake secret, never through `tailscale serve`); 404 while call-owner is off. Answers `{decision}` at once.
    // Neither the reason nor the opener is logged or audited.
    if (url.pathname === CALL_OWNER_INTAKE_PATH) {
      if (!callOwner.enabled) {
        sendError(res, 'not_found', { detail: `${req.method} ${url.pathname}` })
        return
      }
      if (req.method !== 'POST') {
        sendError(res, 'method_not_allowed', { detail: `${req.method} ${url.pathname}` })
        return
      }
      const viaServe = Boolean(req.headers['tailscale-user-login'] || req.headers['x-forwarded-for'])
      if (!isLoopback(req.socket.remoteAddress) || viaServe || !apns.secretMatches(req.headers[INTAKE_SECRET_HEADER])) {
        audit.record('call_owner.intake.refuse', { reason: viaServe ? 'proxied' : 'unauthorized' })
        sendError(res, 'unauthorized', { detail: 'call owner intake refused' })
        return
      }
      let body
      try {
        body = await readJsonBody(req, CALL_OWNER_INTAKE_BODY_LIMIT)
      } catch (err) {
        sendError(res, codeForError(err), { detail: String(err?.message ?? err) })
        return
      }
      const result = await callOwner.handleIntake(body)
      audit.record('call_owner.request', { source: 'plugin', kind: body?.kind === 'end_call' ? 'end_call' : 'call_owner', urgency: body?.urgency === 'urgent' ? 'urgent' : 'checkin', decision: result.decision.split(':')[0] })
      sendJson(res, 200, result)
      return
    }

    // Pairing: redeem is reachable WITHOUT identity — the one-time token IS the
    // credential — but only from loopback, i.e. through `tailscale serve`.
    if (url.pathname === '/bff/pair/redeem' && req.method === 'POST') {
      if (!isLoopback(req.socket.remoteAddress)) {
        sendError(res, 'unauthorized', { detail: 'redeem from a non-loopback peer' })
        return
      }
      let body
      try {
        body = await readJsonBody(req, JSON_BODY_LIMIT)
      } catch (err) {
        sendError(res, codeForError(err), { detail: String(err?.message ?? err) })
        return
      }
      const host = config.publicHost || req.headers.host
      const result = pairing.redeem({ token: body.token, deviceLabel: body.deviceLabel, host, client: body.client })
      if (!result.ok) {
        const limited = result.status === 429
        audit.record('pair.redeem.fail', { reason: limited ? 'rate_limited' : 'invalid_or_expired' })
        sendError(res, limited ? 'rate_limited' : 'invalid_pairing_token', { detail: result.reason })
        return
      }
      audit.record('pair.redeem.ok', { deviceId6: result.device.id.slice(0, 6) })
      log(`pair redeem ok device=${result.device.id.slice(0, 6)}`)
      if (result.deviceToken) audit.record('device.token.issue', { deviceId6: result.device.id.slice(0, 6) })
      res.setHeader('Set-Cookie', result.cookie)
      // The device token is returned once, here, and never again.
      sendJson(res, 200, {
        ok: true,
        device: { id: result.device.id, label: result.device.label },
        ...(result.deviceToken ? { deviceToken: result.deviceToken } : {}),
      })
      return
    }

    // Pairing by the caller's own gateway login (Hermes Neo): no one-time code; the default gateway is asked
    // whether the forwarded session token / session cookies are a valid login. Loopback only, like redeem.
    if (url.pathname === GATEWAY_PAIR_PATH && req.method === 'POST') {
      if (!isLoopback(req.socket.remoteAddress)) {
        req.resume()
        sendError(res, 'unauthorized', { detail: 'gateway pairing from a non-loopback peer' })
        return
      }
      if (!gatewayPairGuard.allowed()) {
        req.resume()
        audit.record('pair.gateway.fail', { reason: 'rate_limited' })
        sendError(res, 'rate_limited', { detail: 'too many refused gateway logins' })
        return
      }
      let body
      try {
        body = await readJsonBody(req, JSON_BODY_LIMIT)
      } catch (err) {
        sendError(res, codeForError(err), { detail: String(err?.message ?? err) })
        return
      }
      const verdict = await verifyGatewayLogin({ gatewayUrl: defaultGateway.url, headers: req.headers, fetchImpl: config.gatewayLoginFetch })
      if (!verdict.ok) {
        if (verdict.reason !== 'unavailable') gatewayPairGuard.fail()
        audit.record('pair.gateway.fail', { reason: verdict.reason })
        // diagnosable without a value: which cookie NAMES and whether a token header arrived
        if (verdict.reason === 'no_credential') {
          const names = String(req.headers.cookie ?? '').split(';').map((c) => c.split('=')[0].trim()).filter(Boolean).slice(0, 12)
          log(`pair gateway no credential: cookies=[${names.join(',')}] token_header=${typeof req.headers['x-hermes-session-token'] === 'string'}`)
        }
        sendError(res, verdict.reason === 'unavailable' ? 'gateway_unavailable' : 'unauthorized', { detail: `gateway login ${verdict.reason}` })
        return
      }
      const result = pairing.mintForGateway({ deviceLabel: body?.deviceLabel, host: config.publicHost || req.headers.host })
      audit.record('pair.gateway.ok', { deviceId6: result.device.id.slice(0, 6) })
      audit.record('device.token.issue', { deviceId6: result.device.id.slice(0, 6) })
      log(`pair gateway ok device=${result.device.id.slice(0, 6)}`)
      sendJson(res, 200, { ok: true, device: { id: result.device.id, label: result.device.label }, deviceToken: result.deviceToken })
      return
    }

    // Paired status: reached WITH OR WITHOUT identity, and answered from the device cookie ALONE.
    // A tailnet identity is NOT pairing — every tailnet device passes identity auth, paired or not —
    // so this is the only honest door the PWA may use to decide "paired". Both true and false are
    // 200 (never 401), so "not paired" can never be mistaken for an auth failure. Only the first 6
    // chars of the device id are ever returned; the full id stays server-side.
    if (url.pathname === '/bff/pair/status' && req.method === 'GET') {
      if (!isLoopback(req.socket.remoteAddress)) {
        sendError(res, 'unauthorized', { detail: 'status from a non-loopback peer' })
        return
      }
      if (statusRateLimited()) {
        sendError(res, 'rate_limited', { detail: 'pair/status window cap reached' })
        return
      }
      const device = resolveDevice(req)
      sendJson(res, 200, {
        ok: true,
        paired: Boolean(device),
        deviceId: device ? device.id.slice(0, 6) : null,
      })
      return
    }

    const identity = authorizeRequest(req, { allowedLogin: config.allowedLogin })
    const device = resolveDevice(req)
    if (!identity.ok && !device) {
      sendError(res, 'unauthorized', { detail: identity.reason })
      return
    }
    // "The desktop" is tailnet identity WITHOUT a device cookie. A paired phone on the same tailnet
    // login also carries the identity header, but its cookie marks it as a device, so it keeps the
    // restricted device rights (self revoke only, no push test).
    const isDesktop = identity.ok && !device

    if (MUTATING_METHODS.has(req.method) && !originMatches(req)) {
      sendError(res, 'forbidden', {
        message: MSG_BAD_ORIGIN,
        detail: `origin mismatch (${String(req.headers.origin).slice(0, 80)}) on ${req.method} ${url.pathname}`,
      })
      return
    }

    try {
      if (url.pathname === '/bff/pair/create') {
        if (req.method !== 'POST') {
          sendError(res, 'method_not_allowed', { detail: `${req.method} ${url.pathname}` })
          return
        }
        if (!identity.ok) {
          sendError(res, 'forbidden', { message: MSG_NEEDS_DESKTOP, detail: 'pair/create without tailnet identity' })
          return
        }
        const host = config.publicHost || req.headers.host
        const issued = pairing.create({ host })
        audit.record('pair.create', { expiresAt: issued.expiresAt })
        log('pair create issued') // never the URL/token
        sendJson(res, 200, { ok: true, url: issued.url, expiresAt: issued.expiresAt })
        return
      }

      if (url.pathname === '/bff/pair/disconnect' && req.method === 'POST') {
        // Cookie-authenticated: a caller can only disconnect the device its own cookie names.
        const result = device ? pairing.revoke(device.id) : { ok: false, revoked: 0 }
        if (device) apns.removeDevice?.(device.id)
        res.setHeader('Set-Cookie', clearDeviceCookie())
        if (device) closeDeviceSockets(device.id)
        if (device) {
          audit.record('device.revoke', {
            actor: `device:${device.id.slice(0, 6)}`,
            target6: device.id,
            revoked: result.revoked,
          })
        }
        log(`pair disconnect revoked=${result.revoked}`)
        sendJson(res, 200, { ok: true, revoked: result.revoked })
        return
      }

      if (url.pathname === '/bff/devices' && req.method === 'GET') {
        // The desktop sees every device; a paired phone sees only itself (its own id is its credential).
        const visible = isDesktop ? pairing.listDevices() : [device]
        const devices = visible.map((d) => ({
          id: d.id,
          label: d.label,
          createdAt: d.createdAt,
          lastSeenAt: d.lastSeenAt,
        }))
        sendJson(res, 200, { ok: true, devices })
        return
      }

      if (url.pathname.startsWith('/bff/devices/') && req.method === 'DELETE') {
        let id
        try {
          id = decodeURIComponent(url.pathname.slice('/bff/devices/'.length))
        } catch {
          sendError(res, 'bad_request', { detail: 'undecodable device id' })
          return
        }
        if (!isDesktop && !timingSafeEqualStr(device.id, id)) {
          sendError(res, 'forbidden', {
            message: MSG_REVOKE_SELF,
            detail: `device ${device.id.slice(0, 6)} tried to revoke another device`,
          })
          return
        }
        const result = pairing.revoke(id)
        apns.removeDevice?.(id)
        closeDeviceSockets(id)
        audit.record('device.revoke', {
          actor: isDesktop ? 'desktop' : `device:${device.id.slice(0, 6)}`,
          target6: id,
          revoked: result.revoked,
        })
        if (!isDesktop) res.setHeader('Set-Cookie', clearDeviceCookie())
        sendJson(res, 200, { ok: true, revoked: result.revoked })
        return
      }

      if (url.pathname === '/bff/ledger' || url.pathname === '/bff/ledger/history') {
        if (req.method !== 'GET') {
          sendError(res, 'method_not_allowed')
          return
        }
        const history = url.pathname === '/bff/ledger/history'
        const page = history ? ledgerPageParams(url.searchParams) : null
        if (history && page === null) {
          sendError(res, 'bad_request', { detail: 'invalid ledger page parameters' })
          return
        }
        sendJson(res, 200, await buildLedger(registry.entries, { fetchImpl: upstreamFetch, page, ca: config.gatewayCa }))
        return
      }

      if (url.pathname === '/bff/snapshot' && req.method === 'GET') {
        // The phone's bootstrap read. Identity OR device cookie (both were checked above). Built from
        // the gateway's own REST doors; a gateway hiccup answers 502 so the client can fall back to
        // `/api/profiles` rather than mistake HTML for a snapshot.
        try {
          // The legacy fields stay the default gateway's (a failed default read is still the 502 above).
          // `roster` is additive (S18 R9): every other gateway is read concurrently and can only
          // degrade to its own offline/error entry, never fail the snapshot.
          const [snap, others] = await Promise.all([
            buildSnapshot({
              gatewayUrl: defaultGateway.url,
              hostHeader: defaultGateway.host,
              token: defaultGateway.token,
              gatewayId: defaultGateway.id,
              gatewayLabel: defaultGateway.label,
              fetchImpl: upstreamFetch,
              serveBaseURL: config.publicHost ? `https://${config.publicHost}` : null,
            }),
            Promise.all(registry.entries.slice(1).map((entry) => buildGatewayRoster(entry, { fetchImpl: upstreamFetch }))),
          ])
          const defaultEntry = {
            id: defaultGateway.id,
            label: defaultGateway.label,
            mode: 'live',
            reason: GATEWAY_REASONS.live,
            botCount: snap.profiles.length,
            profiles: snap.profiles.map((row) => ({ ...row, gatewayId: defaultGateway.id })),
          }
          const entries = [defaultEntry, ...others]
          sendJson(res, 200, {
            ...snap,
            roster: {
              gateways: entries.map(({ profiles, ...gateway }) => gateway),
              profiles: entries.flatMap((entry) => entry.profiles),
            },
          })
        } catch (err) {
          sendError(res, 'snapshot_unavailable', { detail: `snapshot failed: ${String(err?.message ?? err)}` })
        }
        return
      }

      if (url.pathname === '/bff/running' && req.method === 'GET') {
        // The home's per-bot "working" signal: the bots whose Hermes process reports a running turn
        // (`running.state`, the Live Activity's own source). Keys only.
        // Long poll: `?known=<version>&wait=<s>` answers the moment `states` differs from `known` (or after
        // `wait`, max 20 s). A 1.5 s timer made the speaking edge land up to 1.5 s late on every surface.
        const statesNow = () => JSON.stringify(apns.botStates?.() ?? {})
        const known = url.searchParams.get('known')
        const waitS = Math.min(20, Math.max(0, Number(url.searchParams.get('wait')) || 0))
        if (known !== null && waitS > 0) {
          const until = Date.now() + waitS * 1000
          let gone = false
          req.on('close', () => { gone = true })
          while (!gone && Date.now() < until && runningVersion(statesNow()) === known) await new Promise((r) => setTimeout(r, 50))
          if (gone) return
        }
        sendJson(res, 200, {
          version: runningVersion(statesNow()),
          bots: apns.runningBots?.() ?? [],
          // A subset of `bots`: the turn has no tool in flight, so the model is writing the reply. The home
          // cards use it for the speaking look; an older client ignores the field.
          speaking: apns.speakingBots?.() ?? [],
          rows: apns.runningDetail?.() ?? [],
          // The one state model: { [botKey]: { state: thinking|speaking|waiting, since } }; absent = idle.
          states: apns.botStates?.() ?? {},
        })
        return
      }

      if (url.pathname === '/bff/presence' && req.method === 'POST') {
        const body = await readJsonBody(req, JSON_BODY_LIMIT)
        if (!['desktop', 'phone'].includes(body.surface) || typeof body.active !== 'boolean') {
          sendError(res, 'bad_request', { detail: 'presence expects {surface:"desktop"|"phone", active:boolean}' })
          return
        }
        const doc = writePresence(config.hermesHome, body.surface, body.active)
        log(`presence ${body.surface}=${body.active}`)
        // S25: a paired phone's beat also says whether its app drives its own bubble right now
        if (body.surface === 'phone' && device?.id) apns.devicePresence?.(device.id, body.active)
        sendJson(res, 200, { ok: true, presence: doc })
        return
      }

      if (url.pathname === '/bff/push/vapid' && req.method === 'GET') {
        sendJson(res, 200, { ok: true, publicKey: pusher.publicKey })
        return
      }

      if (url.pathname === '/bff/push/subscribe' && req.method === 'POST') {
        const body = await readJsonBody(req, JSON_BODY_LIMIT)
        const result = pusher.subscribe(body.subscription ?? body)
        if (!result.ok) {
          sendError(res, 'bad_request', { detail: `push subscribe rejected: ${result.reason}` })
          return
        }
        sendJson(res, 200, result)
        return
      }

      if (url.pathname === '/bff/push/unsubscribe' && req.method === 'POST') {
        const body = await readJsonBody(req, JSON_BODY_LIMIT)
        const result = pusher.unsubscribe(body.endpoint)
        sendJson(res, 200, result)
        return
      }

      if (url.pathname === '/bff/push/test' && req.method === 'POST') {
        if (!isDesktop) {
          sendError(res, 'forbidden', { message: MSG_NEEDS_DESKTOP, detail: 'push/test from a device cookie' })
          return
        }
        // Fixed text only: nothing the caller sends can reach a subscriber's lock screen.
        const result = await pusher.sendTest('Hermes Bot', 'Test notification')
        audit.record('push.test', { attempted: result.attempted, sent: result.sent })
        sendJson(res, 200, { ok: true, sent: result.sent, attempted: result.attempted })
        return
      }

      // S27: the live rings, for the desktop to join (it has no incoming-call UI yet). Any authenticated caller.
      if (url.pathname === PENDING_PATH) {
        req.resume()
        if (!callOwner.enabled || !callOwner.canRing) {
          sendError(res, 'not_found', { detail: `${req.method} ${url.pathname}` })
          return
        }
        if (req.method !== 'GET') {
          sendError(res, 'method_not_allowed', { detail: `${req.method} ${url.pathname}` })
          return
        }
        // the opener (what the bot wants to say) goes only to the desktop (tailnet identity, no device cookie)
        sendJson(res, 200, { rings: callOwner.pendingRings({ withOpener: isDesktop }) })
        return
      }

      // The desktop took or refused a ring: the hub ring ends (answered_elsewhere / declined) and the Mac runs its
      // own voice call with the bot. Nothing is joined here. The opener is returned to the desktop only.
      const pendingAction = PENDING_ACTION_PATTERN.exec(url.pathname)
      if (pendingAction) {
        req.resume()
        if (!callOwner.enabled || !callOwner.canRing) {
          sendError(res, 'not_found', { detail: `${req.method} ${url.pathname}` })
          return
        }
        if (req.method !== 'POST') {
          sendError(res, 'method_not_allowed', { detail: `${req.method} ${url.pathname}` })
          return
        }
        const result = await callOwner.resolveRing(pendingAction[1], pendingAction[2])
        audit.record('call_owner.ring.resolve', { action: pendingAction[2], ok: result.ok })
        if (!result.ok) {
          sendError(res, result.code === 'not_found' ? 'not_found' : 'gateway_unavailable', { detail: `ring ${result.code}` })
          return
        }
        sendJson(res, 200, { ok: true, bot_key: result.bot_key, bot_name: result.bot_name, ...(isDesktop && result.opener ? { opener: result.opener } : {}) })
        return
      }

      // The desktop app's own heartbeat for the fallback ring (memory only: not the Telegram/push presence file).
      if (url.pathname === DESKTOP_PRESENCE_PATH) {
        const body = req.method === 'POST' ? await readJsonBody(req, JSON_BODY_LIMIT) : (req.resume(), null)
        if (!callOwner.enabled || !callOwner.canRing) {
          sendError(res, 'not_found', { detail: `${req.method} ${url.pathname}` })
          return
        }
        if (req.method !== 'POST' || typeof body?.active !== 'boolean') {
          sendError(res, 'bad_request', { detail: 'desktop presence expects POST {active:boolean}' })
          return
        }
        callOwner.setDesktopPresent(body.active)
        sendJson(res, 200, { ok: true })
        return
      }

      // `/voice-new`: the next call of this bot starts a fresh voice chat (the hub sets the old one aside on the gateway, where the
      // desktop's own voice agent reads it too). Any authenticated caller (a paired device or the desktop); needs the call hub route.
      if (url.pathname === VOICE_RESET_PATH) {
        const body = req.method === 'POST' ? await readJsonBody(req, JSON_BODY_LIMIT) : (req.resume(), null)
        if (!config.callHub?.enabled) {
          sendError(res, 'not_found', { detail: `${req.method} ${url.pathname}` })
          return
        }
        if (req.method !== 'POST') {
          sendError(res, 'method_not_allowed', { detail: `${req.method} ${url.pathname}` })
          return
        }
        if (typeof body?.bot_key !== 'string' || !VOICE_RESET_BOT_KEY.test(body.bot_key)) {
          sendError(res, 'bad_request', { detail: 'voice reset expects POST {bot_key:"gateway::profile"}' })
          return
        }
        const ask = config.hubVoiceResetImpl ?? ((payload) => postHubVoiceReset({ host: config.callHub.host, port: config.callHub.port, secret: currentHubSecret(), body: payload }))
        const result = await ask({ bot_key: body.bot_key })
        audit.record('voice.reset', { ok: result.ok })
        if (!result.ok) {
          sendError(res, result.code === 'not_found' ? 'not_found' : 'gateway_unavailable', { detail: `voice reset ${result.code}` })
          return
        }
        sendJson(res, 200, { ok: true, reset: result.reset })
        return
      }

      // S27: the VoIP token and the owner's test ring. Same rules as the S22 routes: a device credential.
      if (url.pathname === VOIP_REGISTER_PATH || url.pathname === TEST_RING_PATH) {
        const testRing = url.pathname === TEST_RING_PATH
        if (!callOwner.enabled || (testRing && !callOwner.canRing)) {
          req.resume()
          sendError(res, 'not_found', { detail: `${req.method} ${url.pathname}` })
          return
        }
        if (!device) {
          req.resume()
          sendError(res, 'forbidden', { message: MSG_NEEDS_DEVICE, detail: `${testRing ? 'test ring' : 'voip register'} without a device credential` })
          return
        }
        const actor = `device:${device.id.slice(0, 6)}`
        if (!testRing && req.method === 'POST') {
          const body = await readJsonBody(req, JSON_BODY_LIMIT)
          const result = callOwner.registerVoip(device.id, body)
          if (!result.ok) {
            sendError(res, result.reason === 'rate_limited' ? 'rate_limited' : 'bad_request', { detail: `voip register rejected: ${result.reason}` })
            return
          }
          audit.record('voip.register', { actor, environment: body.environment ?? 'default', ...(body.topic ? { topic: String(body.topic).slice(0, 155) } : {}) })
          sendJson(res, 200, { ok: true })
          return
        }
        if (!testRing && req.method === 'DELETE') {
          req.resume()
          const result = callOwner.unregisterVoip(device.id)
          audit.record('voip.unregister', { actor, removed: result.removed })
          sendJson(res, 200, { ok: true, removed: result.removed })
          return
        }
        if (testRing && req.method === 'POST') {
          req.resume()
          const result = await callOwner.testRing(device.id)
          if (!result.ok && (result.reason === 'rate_limited' || result.reason === 'no_voip_token')) {
            sendError(res, result.reason === 'rate_limited' ? 'rate_limited' : 'bad_request', { detail: `test ring refused: ${result.reason}` })
            return
          }
          audit.record('call_owner.test_ring', { actor, call6: result.callId ?? '', outcome: result.outcome, sent: result.sent ?? 0 })
          sendJson(res, 200, {
            ok: result.ok,
            outcome: result.outcome,
            ...(result.ok ? { call_id: result.callId, expires_at: result.expiresAt, sent: result.sent } : {}),
          })
          return
        }
        req.resume()
        sendError(res, 'method_not_allowed', { detail: `${req.method} ${url.pathname}` })
        return
      }

      if (url.pathname.startsWith('/bff/push/apns/')) {
        const action = url.pathname.slice('/bff/push/apns/'.length)
        if (!apns.enabled || !['status', 'register', 'test'].includes(action)) {
          req.resume()
          sendError(res, 'not_found', { detail: `${req.method} ${url.pathname}` })
          return
        }
        if (!device) {
          sendError(res, 'forbidden', { message: MSG_NEEDS_DEVICE, detail: `apns ${action} without a device credential` })
          return
        }
        const actor = `device:${device.id.slice(0, 6)}`
        if (action === 'status' && req.method === 'GET') {
          // S27 adds one boolean, only while the feature is on: never the token
          sendJson(res, 200, callOwner.enabled ? { ...apns.status(device.id), voip: callOwner.hasVoip(device.id) } : apns.status(device.id))
          return
        }
        if (action === 'register' && req.method === 'POST') {
          const body = await readJsonBody(req, JSON_BODY_LIMIT)
          const result = apns.register(device.id, body)
          if (!result.ok) {
            sendError(res, result.reason === 'rate_limited' ? 'rate_limited' : 'bad_request', { detail: `apns register rejected: ${result.reason}` })
            return
          }
          audit.record('apns.register', { actor, kinds: ['deviceToken', 'pushToStartToken', 'pushToStartTokens', 'activity', 'prefs'].filter((k) => body?.[k] !== undefined).join(',') })
          sendJson(res, 200, { ok: true })
          return
        }
        if (action === 'register' && req.method === 'DELETE') {
          const body = await readJsonBody(req, JSON_BODY_LIMIT)
          const result = apns.unregister(device.id, {
            all: body.all === true,
            activityId: typeof body.activityId === 'string' ? body.activityId : undefined,
            byUser: body.byUser === true,
            deviceToken: body.deviceToken === true,
            pushToStart: body.pushToStart === true,
          })
          audit.record('apns.unregister', { actor, removed: result.removed })
          sendJson(res, 200, { ok: true, removed: result.removed })
          return
        }
        if (action === 'test' && req.method === 'POST') {
          const result = await apns.test(device.id)
          if (!result.ok) {
            sendError(res, result.reason === 'rate_limited' ? 'rate_limited' : 'bad_request', { detail: `apns test refused: ${result.reason}` })
            return
          }
          audit.record('apns.test', { actor, alert: result.alert.sent, activity: result.activity.sent })
          sendJson(res, 200, result)
          return
        }
        sendError(res, 'method_not_allowed', { detail: `${req.method} ${url.pathname}` })
        return
      }

      if (url.pathname === '/bff/link-preview' && req.method === 'GET') {
        const target = url.searchParams.get('url')
        if (!target) {
          sendError(res, 'bad_request', { detail: 'link-preview without a url' })
          return
        }
        const { linkPreviewForUrl } = await import('./linkpreview.mjs')
        sendJson(
          res,
          200,
          await linkPreviewForUrl(target, { fetchImpl: config.linkPreviewFetchImpl, lookupImpl: config.lookupImpl }),
        )
        return
      }

      if (url.pathname === '/bff/gateways' && req.method === 'GET') {
        // Per-gateway health, probed concurrently inside one shared 3 s budget (never a token or a raw cause).
        const gateways = await probeAllGateways(registry.entries, { fetchImpl: upstreamFetch })
        sendJson(res, 200, { ok: true, gateways })
        return
      }

      const gatewayRoute = parseGatewayRoute(url.pathname)
      if (url.pathname.startsWith('/gw/') && !gatewayRoute) {
        sendError(res, 'not_found', { detail: `${req.method} ${url.pathname}` })
        return
      }
      if (gatewayRoute || url.pathname === '/api' || url.pathname.startsWith('/api/')) {
        const gateway = gatewayRoute ? registry.get(gatewayRoute.id) : defaultGateway
        if (!gateway) {
          sendError(res, 'not_found', { detail: `${req.method} ${url.pathname}: unknown gateway` })
          return
        }
        if (tokenMissingFor(gateway)) {
          sendError(res, 'gateway_token_missing', {
            detail: `${req.method} ${url.pathname} refused: no token for gateway ${gateway.id}`,
          })
          return
        }
        const upstreamUrl = gatewayRoute ? new URL(`${gatewayRoute.rest}${url.search}`, 'http://localhost') : url
        await proxyRequest(req, res, {
          gateway,
          token: gateway.token,
          url: upstreamUrl,
          maxBytes: config.maxBytes,
          fetchImpl: upstreamFetch,
        })
        return
      }

      if (serveStatic(req, res, { url, root: config.staticDir, log })) return

      sendError(res, 'not_found', { detail: `${req.method} ${url.pathname}` })
    } catch (err) {
      const code = codeForError(err)
      if (!res.headersSent) sendError(res, code, { detail: String(err?.message ?? err) })
      else res.end()
    }
  }

  const upgradedSockets = new Set()

  const server = http.createServer((req, res) => {
    handler(req, res).catch((err) => {
      if (!res.headersSent) sendError(res, 'internal', { detail: String(err?.message ?? err) })
      else res.end()
    })
  })

  // S19: the call hub socket. Disabled (no route at all) unless BFF_CALL_HUB_URL named a loopback hub.
  const callHub = config.callHub?.enabled ? config.callHub : null
  const callLimiter = createCallSocketLimiter({
    now: config.now,
    maxPerMin: config.callWsMaxPerMin,
    maxConcurrent: config.callWsMaxConcurrent,
  })
  let hubSecret = callHub?.secret || ''
  /** The shared secret: env value, else the hub's 0600 file (read lazily, so a hub that starts later works). */
  function currentHubSecret() {
    if (!hubSecret && callHub) hubSecret = readHubSecretFile(callHub.secretFile)
    return hubSecret
  }
  if (callHub) log(`call hub route enabled -> ${callHub.host}:${callHub.port} (${callHub.gatewayId})`)

  function refuseCall(socket, status, reason, actor) {
    log(`call ws refused: ${reason}`)
    if (reason !== 'unauthorized') audit.record('call.ws.refuse', { actor, reason })
    socket.write(`HTTP/1.1 ${status}\r\n\r\n`)
    socket.destroy()
  }

  /**
   * Same gate as the gateway upgrade (tailnet identity OR a device Bearer; a cookie only NAMES the caller),
   * plus the app's own Origin when a browser sends one. The hub only ever sees headers built here.
   */
  function handleCallUpgrade(req, socket, head) {
    const auth = authorizeRequest(req, { allowedLogin: config.allowedLogin })
    const bearerDevice = pairing.authFromBearer(req.headers)
    if ((!auth.ok && !bearerDevice) || !originMatches(req)) {
      refuseCall(socket, '403 Forbidden', 'unauthorized', 'anon')
      return
    }
    const caller = describeCaller({
      bearerDevice,
      cookieDevice: bearerDevice ? null : resolveCookieDevice(req),
      login: auth.ok ? auth.login : null,
    })
    if (!caller) {
      refuseCall(socket, '403 Forbidden', 'unauthorized', 'anon')
      return
    }
    const secret = currentHubSecret()
    if (!secret) {
      log('error gateway_unavailable: call hub secret is not readable')
      refuseCall(socket, '503 Service Unavailable', 'hub_secret_missing', caller.actor)
      return
    }
    const slot = callLimiter.admit(caller.handle)
    if (!slot.ok) {
      refuseCall(socket, '429 Too Many Requests', slot.reason, caller.actor)
      return
    }
    socket.on('close', slot.release)
    trackDeviceSocket(caller.handle, socket)
    audit.record('call.ws.open', { actor: caller.actor, kind: caller.kind })
    bridgeWebSocket({
      req,
      socket,
      head,
      upstream: {
        host: callHub.host,
        port: callHub.port,
        // No client query and no client header ever reaches the hub.
        path: HUB_UPSTREAM_PATH,
        hostHeader: `${callHub.host}:${callHub.port}`,
        extraHeaders: hubHeaders({ secret, caller }),
        lowLatency: true,
        tls: false,
      },
      onError: (reason) => {
        log(`call ws bridge error: ${reason}`)
        audit.record('call.ws.refuse', { actor: caller.actor, reason: 'hub_unreachable' })
      },
    })
  }

  server.on('upgrade', (req, socket, head) => {
    upgradedSockets.add(socket)
    socket.on('close', () => upgradedSockets.delete(socket))
    let url
    try {
      url = new URL(req.url, 'http://localhost')
    } catch {
      socket.destroy()
      return
    }
    if (matchCallRoute(url.pathname, callHub, { defaultGatewayId: defaultGateway.id, parseGatewayRoute })) {
      handleCallUpgrade(req, socket, head)
      return
    }
    const wsRoute = parseGatewayRoute(url.pathname)
    // Two sockets ride the same bridge: the JSON-RPC socket and the Bot Screen socket (RFB). The
    // gateway keeps the display lease and the input gating; the BFF only stops refusing the path.
    const bareSocket = UPGRADE_PATHS.has(url.pathname) || url.pathname === GROK_LIVE_SOCKET_PATH ? url.pathname : null
    const gatewaySocket =
      wsRoute && (UPGRADE_PATHS.has(wsRoute.rest) || (wsRoute.rest === GROK_LIVE_SOCKET_PATH && wsRoute.id === defaultGateway.id))
        ? wsRoute.rest
        : null
    const socketPath = bareSocket ?? gatewaySocket
    if (!socketPath) {
      socket.write('HTTP/1.1 404 Not Found\r\n\r\n')
      socket.destroy()
      return
    }
    const gateway = bareSocket ? defaultGateway : registry.get(wsRoute.id)
    if (!gateway) {
      // An unknown gateway id is refused before any upstream contact.
      socket.write('HTTP/1.1 404 Not Found\r\n\r\n')
      socket.destroy()
      return
    }
    // Identity OR a device token (Bearer). The cookie is deliberately not accepted here, as before
    // (a browser sends it on cross-site upgrades); only a native client sends a Bearer.
    const auth = authorizeRequest(req, { allowedLogin: config.allowedLogin })
    const bearerDevice = pairing.authFromBearer(req.headers)
    // Grok Live spends the box's xAI account, so like the call socket it also takes the app's own Origin only:
    // a page from another site open on the owner's tailnet device can't start a call (the native app sends none).
    if ((!auth.ok && !bearerDevice) || (socketPath === GROK_LIVE_SOCKET_PATH && !originMatches(req))) {
      socket.write('HTTP/1.1 403 Forbidden\r\n\r\n')
      socket.destroy()
      return
    }
    if (bearerDevice) trackDeviceSocket(bearerDevice.id, socket)
    if (tokenMissingFor(gateway)) {
      log(`error gateway_token_missing: ${socketPath} upgrade refused: no gateway token (${gateway.id})`)
      socket.write('HTTP/1.1 503 Service Unavailable\r\n\r\n')
      socket.destroy()
      return
    }
    const gw = new URL(gateway.url)
    const params = url.searchParams
    params.delete('token')
    // The fork trusts `device=<handle>` as the client identity, so a client-supplied value is always
    // dropped. The BFF adds its own only on the JSON-RPC socket (the display socket never reads it),
    // from the authenticated device's public handle (never its secret or token).
    params.delete('device')
    const deviceHandle = socketPath === '/api/ws' ? (bearerDevice ?? resolveCookieDevice(req))?.id : null
    if (deviceHandle) params.set('device', deviceHandle)
    const existing = params.toString()
    const token = `token=${encodeURIComponent(gateway.token)}`
    const qs = [existing, token].filter(Boolean).join('&')
    bridgeWebSocket({
      req,
      socket,
      head,
      upstream: {
        host: gw.hostname,
        port: Number(gw.port || (gw.protocol === 'https:' ? 443 : 80)),
        path: `${socketPath}${qs ? `?${qs}` : ''}`,
        // R6: the Origin is the loopback authority we send as Host, never the gateway URL's own.
        origin: `http://${gateway.host}`,
        hostHeader: gateway.host,
        tls: isTlsUrl(gateway.url),
        servername: gw.hostname,
        ca: config.gatewayCa,
        // Grok Live carries 100 ms audio frames: no Nagle delay, and a vanished peer ends the pair at once.
        lowLatency: socketPath === GROK_LIVE_SOCKET_PATH,
      },
      connectImpl: config.wsConnectImpl,
      onError: (reason) => log(`ws bridge error: ${reason}`),
    })
  })

  return {
    server,
    pusher,
    apns,
    sealedPushRelay,
    callOwner,
    pairing,
    audit,
    config,
    gateways: registry,
    reloadGatewayTokens,
    async listen(port = config.port, host = config.host) {
      await new Promise((resolve) => {
        server.listen(port, host, resolve)
      })
      apns.start?.()
      widgetRequests?.start()
      if (sealedPushRelay) {
        try {
          const address = await sealedPushRelay.listen(config.sealedPush.port)
          log(`sealed push relay listening on ${address.address}:${address.port}`)
        } catch {
          log('sealed push relay disabled: loopback port could not be opened')
        }
      }
      return server.address()
    },
    async close() {
      await sealedPushRelay?.close()
      apns.close?.()
      widgetRequests?.close()
      return new Promise((resolve) => {
        server.close(() => resolve())
        // Upgraded sockets are not tracked by close(); force them down so the
        // process can exit in tests.
        if (typeof server.closeAllConnections === 'function') server.closeAllConnections()
        for (const socket of upgradedSockets) socket.destroy()
      })
    },
  }
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)

if (isMain) {
  const config = loadConfig()
  const bff = createServer(config)
  // Token rotation: re-copy the token file, then `kill -HUP <pid>` (README, Mac gateway).
  process.on('SIGHUP', () => bff.reloadGatewayTokens())
  bff.listen().then((addr) => {
    process.stdout.write(`[bff] listening on ${addr.address}:${addr.port} -> ${config.gatewayUrl}\n`)
    process.stdout.write(`[bff] static dir: ${config.staticDir || '(unset)'}\n`)
    process.stdout.write(`[bff] hermes home: ${config.hermesHome}\n`)
  })
}
