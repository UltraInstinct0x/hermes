/**
 * Box/bff/apns-client.mjs: the APNs sender (S22). Dependency-free: `node:http2` and `node:crypto` only.
 *
 * - Provider token: ES256 JWT signed with the owner's `.p8` key, cached about 50 minutes (Apple wants one
 *   younger than 60 minutes and no more often than every 20).
 * - One HTTP/2 session per authority (sandbox and production are different hosts), reused, reopened after a
 *   close or error. A request that fails on the transport is reported, never thrown.
 * - Headers per push type: `liveactivity` (topic `<bundle id>.push-type.liveactivity`), `alert` and
 *   `background` (topic `<bundle id>`), `voip` (S27, topic `<bundle id>.voip`, priority 10, payload up to
 *   5 KB), `apns-collapse-id`, `apns-priority`, `apns-expiration`. Same provider token and key for all.
 * - The key is read from a file at start and on `reloadKey()` (SIGHUP). Its bytes, the JWT and every device
 *   token stay out of every log line and every result: callers get APNs status, reason and response id.
 *
 * The authority is injectable (`authorityFor`) so tests talk to a fake HTTP/2 server on loopback and never to
 * Apple.
 */

import crypto from 'node:crypto'
import fs from 'node:fs'
import http2 from 'node:http2'

export const APNS_AUTHORITIES = {
  production: 'https://api.push.apple.com',
  sandbox: 'https://api.sandbox.push.apple.com',
}
export const PROVIDER_TOKEN_TTL_MS = 50 * 60_000
export const PUSH_TYPES = ['liveactivity', 'alert', 'background', 'voip']
export const MAX_PAYLOAD_BYTES = 4096
/** Apple allows a VoIP payload of up to 5 KB. */
export const MAX_VOIP_PAYLOAD_BYTES = 5120
const REQUEST_TIMEOUT_MS = 10_000
/** Apple answers these when the token will never work again: forget it. */
const DROP_REASONS = new Set(['BadDeviceToken', 'Unregistered', 'DeviceTokenNotForTopic', 'ExpiredToken'])

const b64url = (input) => Buffer.from(input).toString('base64url')

/** Read and parse a `.p8` key file. Throws a message that never contains key material. */
export function loadSigningKey(file) {
  let pem
  try {
    pem = fs.readFileSync(file, 'utf8')
  } catch {
    throw new Error('the APNs key file could not be read')
  }
  try {
    const key = crypto.createPrivateKey(pem)
    if (key.asymmetricKeyType !== 'ec') throw new Error('not an EC key')
    return key
  } catch {
    throw new Error('the APNs key file is not an EC private key')
  }
}

/** The ES256 provider token: `base64url(header).base64url(claims).base64url(raw r||s signature)`. */
export function signProviderToken({ key, keyId, teamId, nowMs }) {
  const header = b64url(JSON.stringify({ alg: 'ES256', kid: keyId }))
  const claims = b64url(JSON.stringify({ iss: teamId, iat: Math.floor(nowMs / 1000) }))
  const signature = crypto.sign('sha256', Buffer.from(`${header}.${claims}`), { key, dsaEncoding: 'ieee-p1363' })
  return `${header}.${claims}.${b64url(signature)}`
}

/** `apns-topic` for a push type: activities use the `.push-type.liveactivity` suffix. */
export function topicFor(topic, pushType) {
  if (pushType === 'liveactivity') return `${topic}.push-type.liveactivity`
  if (pushType === 'voip') return `${topic}.voip`
  return topic
}

/** Outcome words the planner and the registry act on. `drop` means remove that token. */
export function classifyResponse(status, reason) {
  if (status === 200) return { ok: true, drop: false }
  const drop = status === 410 || (status === 400 && DROP_REASONS.has(reason))
  return { ok: false, drop }
}

/**
 * @param {object} o
 * @param {string} o.keyFile
 * @param {string} o.keyId
 * @param {string} o.teamId
 * @param {string} o.topic            the app's bundle id
 * @param {(env: string) => string} [o.authorityFor]
 * @param {() => number} [o.now]
 * @param {(line: string) => void} [o.log]
 */
