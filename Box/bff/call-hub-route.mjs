/**
 * Box/bff/call-hub-route.mjs — the pure parts of the call hub socket route (S19 section 11).
 *
 * The route is `GET /api/call/ws` (or `/gw/<id>/api/call/ws`) as a WebSocket upgrade. The BFF is the
 * only thing that may name a device to the hub: it dials the hub on loopback, presents the shared hub
 * secret and the device handle as headers it builds itself, and never forwards a client header or a
 * client query. With `BFF_CALL_HUB_URL` unset the route does not exist (404), so merging this changes
 * nothing until the hub is deployed and configured.
 */

import crypto from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

export const CALL_HUB_PATH = '/api/call/ws'
/** The hub's own endpoint (Box/call/box/call-hub/server.mjs WS_PATH). Never taken from the client. */
export const HUB_UPSTREAM_PATH = '/call/ws'
export const HUB_SECRET_HEADER = 'x-hermes-hub-secret'
export const CALL_WS_MAX_PER_MIN = 30
export const CALL_WS_MAX_CONCURRENT = 4
const WINDOW_MS = 60_000
const LOOPBACK_HOSTS = new Set(['127.0.0.1', '::1', '[::1]', 'localhost'])
const HANDLE_PATTERN = /^[A-Za-z0-9_-]{6,64}$/

/**
 * Resolve the hub settings from the environment, fail closed. Returns `{ enabled: false }` when the
 * address is unset or is not a loopback http URL (the hub never leaves the box, so neither may the route).
 *
 * `BFF_CALL_HUB_URL`           e.g. `http://127.0.0.1:8791` (unset = route disabled)
 * `BFF_CALL_HUB_GATEWAY_ID`    the one gateway the hub fronts (default: the BFF's default gateway id)
 * `BFF_CALL_HUB_SECRET_FILE`   default `$HERMES_HOME/runtime/bot-hub/hub-secret` (the hub creates it)
 * `BFF_CALL_HUB_SECRET`        the secret itself, instead of the file (tests; never log it)
 */
export function resolveCallHub(env = process.env, { log = () => {}, defaultGatewayId = 'oracle' } = {}) {
  const raw = String(env.BFF_CALL_HUB_URL ?? '').trim()
  if (!raw) return { enabled: false }
  let url
  try {
    url = new URL(raw)
  } catch {
    log('[bff] ERROR: BFF_CALL_HUB_URL is not a URL; the call hub route stays disabled.')
    return { enabled: false }
  }
  if (url.protocol !== 'http:' || !LOOPBACK_HOSTS.has(url.hostname)) {
    log('[bff] ERROR: BFF_CALL_HUB_URL must be an http loopback address; the call hub route stays disabled.')
    return { enabled: false }
  }
  const hermesHome = env.HERMES_HOME || path.join(os.homedir(), '.hermes')
  const host = url.hostname === 'localhost' ? '127.0.0.1' : url.hostname.replace(/^\[|\]$/g, '')
  const port = Number(url.port || 80)
  return {
    enabled: true,
    host,
    port,
    gatewayId: String(env.BFF_CALL_HUB_GATEWAY_ID || defaultGatewayId),
    secretFile: env.BFF_CALL_HUB_SECRET_FILE || path.join(hermesHome, 'runtime', 'bot-hub', 'hub-secret'),
    secret: String(env.BFF_CALL_HUB_SECRET ?? '').trim(),
  }
}

/** Does `pathname` name the call socket for this hub? Anything else (including another gateway id) is null. */
export function matchCallRoute(pathname, hub, { defaultGatewayId, parseGatewayRoute }) {
  if (!hub?.enabled) return null
  if (pathname === CALL_HUB_PATH) return hub.gatewayId === defaultGatewayId ? { gatewayId: hub.gatewayId } : null
  const routed = parseGatewayRoute(pathname)
  if (routed && routed.rest === CALL_HUB_PATH && routed.id === hub.gatewayId) return { gatewayId: hub.gatewayId }
  return null
}

/** A stable public handle for a tailnet identity with no paired device (the desktop): never the login itself. */
export function identityHandle(login) {
  return `id-${crypto.createHash('sha256').update(String(login)).digest('hex').slice(0, 16)}`
}

/** Printable, bounded label for display only. */
function cleanLabel(label, fallback) {
  const text = String(label ?? '').replace(/[^\x20-\x7e -￿]/g, '').trim().slice(0, 60)
  return text || fallback
}

/**
 * Who the hub is told is calling. Devices come from the pairing record (`bearer` = a native client with
 * a device token, `cookie` = the PWA); a tailnet-identity caller without a device is the desktop.
 */
export function describeCaller({ bearerDevice, cookieDevice, login }) {
  const device = bearerDevice ?? cookieDevice
  if (device && HANDLE_PATTERN.test(String(device.id))) {
    const kind = bearerDevice ? 'ios' : 'pwa'
    return { handle: String(device.id), kind, label: cleanLabel(device.label, kind), actor: `device:${String(device.id).slice(0, 6)}` }
  }
  if (login) return { handle: identityHandle(login), kind: 'desktop', label: 'desktop', actor: 'desktop' }
  return null
}

/** The trusted headers for the hub. Built from scratch: no client header can reach them. */
export function hubHeaders({ secret, caller }) {
  return {
    [HUB_SECRET_HEADER]: secret,
    'x-hermes-device': caller.handle,
    'x-hermes-device-kind': caller.kind,
    'x-hermes-device-label': caller.label,
  }
}

/** Read the hub secret file; '' when absent or short (the hub writes 64 hex characters). Never throws. */
export function readHubSecretFile(file) {
  try {
    const value = fs.readFileSync(file, 'utf8').trim()
    return value.length >= 32 ? value : ''
  } catch {
    return ''
  }
}

/**
 * Per caller limits for opening call sockets: a sliding window of opens and a cap on sockets held at once.
 * `admit(key)` returns `{ ok: true, release }` or `{ ok: false, reason }`.
 */
export function createCallSocketLimiter({ now = () => Date.now(), maxPerMin = CALL_WS_MAX_PER_MIN, maxConcurrent = CALL_WS_MAX_CONCURRENT } = {}) {
  const opens = new Map()
  const open = new Map()
  return {
    admit(key) {
      const at = now()
      const hits = (opens.get(key) ?? []).filter((t) => at - t <= WINDOW_MS)
      if (hits.length >= maxPerMin) {
        opens.set(key, hits)
        return { ok: false, reason: 'rate_limited' }
      }
      if ((open.get(key) ?? 0) >= maxConcurrent) return { ok: false, reason: 'too_many_open' }
      hits.push(at)
      opens.set(key, hits)
      open.set(key, (open.get(key) ?? 0) + 1)
      let released = false
      return {
        ok: true,
        release() {
          if (released) return
          released = true
          const left = (open.get(key) ?? 1) - 1
          if (left <= 0) open.delete(key)
          else open.set(key, left)
        },
      }
    },
  }
}
