/**
 * Box/bff/phone-seal.mjs: seals a phone change's words for the one Neo install that shares under its device id.
 *
 * The same sealing as the upstream `hermes-app-push` plugin (UltraInstinct0x/hermes `Tools/hermes-app-push/crypto.py`)
 * and Neo's `PushDeviceKey` (HermesPush `PushEnvelope.swift`), so Neo opens it with that code:
 *
 *   - X25519 between a fresh ephemeral key (one per push) and the device's public key (32 raw bytes, base64, sent by
 *     Neo with its APNs registration as `phoneKey`);
 *   - HKDF-SHA256, salt = ephemeral public key ‖ device public key, info `hermes-app-push v1`, 32 bytes;
 *   - ChaCha20-Poly1305 with a random 12-byte nonce; `box` = nonce ‖ ciphertext ‖ tag (CryptoKit's `SealedBox.combined`).
 *
 * Envelope: `{v: 1, epk: base64, box: base64}`. Apple and anything between the box and the phone see only that.
 */

import { createCipheriv, createDecipheriv, createPrivateKey, createPublicKey, diffieHellman, generateKeyPairSync, hkdfSync, randomBytes } from 'node:crypto'

const INFO = Buffer.from('hermes-app-push v1')
const VERSION = 1
// DER headers that wrap a raw 32-byte X25519 key (RFC 8410), so node:crypto can take CryptoKit's raw representation.
const SPKI_X25519 = Buffer.from('302a300506032b656e032100', 'hex')
const PKCS8_X25519 = Buffer.from('302e020100300506032b656e04220420', 'hex')
const BASE64_32 = /^[A-Za-z0-9+/]{43}=$/

/** A device key as Neo sends it (CryptoKit `Curve25519.KeyAgreement.PublicKey.rawRepresentation`, base64), or null. */
export function parsePhoneKey(encoded) {
  if (typeof encoded !== 'string' || !BASE64_32.test(encoded)) return null
  const raw = Buffer.from(encoded, 'base64')
  if (raw.length !== 32) return null
  try {
    return { raw, key: createPublicKey({ key: Buffer.concat([SPKI_X25519, raw]), format: 'der', type: 'spki' }) }
  } catch {
    return null
  }
}

function derive(shared, ephemeralRaw, deviceRaw) {
  return Buffer.from(hkdfSync('sha256', shared, Buffer.concat([ephemeralRaw, deviceRaw]), INFO, 32))
}

/** Encrypt `content` (JSON-able) for the device whose base64 public key is `phoneKey`. Null for a bad key. */
export function sealForPhone(phoneKey, content) {
  const device = parsePhoneKey(phoneKey)
  if (!device) return null
  const ephemeral = generateKeyPairSync('x25519')
  const ephemeralRaw = ephemeral.publicKey.export({ format: 'der', type: 'spki' }).subarray(SPKI_X25519.length)
  const key = derive(diffieHellman({ privateKey: ephemeral.privateKey, publicKey: device.key }), ephemeralRaw, device.raw)
  const nonce = randomBytes(12)
  const cipher = createCipheriv('chacha20-poly1305', key, nonce, { authTagLength: 16 })
  const ciphertext = Buffer.concat([cipher.update(Buffer.from(JSON.stringify(content), 'utf8')), cipher.final()])
  return { v: VERSION, epk: ephemeralRaw.toString('base64'), box: Buffer.concat([nonce, ciphertext, cipher.getAuthTag()]).toString('base64') }
}

/** The phone's side, for tests: open an envelope with the device's raw private key (32 bytes). Throws on any mismatch. */
export function openForTests(privateRaw, envelope) {
  if (envelope?.v !== VERSION) throw new Error('unsupported version')
  const privateKey = createPrivateKey({ key: Buffer.concat([PKCS8_X25519, privateRaw]), format: 'der', type: 'pkcs8' })
  const deviceRaw = createPublicKey(privateKey).export({ format: 'der', type: 'spki' }).subarray(SPKI_X25519.length)
  const ephemeralRaw = Buffer.from(envelope.epk, 'base64')
  const ephemeral = createPublicKey({ key: Buffer.concat([SPKI_X25519, ephemeralRaw]), format: 'der', type: 'spki' })
  const key = derive(diffieHellman({ privateKey, publicKey: ephemeral }), ephemeralRaw, deviceRaw)
  const box = Buffer.from(envelope.box, 'base64')
  const decipher = createDecipheriv('chacha20-poly1305', key, box.subarray(0, 12), { authTagLength: 16 })
  decipher.setAuthTag(box.subarray(box.length - 16))
  return JSON.parse(Buffer.concat([decipher.update(box.subarray(12, box.length - 16)), decipher.final()]).toString('utf8'))
}

/** The public half (base64) of a raw private key, for tests. */
export function publicKeyForTests(privateRaw) {
  const privateKey = createPrivateKey({ key: Buffer.concat([PKCS8_X25519, privateRaw]), format: 'der', type: 'pkcs8' })
  return createPublicKey(privateKey).export({ format: 'der', type: 'spki' }).subarray(SPKI_X25519.length).toString('base64')
}