export function createApnsClient({ keyFile, keyId, teamId, topic, authorityFor = (env) => APNS_AUTHORITIES[env] ?? APNS_AUTHORITIES.production, now = Date.now, log = () => {} }) {
  let key = null
  let cached = null
  const sessions = new Map()

  function reloadKey() {
    try {
      key = loadSigningKey(keyFile)
      cached = null
      log('apns key loaded')
      return true
    } catch (err) {
      key = null
      log(`error internal: apns key not loaded: ${err.message}`)
      return false
    }
  }
  reloadKey()

  function providerToken() {
    if (!key) return null
    if (!cached || now() - cached.at >= PROVIDER_TOKEN_TTL_MS) cached = { at: now(), jwt: signProviderToken({ key, keyId, teamId, nowMs: now() }) }
    return cached.jwt
  }

  function sessionFor(authority) {
    const existing = sessions.get(authority)
    if (existing && !existing.closed && !existing.destroyed) return existing
    const session = http2.connect(authority)
    session.on('error', () => sessions.delete(authority))
    session.on('close', () => sessions.delete(authority))
    session.on('goaway', () => sessions.delete(authority))
    session.unref?.()
    sessions.set(authority, session)
    return session
  }

  function post(authority, headers, body) {
    return new Promise((resolve) => {
      let settled = false
      const done = (value) => {
        if (settled) return
        settled = true
        resolve(value)
      }
      let session
      try {
        session = sessionFor(authority)
      } catch {
        done({ status: 0, reason: 'ConnectFailed' })
        return
      }
      let req
      try {
        req = session.request({ ':method': 'POST', ...headers })
      } catch {
        sessions.delete(authority)
        done({ status: 0, reason: 'TransportError' })
        return
      }
      req.setTimeout(REQUEST_TIMEOUT_MS, () => {
        req.close(http2.constants.NGHTTP2_CANCEL)
        done({ status: 0, reason: 'Timeout' })
      })
      let status = 0
      let apnsId
      const chunks = []
      req.on('response', (h) => {
        status = Number(h[':status'])
        apnsId = h['apns-id']
      })
      req.on('data', (c) => chunks.push(c))
      req.on('end', () => {
        let reason = ''
        try {
          reason = String(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}').reason ?? '')
        } catch {
          // an empty or non-JSON body carries no reason
        }
        done({ status, reason, apnsId })
      })
      req.on('error', () => done({ status: 0, reason: 'TransportError' }))
      req.end(body)
    })
  }

  /**
   * One push. `pushType` is liveactivity, alert, background or voip. Returns `{ ok, status, reason, drop, apnsId? }`; it
   * never throws and never includes a token. A 403 `ExpiredProviderToken` re-signs once and retries. `topic`
   * overrides the client's bundle id for this one push (a second app of the same team; the key signs for both).
   */
  async function send({ token, environment = 'production', pushType, payload, priority, expiration, collapseId, topic: pushTopic }) {
    if (!PUSH_TYPES.includes(pushType)) return { ok: false, status: 0, reason: 'BadPushType', drop: false }
    const body = JSON.stringify(payload)
    if (Buffer.byteLength(body) > (pushType === 'voip' ? MAX_VOIP_PAYLOAD_BYTES : MAX_PAYLOAD_BYTES)) return { ok: false, status: 0, reason: 'PayloadTooLarge', drop: false }
    if (!/^[0-9a-f]{32,400}$/i.test(String(token))) return { ok: false, status: 0, reason: 'BadDeviceToken', drop: true }
    const jwt = providerToken()
    if (!jwt) return { ok: false, status: 0, reason: 'NoProviderKey', drop: false }
    const authority = authorityFor(environment)
    const headers = (bearer) => ({
      ':path': `/3/device/${token}`,
      authorization: `bearer ${bearer}`,
      'apns-push-type': pushType,
      'apns-topic': topicFor(pushTopic || topic, pushType),
      'apns-priority': String(priority ?? (pushType === 'background' ? 5 : 10)),
      ...(expiration !== undefined ? { 'apns-expiration': String(expiration) } : {}),
      ...(collapseId ? { 'apns-collapse-id': String(collapseId).slice(0, 64) } : {}),
      'content-type': 'application/json',
      'content-length': String(Buffer.byteLength(body)),
    })
    let result = await post(authority, headers(jwt), body)
    if (result.status === 403 && result.reason === 'ExpiredProviderToken') {
      cached = null
      result = await post(authority, headers(providerToken()), body)
    }
    const verdict = classifyResponse(result.status, result.reason)
    log(`apns ${pushType} -> ${result.status || 'no response'}${result.reason ? ` ${result.reason}` : ''}`)
    return { ok: verdict.ok, status: result.status, reason: result.reason, drop: verdict.drop,
      ...(result.apnsId ? { apnsId: result.apnsId } : {}) }
  }

  return {
    send,
    reloadKey,
    get hasKey() {
      return key !== null
    },
    close() {
      for (const session of sessions.values()) session.destroy()
      sessions.clear()
    },
  }
}
