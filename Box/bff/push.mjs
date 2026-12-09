/**
 * Box/bff/push.mjs — VAPID keys, subscription store and the presence-gated send.
 *
 * Keys are generated on first run into `$BFF_STATE_DIR/vapid.json` (0600).
 * Subscriptions live in `$BFF_STATE_DIR/subscriptions.json` (atomic writes).
 * The actual network send is injectable (`sendImpl`) so tests never hit a push
 * service; the production default is global fetch.
 *
 * `notifyIfAbsent(title, body)` is the ONE decision point: a push goes out only
 * when no surface has a fresh (< 90 s) heartbeat.
 */

import fs from 'node:fs'
import path from 'node:path'

import { isAnySurfaceFresh, readPresence, PRESENCE_IDLE_SECONDS } from './presence.mjs'
import { CONTENT_ENCODING, encryptPayload, vapidAuthorizationHeader } from './webpush.mjs'
import { generateVapidKeys } from './webpush.mjs'

const VAPID_FILE = 'vapid.json'
const SUBS_FILE = 'subscriptions.json'

function atomicWriteJson(file, value) {
  fs.mkdirSync(path.dirname(file), { recursive: true })
  const tmp = `${file}.${process.pid}.${Math.random().toString(36).slice(2, 10)}.tmp`
  fs.writeFileSync(tmp, JSON.stringify(value, null, 2), { mode: 0o600 })
  fs.chmodSync(tmp, 0o600)
  fs.renameSync(tmp, file)
}

export function loadOrCreateVapid(stateDir) {
  const file = path.join(stateDir, VAPID_FILE)
  try {
    const rec = JSON.parse(fs.readFileSync(file, 'utf8'))
    if (rec.publicKey && rec.privateKeyJwk) return rec
  } catch {
    /* first run */
  }
  const rec = generateVapidKeys()
  atomicWriteJson(file, rec)
  return rec
}

export function loadSubscriptions(stateDir) {
  try {
    const rec = JSON.parse(fs.readFileSync(path.join(stateDir, SUBS_FILE), 'utf8'))
    return Array.isArray(rec) ? rec : []
  } catch {
    return []
  }
}

function saveSubscriptions(stateDir, subs) {
  atomicWriteJson(path.join(stateDir, SUBS_FILE), subs)
}

export function isValidSubscription(sub) {
  if (
    !sub ||
    typeof sub !== 'object' ||
    typeof sub.endpoint !== 'string' ||
    !sub.endpoint.startsWith('https://') ||
    !sub.keys ||
    typeof sub.keys.p256dh !== 'string' ||
    typeof sub.keys.auth !== 'string'
  ) {
    return false
  }
  // Keys must decode to the wire sizes: p256dh is a 65-byte uncompressed point,
  // auth is 16 random bytes. Rejecting malformed keys here keeps a later
  // encryptPayload() from throwing at send time.
  try {
    const p256dh = Buffer.from(sub.keys.p256dh, 'base64url')
    const auth = Buffer.from(sub.keys.auth, 'base64url')
    return p256dh.length === 65 && p256dh[0] === 0x04 && auth.length === 16
  } catch {
    return false
  }
}

/** Default sender: POST the encrypted body to the subscription endpoint. */
export async function defaultSendImpl({ endpoint, headers, body, fetchImpl }) {
  const doFetch = fetchImpl ?? globalThis.fetch
  const res = await doFetch(endpoint, { method: 'POST', headers, body })
  return { status: res.status, ok: res.ok }
}

export function createPusher({
  stateDir,
  hermesHome,
  fetchImpl,
  sendImpl,
  subject = process.env.BFF_VAPID_SUBJECT || 'mailto:admin@localhost',
  idleSeconds = PRESENCE_IDLE_SECONDS,
  now = () => Date.now(),
  ttl = 60,
} = {}) {
  const vapid = loadOrCreateVapid(stateDir)
  const send = sendImpl ?? ((args) => defaultSendImpl({ ...args, fetchImpl }))

  async function sendRaw(subscription, payloadObject) {
    const body = encryptPayload(
      JSON.stringify(payloadObject),
      subscription.keys.p256dh,
      subscription.keys.auth,
    )
    const headers = {
      authorization: vapidAuthorizationHeader(vapid, subscription.endpoint, { now: now(), subject }),
      'content-encoding': CONTENT_ENCODING,
      'content-type': 'application/octet-stream',
      ttl: String(ttl),
    }
    return send({ endpoint: subscription.endpoint, headers, body, subscription, vapid })
  }

  return {
    publicKey: vapid.publicKey,

    subscribe(subscription) {
      if (!isValidSubscription(subscription)) {
        return { ok: false, reason: 'invalid subscription' }
      }
      const subs = loadSubscriptions(stateDir).filter((s) => s.endpoint !== subscription.endpoint)
      subs.push({
        endpoint: subscription.endpoint,
        keys: { p256dh: subscription.keys.p256dh, auth: subscription.keys.auth },
        createdAt: Math.floor(now() / 1000),
      })
      saveSubscriptions(stateDir, subs)
      return { ok: true, count: subs.length }
    },

    unsubscribe(endpoint) {
      const subs = loadSubscriptions(stateDir)
      const next = subs.filter((s) => s.endpoint !== endpoint)
      saveSubscriptions(stateDir, next)
      return { ok: true, removed: subs.length - next.length, count: next.length }
    },

    list() {
      return loadSubscriptions(stateDir)
    },

    /** Send to every stored subscription (used by the /bff/push/test route). */
    async sendTest(title = 'Hermes Bot', body = 'Test notification') {
      const subs = loadSubscriptions(stateDir)
      const results = []
      for (const sub of subs) {
        try {
          results.push({ endpoint: sub.endpoint, ...(await sendRaw(sub, { title, body, kind: 'test' })) })
        } catch (err) {
          results.push({ endpoint: sub.endpoint, ok: false, error: String(err?.message ?? err) })
        }
      }
      return { sent: results.filter((r) => r.ok).length, attempted: subs.length, results }
    },

    /**
     * The push-vs-silence decision. Fresh surface present -> skip (desktop or
     * the open phone PWA is here). Nothing fresh -> deliver.
     */
    async notifyIfAbsent(title, body, { now: at = now() } = {}) {
      const doc = readPresence(hermesHome)
      if (isAnySurfaceFresh(doc, at, idleSeconds)) {
        return { sent: 0, skipped: 'fresh-surface', surfaces: doc.surfaces }
      }
      const subs = loadSubscriptions(stateDir)
      if (subs.length === 0) return { sent: 0, skipped: 'no-subscriptions' }
      const results = []
      for (const sub of subs) {
        try {
          results.push({ endpoint: sub.endpoint, ...(await sendRaw(sub, { title, body, kind: 'turn' })) })
        } catch (err) {
          results.push({ endpoint: sub.endpoint, ok: false, error: String(err?.message ?? err) })
        }
      }
      return { sent: results.filter((r) => r.ok).length, attempted: subs.length, results }
    },
  }
}
