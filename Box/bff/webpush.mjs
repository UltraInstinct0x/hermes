/**
 * Box/bff/webpush.mjs — dependency-free Web Push (RFC 8291 + RFC 8188 + VAPID).
 *
 * The box BFF must NOT ship a browser bundle, but it does need to speak the
 * Web Push protocol. Rather than pulling `web-push` (and its transitive tree)
 * onto the Oracle box, this module implements the exact wire format with
 * node:crypto only:
 *
 *   - VAPID JWT (ES256, raw R||S signature)             — RFC 8292
 *   - aes128gcm content encoding                        — RFC 8188
 *   - the ECDH + HKDF message key derivation            — RFC 8291
 *
 * Everything here is pure and synchronous-ish; the network send lives in
 * push.mjs behind an injectable `sendImpl` so tests use a fake.
 */

import crypto from 'node:crypto'

export const CONTENT_ENCODING = 'aes128gcm'
export const DEFAULT_RECORD_SIZE = 4096

export function b64url(input) {
  return Buffer.from(input).toString('base64url')
}

export function fromB64url(input) {
  return Buffer.from(String(input), 'base64url')
}

/** A fresh P-256 VAPID keypair. Public key is the raw uncompressed point. */
export function generateVapidKeys() {
  const { publicKey, privateKey } = crypto.generateKeyPairSync('ec', { namedCurve: 'prime256v1' })
  const pubJwk = publicKey.export({ format: 'jwk' })
  const privJwk = privateKey.export({ format: 'jwk' })
  const raw = Buffer.concat([
    Buffer.from([0x04]),
    fromB64url(pubJwk.x),
    fromB64url(pubJwk.y),
  ])
  return {
    publicKey: raw.toString('base64url'),
    privateKeyJwk: privJwk,
    createdAt: Math.floor(Date.now() / 1000),
  }
}

/**
 * `vapid t=<jwt>,k=<public key>` authorization header. `audience` is the
 * origin of the push endpoint (scheme://host), per RFC 8292 §2.
 */
export function vapidAuthorizationHeader(vapid, endpoint, { now = Date.now(), expSeconds = 12 * 3600, subject } = {}) {
  const aud = new URL(endpoint)
  const audience = `${aud.protocol}//${aud.host}`
  return `vapid t=${vapidJwt(vapid, audience, { now, expSeconds, subject })},k=${vapid.publicKey}`
}

export function vapidJwt(vapid, audience, { now = Date.now(), expSeconds = 12 * 3600, subject } = {}) {
  const header = { typ: 'JWT', alg: 'ES256' }
  const payload = { aud: audience, exp: Math.floor(now / 1000) + expSeconds }
  if (subject) payload.sub = subject
  const signingInput = `${b64url(JSON.stringify(header))}.${b64url(JSON.stringify(payload))}`
  const key = crypto.createPrivateKey({ key: vapid.privateKeyJwk, format: 'jwk' })
  // ieee-p1363 emits the raw 64-byte R||S signature JWS/ES256 requires.
  const signature = crypto.sign('sha256', Buffer.from(signingInput, 'utf8'), { key, dsaEncoding: 'ieee-p1363' })
  return `${signingInput}.${b64url(signature)}`
}

/**
 * Encrypt one push message for a subscription's keys.
 * Returns the full aes128gcm body: salt(16) | rs(4) | idlen(1) | keyid | ciphertext.
 */
export function encryptPayload(payload, uaPublicB64, authSecretB64, { recordSize = DEFAULT_RECORD_SIZE } = {}) {
  const uaPublic = fromB64url(uaPublicB64)
  const authSecret = fromB64url(authSecretB64)
  const ecdh = crypto.createECDH('prime256v1')
  ecdh.generateKeys()
  const asPublic = ecdh.getPublicKey()
  const ecdhSecret = ecdh.computeSecret(uaPublic)

  const ikm = Buffer.from(
    crypto.hkdfSync(
      'sha256',
      ecdhSecret,
      authSecret,
      Buffer.concat([Buffer.from('WebPush: info\x00'), uaPublic, asPublic]),
      32,
    ),
  )
  const salt = crypto.randomBytes(16)
  const cek = Buffer.from(
    crypto.hkdfSync('sha256', ikm, salt, Buffer.from('Content-Encoding: aes128gcm\x00'), 16),
  )
  const nonce = Buffer.from(
    crypto.hkdfSync('sha256', ikm, salt, Buffer.from('Content-Encoding: nonce\x00'), 12),
  )
  // Single record: data || 0x02 (last-record delimiter) || no padding.
  const plaintext = Buffer.concat([Buffer.from(payload, 'utf8'), Buffer.from([0x02])])
  const cipher = crypto.createCipheriv('aes-128-gcm', cek, nonce)
  const ciphertext = Buffer.concat([cipher.update(plaintext), cipher.final(), cipher.getAuthTag()])

  const rs = Buffer.alloc(4)
  rs.writeUInt32BE(recordSize, 0)
  return Buffer.concat([salt, rs, Buffer.from([asPublic.length]), asPublic, ciphertext])
}

/** The inverse of {@link encryptPayload} — used by the unit test round-trip. */
export function decryptPayload(body, uaPrivate, authSecretB64) {
  const salt = body.subarray(0, 16)
  const rs = body.readUInt32BE(16)
  const idlen = body[20]
  const asPublic = body.subarray(21, 21 + idlen)
  const ciphertext = body.subarray(21 + idlen)
  const ecdh = crypto.createECDH('prime256v1')
  ecdh.setPrivateKey(uaPrivate)
  const uaPublic = ecdh.getPublicKey()
  const ecdhSecret = ecdh.computeSecret(asPublic)
  const ikm = Buffer.from(
    crypto.hkdfSync(
      'sha256',
      ecdhSecret,
      fromB64url(authSecretB64),
      Buffer.concat([Buffer.from('WebPush: info\x00'), uaPublic, asPublic]),
      32,
    ),
  )
  const cek = Buffer.from(
    crypto.hkdfSync('sha256', ikm, salt, Buffer.from('Content-Encoding: aes128gcm\x00'), 16),
  )
  const nonce = Buffer.from(
    crypto.hkdfSync('sha256', ikm, salt, Buffer.from('Content-Encoding: nonce\x00'), 12),
  )
  const tag = ciphertext.subarray(ciphertext.length - 16)
  const data = ciphertext.subarray(0, ciphertext.length - 16)
  const decipher = crypto.createDecipheriv('aes-128-gcm', cek, nonce)
  decipher.setAuthTag(tag)
  const padded = Buffer.concat([decipher.update(data), decipher.final()])
  // Strip trailing padding then the 0x02 delimiter.
  let end = padded.length - 1
  while (end >= 0 && padded[end] === 0x00) end--
  if (end < 0 || padded[end] !== 0x02) throw new Error('bad record delimiter')
  return padded.subarray(0, end).toString('utf8')
}
