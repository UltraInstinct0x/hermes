/**
 * Box/bff/pair.mjs — device pairing for the installed iOS app.
 *
 * An installed PWA on iOS does NOT share Safari's cookies, so tailnet identity
 * alone cannot bootstrap it. Pairing fixes that with a one-time QR link:
 *
 *   POST /bff/pair/create   (tailnet-identity auth)  -> { url, expiresAt }
 *       url = https://<host>/pair#<token>   (token in the FRAGMENT, so it never
 *       reaches server logs or a Referer header)
 *   POST /bff/pair/redeem   { token, deviceLabel }   -> device record + a
 *       long-lived HttpOnly/Secure/SameSite=Strict `bff_device` cookie
 *   GET  /bff/devices      list       DELETE /bff/devices/:id   revoke
 *
 * Devices: a record holds a public `handle` (listed, used in DELETE urls, audit) and a
 * `secretHash` = sha256 of the credential. The credential is the cookie value (the PWA) or, for a
 * native client (`client:"ios"`), a separate 32-byte bearer `deviceToken` stored as `tokenHash`.
 * Neither plaintext is ever written to disk. Legacy records (plaintext `id`) are migrated once at
 * start (`migrateLegacyDevices`): the old id becomes the secret, so a paired cookie keeps working.
 *
 * Tokens: 32 random bytes (base64url), TTL 300 s, stored HASHED and consumed
 * once. Redis-safe not needed — a single box, in-memory map + a device file.
 * Brute-force: at most 5 failed redeems per rolling minute, GLOBALLY, compared
 * in constant time.
 */

import crypto from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

export const PAIR_TTL_SECONDS = 300
export const DEVICE_COOKIE = 'bff_device'
export const DEVICE_COOKIE_MAX_AGE = 180 * 24 * 3600 // 180 days
export const REDEEM_FAIL_WINDOW_MS = 60_000
export const REDEEM_FAIL_MAX = 5

export function newPairToken() {
  return crypto.randomBytes(32).toString('base64url')
}

export function newDeviceId() {
  return crypto.randomBytes(16).toString('base64url')
}

export function newDeviceToken() {
  return crypto.randomBytes(32).toString('base64url')
}

export function hashToken(token) {
  return crypto.createHash('sha256').update(String(token)).digest('base64url')
}

/** Constant-time string comparison that never leaks length via timing. */
export function timingSafeEqualStr(a, b) {
  const bufA = Buffer.from(String(a), 'utf8')
  const bufB = Buffer.from(String(b), 'utf8')
  if (bufA.length !== bufB.length) {
    crypto.timingSafeEqual(bufA, bufA) // burn a comparison
    return false
  }
  return crypto.timingSafeEqual(bufA, bufB)
}

export function parseCookies(header) {
  const out = {}
  if (!header) return out
  for (const part of String(header).split(';')) {
    const idx = part.indexOf('=')
    if (idx < 0) continue
    out[part.slice(0, idx).trim()] = decodeURIComponent(part.slice(idx + 1).trim())
  }
  return out
}

export function buildDeviceCookie(deviceId) {
  return [
    `${DEVICE_COOKIE}=${deviceId}`,
    'Path=/',
    'HttpOnly',
    'Secure',
    'SameSite=Strict',
    `Max-Age=${DEVICE_COOKIE_MAX_AGE}`,
  ].join('; ')
}

/** Clear the device cookie in a response (Max-Age=0). */
export function clearDeviceCookie() {
  return [`${DEVICE_COOKIE}=`, 'Path=/', 'HttpOnly', 'Secure', 'SameSite=Strict', 'Max-Age=0'].join('; ')
}

/** The `Authorization: Bearer <token>` value, '' when absent or another scheme. */
export function bearerFromHeaders(headers) {
  const raw = headers?.authorization
  const value = Array.isArray(raw) ? raw[0] : raw
  const match = /^Bearer\s+(\S+)\s*$/i.exec(String(value ?? ''))
  return match ? match[1] : ''
}

/** What leaves this module about a device: never a hash, never a credential. */
function publicDevice(record) {
  return { id: record.handle, label: record.label, createdAt: record.createdAt, lastSeenAt: record.lastSeenAt }
}

/**
 * Rewrite every record that still carries a plaintext `id` and no `secretHash` (S18 5.4). The old id
 * becomes the secret (hashed), a fresh random handle is the public name, the plaintext is dropped.
 * Pure: returns the new list and how many records changed.
 */
export function migrateLegacyDevices(records) {
  let migrated = 0
  const next = records.map((record) => {
    if (!record || typeof record !== 'object' || record.secretHash || typeof record.id !== 'string' || !record.id) {
      return record
    }
    const { id, ...rest } = record
    migrated += 1
    return { ...rest, handle: newDeviceId(), secretHash: hashToken(id) }
  })
  return { devices: next, migrated }
}

function atomicWriteJson(file, value) {
  fs.mkdirSync(path.dirname(file), { recursive: true })
  const tmp = `${file}.${process.pid}.${Math.random().toString(36).slice(2, 10)}.tmp`
  fs.writeFileSync(tmp, JSON.stringify(value, null, 2), { mode: 0o600 })
  fs.chmodSync(tmp, 0o600)
  fs.renameSync(tmp, file)
}

