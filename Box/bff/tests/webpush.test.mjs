/**
 * tests/webpush.test.mjs — the dependency-free Web Push crypto.
 *
 * The payload round-trip is the strongest available proof: we encrypt exactly
 * as RFC 8291 mandates and then decrypt with the recipient's private key.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import crypto from 'node:crypto'

import {
  b64url,
  decryptPayload,
  encryptPayload,
  generateVapidKeys,
  vapidAuthorizationHeader,
  vapidJwt,
} from '../webpush.mjs'

function recipient() {
  const ecdh = crypto.createECDH('prime256v1')
  ecdh.generateKeys()
  return {
    private: ecdh.getPrivateKey(),
    public: ecdh.getPublicKey().toString('base64url'),
    auth: crypto.randomBytes(16).toString('base64url'),
  }
}

test('aes128gcm payload round-trips through the recipient key', () => {
  const r = recipient()
  const message = JSON.stringify({ title: 'Hermes Bot', body: 'turn complete', kind: 'turn' })
  const body = encryptPayload(message, r.public, r.auth)
  const plain = decryptPayload(body, r.private, r.auth)
  assert.equal(plain, message)
})

test('encrypted body has the aes128gcm header layout (salt|rs|idlen|keyid)', () => {
  const r = recipient()
  const body = encryptPayload('x', r.public, r.auth)
  assert.equal(body.subarray(0, 16).length, 16) // salt
  assert.equal(body.readUInt32BE(16), 4096) // rs
  assert.equal(body[20], 65) // idlen = uncompressed P-256 point
  assert.equal(body[21], 0x04) // keyid starts with the uncompressed marker
  assert.equal(body.length, 21 + 65 + ('x'.length + 1 + 16))
})

test('VAPID JWT is ES256 with a raw R||S signature that verifies', () => {
  const vapid = generateVapidKeys()
  const endpoint = 'https://fcm.googleapis.com/fcm/send/abc123'
  const header = vapidAuthorizationHeader(vapid, endpoint, { now: 1_700_000_000_000, subject: 'mailto:o@x' })
  assert.match(header, /^vapid t=.*,k=/)
  const jwt = header.slice('vapid t='.length, header.indexOf(',k='))
  const [h, p, s] = jwt.split('.')
  assert.deepEqual(JSON.parse(Buffer.from(h, 'base64url').toString()), { typ: 'JWT', alg: 'ES256' })
  const payload = JSON.parse(Buffer.from(p, 'base64url').toString())
  assert.equal(payload.aud, 'https://fcm.googleapis.com')
  assert.equal(payload.exp, 1_700_000_000 + 12 * 3600)
  assert.equal(payload.sub, 'mailto:o@x')

  const publicKey = crypto.createPublicKey({ key: vapid.privateKeyJwk, format: 'jwk' })
  const ok = crypto.verify(
    'sha256',
    Buffer.from(`${h}.${p}`),
    { key: publicKey, dsaEncoding: 'ieee-p1363' },
    Buffer.from(s, 'base64url'),
  )
  assert.equal(ok, true)
})

test('vapidJwt audience is scheme+host only', () => {
  const vapid = generateVapidKeys()
  const jwt = vapidJwt(vapid, 'https://updates.push.services.mozilla.com')
  const payload = JSON.parse(Buffer.from(jwt.split('.')[1], 'base64url').toString())
  assert.equal(payload.aud, 'https://updates.push.services.mozilla.com')
  assert.equal(b64url(Buffer.from('ok')), 'b2s')
})
