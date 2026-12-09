/**
 * tests/pair.test.mjs — device pairing: single use, expiry, replay, the
 * fragment-never-logged guarantee, cookie flags and revocation.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import {
  createPairing,
  DEVICE_COOKIE,
  DEVICE_COOKIE_MAX_AGE,
  parseCookies,
  timingSafeEqualStr,
} from '../pair.mjs'
import { createServer } from '../server.mjs'
import { request } from './helpers.mjs'

const LOGIN = 'owner@example.com'
const auth = { 'tailscale-user-login': LOGIN }

function pairingDir() {
  const home = mkdtempSync(join(tmpdir(), 'bff-pair-'))
  return { home, stateDir: join(home, 'runtime', 'bff') }
}

test('create -> one-time url with the token in the FRAGMENT only', () => {
  const { stateDir } = pairingDir()
  const at = 1_700_000_000_000
  const pairing = createPairing({ stateDir, now: () => at })
  const { url, expiresAt } = pairing.create({ host: 'box.tailnet.ts.net' })
  assert.match(url, /^https:\/\/box\.tailnet\.ts\.net\/pair#/)
  const token = url.split('#')[1]
  assert.ok(token.length >= 40) // 32 bytes base64url
  assert.equal(url.split('?').length, 1) // not in the query string
  assert.equal(expiresAt, Math.floor(at / 1000) + 300)
})

test('single use: a second redeem of the same token is rejected', () => {
  const { stateDir } = pairingDir()
  const pairing = createPairing({ stateDir })
  const token = pairing.create({ host: 'h' }).url.split('#')[1]
  const first = pairing.redeem({ token, deviceLabel: 'iPhone' })
  assert.equal(first.ok, true)
  assert.equal(first.device.label, 'iPhone')
  const second = pairing.redeem({ token, deviceLabel: 'iPhone' })
  assert.equal(second.ok, false)
  assert.equal(second.status, 403)
})

test('expiry: a token past its TTL is refused', () => {
  const { stateDir } = pairingDir()
  let at = 1_700_000_000_000
  const pairing = createPairing({ stateDir, now: () => at })
  const token = pairing.create({ host: 'h' }).url.split('#')[1]
  at += 301 * 1000
  const result = pairing.redeem({ token })
  assert.equal(result.ok, false)
})

test('brute force: 5 failed redeems then a global 429', () => {
  const { stateDir } = pairingDir()
  const pairing = createPairing({ stateDir })
  for (let i = 0; i < 5; i++) {
    const r = pairing.redeem({ token: `bogus-${i}` })
    assert.equal(r.status, 403)
  }
  const blocked = pairing.redeem({ token: 'bogus-6' })
  assert.equal(blocked.status, 429)
})

test('replay rejected after expiry window rolls past the failure guard', () => {
  const { stateDir } = pairingDir()
  let at = 1_700_000_000_000
  const pairing = createPairing({ stateDir, now: () => at })
  const token = pairing.create({ host: 'h' }).url.split('#')[1]
  assert.equal(pairing.redeem({ token }).ok, true)
  at += 2 * 60 * 1000 // new window
  assert.equal(pairing.redeem({ token }).ok, false) // consumed
})

test('cookie carries HttpOnly, Secure, SameSite=Strict, 180d Max-Age', () => {
  const { stateDir } = pairingDir()
  const pairing = createPairing({ stateDir })
  const token = pairing.create({ host: 'h' }).url.split('#')[1]
  const { cookie, secret } = pairing.redeem({ token })
  assert.match(cookie, new RegExp(`^${DEVICE_COOKIE}=${secret}`))
  assert.match(cookie, /HttpOnly/)
  assert.match(cookie, /Secure/)
  assert.match(cookie, /SameSite=Strict/)
  assert.match(cookie, new RegExp(`Max-Age=${DEVICE_COOKIE_MAX_AGE}`))
  assert.equal(DEVICE_COOKIE_MAX_AGE, 180 * 24 * 3600)
})

test('device auth from cookie; revoked device is rejected', () => {
  const { stateDir } = pairingDir()
  const pairing = createPairing({ stateDir })
  const token = pairing.create({ host: 'h' }).url.split('#')[1]
  const { device, secret } = pairing.redeem({ token })
  assert.ok(pairing.authFromCookie(`${DEVICE_COOKIE}=${secret}`))
  assert.equal(pairing.authFromCookie(`${DEVICE_COOKIE}=nope`), null)
  assert.equal(pairing.authFromCookie(`${DEVICE_COOKIE}=${device.id}`), null) // the handle is not a credential
  pairing.revoke(device.id)
  assert.equal(pairing.authFromCookie(`${DEVICE_COOKIE}=${secret}`), null)
})

test('revokeFromCookie removes only the cookie-named device', () => {
  const { stateDir } = pairingDir()
  const pairing = createPairing({ stateDir })
  const a = pairing.redeem({ token: pairing.create({ host: 'h' }).url.split('#')[1] })
  const b = pairing.redeem({ token: pairing.create({ host: 'h' }).url.split('#')[1] })
  const result = pairing.revokeFromCookie(`${DEVICE_COOKIE}=${a.secret}`)
  assert.equal(result.ok, true)
  assert.equal(result.revoked, 1)
  assert.equal(pairing.authFromCookie(`${DEVICE_COOKIE}=${a.secret}`), null)
  assert.ok(pairing.authFromCookie(`${DEVICE_COOKIE}=${b.secret}`)) // the other device is untouched
  assert.equal(pairing.revokeFromCookie('').ok, false)
})

test('tokens are never persisted in plaintext', () => {
  const { stateDir } = pairingDir()
  const pairing = createPairing({ stateDir })
  const token = pairing.create({ host: 'h' }).url.split('#')[1]
  pairing.redeem({ token })
  const devicesRaw = fs.readFileSync(join(stateDir, 'devices.json'), 'utf8')
  assert.equal(devicesRaw.includes(token), false)
})

test('timingSafeEqualStr and parseCookies behave', () => {
  assert.equal(timingSafeEqualStr('abcd', 'abcd'), true)
  assert.equal(timingSafeEqualStr('abcd', 'abce'), false)
  assert.equal(timingSafeEqualStr('abc', 'abcd'), false)
  assert.deepEqual(parseCookies(`${DEVICE_COOKIE}=x; other=y`), { [DEVICE_COOKIE]: 'x', other: 'y' })
})

// --- HTTP level -----------------------------------------------------------

async function harness(now) {
  const { home, stateDir } = pairingDir()
  const logs = []
  const bff = createServer({
    hermesHome: home,
    stateDir,
    gatewayUrl: 'http://127.0.0.1:9',
    gatewayToken: 'SECRET',
    allowedLogin: LOGIN,
    staticDir: '',
    publicHost: 'box.tailnet.ts.net',
    now,
    log: (m) => logs.push(m),
  })
  const addr = await bff.listen(0)
  return { bff, port: addr.port, logs }
}

test('HTTP: create requires identity; redeem is fragment-only; cookie unlocks /bff/devices', async () => {
  const { bff, port, logs } = await harness()
  try {
    const noIdentity = await request(port, '/bff/pair/create', { method: 'POST' })
    assert.equal(noIdentity.status, 403)

    const create = await request(port, '/bff/pair/create', { method: 'POST', headers: auth })
    assert.equal(create.status, 200)
    const { url, expiresAt } = JSON.parse(create.text)
    assert.match(url, /^https:\/\/box\.tailnet\.ts\.net\/pair#/)
    assert.equal(typeof expiresAt, 'number')
    const token = url.split('#')[1]

    const redeem = await request(port, '/bff/pair/redeem', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ token, deviceLabel: 'iPhone 15' }),
    })
    assert.equal(redeem.status, 200)
    const setCookie = redeem.headers['set-cookie'][0]
    assert.match(setCookie, /HttpOnly/)
    assert.match(setCookie, /Secure/)
    assert.match(setCookie, /SameSite=Strict/)
    const deviceId = setCookie.split(';')[0].split('=')[1]
    const handle = JSON.parse(redeem.text).device.id
    assert.notEqual(handle, deviceId) // the public handle is not the credential

    // The token must not appear in the redeem response or any log line.
    assert.equal(redeem.text.includes(token), false)
    for (const line of logs) assert.equal(line.includes(token), false)

    // A device cookie alone unlocks the normal routes (an installed app).
    const devices = await request(port, '/bff/devices', { headers: { cookie: `${DEVICE_COOKIE}=${deviceId}` } })
    assert.equal(devices.status, 200)
    assert.equal(JSON.parse(devices.text).devices.length, 1)
    assert.equal(devices.text.includes(token), false)

    // Replay of the same token is refused.
    const replay = await request(port, '/bff/pair/redeem', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ token }),
    })
    assert.equal(replay.status, 403)

    // Revoke, then the cookie stops working.
    const del = await request(port, `/bff/devices/${handle}`, { method: 'DELETE', headers: auth })
    assert.equal(JSON.parse(del.text).revoked, 1)
    const after = await request(port, '/bff/devices', { headers: { cookie: `${DEVICE_COOKIE}=${deviceId}` } })
    assert.equal(after.status, 403)
  } finally {
    await bff.close()
  }
})

test('HTTP: POST /bff/pair/disconnect revokes this device and a removed device is rejected everywhere', async () => {
  const { bff, port } = await harness()
  try {
    const create = await request(port, '/bff/pair/create', { method: 'POST', headers: auth })
    const token = JSON.parse(create.text).url.split('#')[1]
    const redeem = await request(port, '/bff/pair/redeem', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ token, deviceLabel: 'iPhone 15' }),
    })
    const deviceId = redeem.headers['set-cookie'][0].split(';')[0].split('=')[1]

    // The device can reach the authed doors before disconnecting.
    const before = await request(port, '/bff/devices', { headers: { cookie: `${DEVICE_COOKIE}=${deviceId}` } })
    assert.equal(before.status, 200)

    const off = await request(port, '/bff/pair/disconnect', {
      method: 'POST',
      headers: { cookie: `${DEVICE_COOKIE}=${deviceId}` },
    })
    assert.equal(off.status, 200)
    assert.equal(JSON.parse(off.text).revoked, 1)
    // The response clears the device cookie.
    assert.match(off.headers['set-cookie'][0], /Max-Age=0/)

    // The revoked device is now rejected on the device list AND on the proxied /api/* door.
    const denied = await request(port, '/bff/devices', { headers: { cookie: `${DEVICE_COOKIE}=${deviceId}` } })
    assert.equal(denied.status, 403)
    const deniedApi = await request(port, '/api/profiles', { headers: { cookie: `${DEVICE_COOKIE}=${deviceId}` } })
    assert.equal(deniedApi.status, 403)
  } finally {
    await bff.close()
  }
})

test('HTTP: pair status is cookie only: GET /bff/pair/status answers from the device cookie ALONE, never the tailnet identity', async () => {
  const { bff, port } = await harness()
  try {
    // A perfect tailnet identity is NOT pairing: the phone is on the tailnet either way. 200, false.
    const identityOnly = await request(port, '/bff/pair/status', { headers: auth })
    assert.equal(identityOnly.status, 200)
    assert.equal(JSON.parse(identityOnly.text).paired, false)

    // Reachable with no identity header at all too, and still a 200 (never 401, so the PWA can
    // never mistake "not paired" for an auth failure).
    const bare = await request(port, '/bff/pair/status')
    assert.equal(bare.status, 200)
    assert.equal(JSON.parse(bare.text).paired, false)

    // Redeem a device: the cookie alone now reads paired, and only the first 6 chars of the id leak.
    const create = await request(port, '/bff/pair/create', { method: 'POST', headers: auth })
    const token = JSON.parse(create.text).url.split('#')[1]
    const redeem = await request(port, '/bff/pair/redeem', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ token, deviceLabel: 'iPhone 15' }),
    })
    const deviceId = redeem.headers['set-cookie'][0].split(';')[0].split('=')[1]
    const handle = JSON.parse(redeem.text).device.id

    const paired = await request(port, '/bff/pair/status', { headers: { cookie: `${DEVICE_COOKIE}=${deviceId}` } })
    assert.equal(paired.status, 200)
    const body = JSON.parse(paired.text)
    assert.equal(body.paired, true)
    assert.equal(body.deviceId, handle.slice(0, 6))
    assert.equal(body.deviceId.length, 6)
    assert.equal(paired.text.includes(token), false)
    assert.equal(paired.headers['cache-control'], 'no-store')

    // Removing the device from the desktop 'Paired devices' list must revoke its cookie IMMEDIATELY:
    // the very next status probe is paired:false.
    const del = await request(port, `/bff/devices/${handle}`, { method: 'DELETE', headers: auth })
    assert.equal(JSON.parse(del.text).revoked, 1)
    const after = await request(port, '/bff/pair/status', { headers: { cookie: `${DEVICE_COOKIE}=${deviceId}` } })
    assert.equal(after.status, 200)
    assert.equal(JSON.parse(after.text).paired, false)
  } finally {
    await bff.close()
  }
})

test('HTTP: a used pairing token redeems as a calm 403 on the second scan', async () => {
  const { bff, port } = await harness()
  try {
    const create = await request(port, '/bff/pair/create', { method: 'POST', headers: auth })
    const token = JSON.parse(create.text).url.split('#')[1]
    const first = await request(port, '/bff/pair/redeem', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ token, deviceLabel: 'iPhone 15' }),
    })
    assert.equal(first.status, 200)
    // A re-scan of the same code: single-use, so the BFF refuses it with a clear reason and no device.
    const second = await request(port, '/bff/pair/redeem', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ token, deviceLabel: 'iPhone 15' }),
    })
    assert.equal(second.status, 403)
    const reason = JSON.parse(second.text).error.message
    assert.equal(reason, 'invalid or expired pairing token')
    assert.equal(second.headers['set-cookie'], undefined)
    assert.equal(second.text.includes(token), false)
  } finally {
    await bff.close()
  }
})