export function createPairing({ stateDir, now = () => Date.now(), ttlSeconds = PAIR_TTL_SECONDS } = {}) {
  const devicesFile = path.join(stateDir, 'devices.json')
  // issued tokens, compared in constant time (linear scan, no early exit)
  const pairTokens = []
  // timestamps of failed redeems (global brute-force guard)
  const failedRedeems = []

  function loadDevices() {
    try {
      const rec = JSON.parse(fs.readFileSync(devicesFile, 'utf8'))
      return Array.isArray(rec) ? rec : []
    } catch {
      return []
    }
  }

  function saveDevices(devices) {
    atomicWriteJson(devicesFile, devices)
  }

  function pruneFailed(at) {
    while (failedRedeems.length && at - failedRedeems[0] > REDEEM_FAIL_WINDOW_MS) failedRedeems.shift()
  }

  /** A new device record: a cookie secret, and for a native client a bearer token (returned once, stored hashed). */
  function mint({ deviceLabel, host, client, at }) {
    const secret = newDeviceId()
    const record = {
      handle: newDeviceId(),
      secretHash: hashToken(secret),
      label: typeof deviceLabel === 'string' && deviceLabel.trim() ? deviceLabel.trim().slice(0, 64) : 'phone',
      createdAt: Math.floor(at / 1000),
      lastSeenAt: Math.floor(at / 1000),
    }
    let deviceToken
    if (client === 'ios') {
      deviceToken = newDeviceToken()
      record.tokenHash = hashToken(deviceToken)
    }
    const devices = loadDevices()
    devices.push(record)
    saveDevices(devices)
    return {
      ok: true,
      device: publicDevice(record),
      cookie: buildDeviceCookie(secret),
      secret,
      ...(deviceToken ? { deviceToken } : {}),
      host: host || null,
    }
  }

  // Start-time migration. A write failure fails closed (legacy records stay unusable) and is reported.
  let migrated = 0
  let migrationFailed = false
  try {
    const result = migrateLegacyDevices(loadDevices())
    if (result.migrated > 0) {
      saveDevices(result.devices)
      migrated = result.migrated
    }
  } catch {
    migrationFailed = true
  }

  /** The record whose `field` hash equals the hash of `secret`, scanning every record. */
  function findBySecret(devices, field, secret) {
    if (!secret) return null
    const hash = hashToken(secret)
    let found = null
    for (const device of devices) {
      if (typeof device[field] === 'string' && timingSafeEqualStr(device[field], hash)) found = device
    }
    return found
  }

  function touch(devices, device) {
    const at = Math.floor(now() / 1000)
    if (!device.lastSeenAt || at - device.lastSeenAt > 60) {
      device.lastSeenAt = at
      saveDevices(devices)
    }
    return publicDevice(device)
  }

  return {
    migrated,
    migrationFailed,

    /** Issue a one-time token URL. */
    create({ host } = {}) {
      const at = now()
      for (let i = pairTokens.length - 1; i >= 0; i--) if (pairTokens[i].expiresAt <= at) pairTokens.splice(i, 1)
      const token = newPairToken()
      const expiresAtMs = at + ttlSeconds * 1000
      pairTokens.push({ hash: hashToken(token), expiresAt: expiresAtMs })
      const safeHost = host || 'localhost'
      return {
        url: `https://${safeHost}/pair#${token}`,
        expiresAt: Math.floor(expiresAtMs / 1000),
      }
    },

    /** Consume a token once and mint a device. */
    redeem({ token, deviceLabel, host, client } = {}) {
      const at = now()
      pruneFailed(at)
      if (failedRedeems.length >= REDEEM_FAIL_MAX) {
        return { ok: false, status: 429, reason: 'too many failed redeems, slow down' }
      }
      const hash = hashToken(token ?? '')
      // Constant-time scan: every stored hash is compared, no early exit.
      let matchedIndex = -1
      for (let i = 0; i < pairTokens.length; i++) {
        if (timingSafeEqualStr(hash, pairTokens[i].hash)) matchedIndex = i
      }
      const rec = matchedIndex >= 0 ? pairTokens[matchedIndex] : null
      if (!rec || rec.expiresAt <= at) {
        if (rec) pairTokens.splice(matchedIndex, 1)
        failedRedeems.push(at)
        return { ok: false, status: 403, reason: 'invalid or expired pairing token' }
      }
      pairTokens.splice(matchedIndex, 1) // single use
      return mint({ deviceLabel, host, client, at })
    },

    /**
     * Mint a native device for a caller whose HERMES GATEWAY login the server has just verified (the
     * `/bff/pair/gateway` route asks the gateway; this method trusts that check). Same record and token as a
     * redeem, so every device-credential route works the same; there is no one-time code to consume.
     */
    mintForGateway({ deviceLabel, host } = {}) {
      return mint({ deviceLabel, host, client: 'ios', at: now() })
    },

    /** Resolve a device from a Cookie header; null when absent/revoked. */
    authFromCookie(cookieHeader) {
      const devices = loadDevices()
      const device = findBySecret(devices, 'secretHash', parseCookies(cookieHeader)[DEVICE_COOKIE])
      return device ? touch(devices, device) : null
    },

    /** Resolve a device from `Authorization: Bearer <deviceToken>`; null when absent, wrong or revoked. */
    authFromBearer(headers) {
      const devices = loadDevices()
      const device = findBySecret(devices, 'tokenHash', bearerFromHeaders(headers))
      return device ? touch(devices, device) : null
    },

    listDevices() {
      return loadDevices().map(publicDevice)
    },

    /** Revoke by public handle. */
    revoke(handle) {
      const devices = loadDevices()
      const next = devices.filter((d) => d.handle !== handle)
      saveDevices(next)
      return { ok: true, revoked: devices.length - next.length }
    },

    /**
     * Revoke the device named by the request's OWN Cookie header. The cookie is the credential, so a
     * caller can only ever disconnect itself; an unknown/absent cookie is a no-op (`revoked: 0`).
     */
    revokeFromCookie(cookieHeader) {
      const device = this.authFromCookie(cookieHeader)
      if (!device) return { ok: false, revoked: 0 }
      return this.revoke(device.id)
    },
  }
}
