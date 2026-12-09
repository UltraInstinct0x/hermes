/**
 * S07 R10(d): the Origin check on cookie- or identity-authenticated mutations.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'

import { request } from './helpers.mjs'
import { envelope, jsonHeaders, ownerHeaders, pairDevice, startBff } from './s07-harness.mjs'

const REFUSED = envelope('forbidden', 'This request did not come from the app.')

test('mutation origin check', async () => {
  const { bff, port, logs } = await startBff({ publicHost: 'box.tailnet.ts.net' })
  try {
    const device = await pairDevice(port)

    // E28: a foreign Origin with a valid cookie is refused and the device survives.
    const evil = await request(port, '/bff/pair/disconnect', {
      method: 'POST',
      headers: { cookie: device.cookie, origin: 'https://evil.example' },
    })
    assert.equal(evil.status, 403)
    assert.deepEqual(JSON.parse(evil.text), REFUSED)
    assert.equal(bff.pairing.listDevices().length, 1)
    assert.ok(logs.some((l) => l.startsWith('error forbidden: ') && l.includes('origin mismatch')))

    // A cross-origin identity-authenticated POST is refused too, and the "null" origin is foreign.
    const identityPost = await request(port, '/bff/presence', {
      method: 'POST',
      headers: { ...ownerHeaders, ...jsonHeaders, origin: 'https://evil.example' },
      body: JSON.stringify({ surface: 'phone', active: true }),
    })
    assert.equal(identityPost.status, 403)
    assert.deepEqual(JSON.parse(identityPost.text), REFUSED)
    const nullOrigin = await request(port, '/bff/push/unsubscribe', {
      method: 'POST',
      headers: { ...ownerHeaders, ...jsonHeaders, origin: 'null' },
      body: '{}',
    })
    assert.equal(nullOrigin.status, 403)

    // GET routes are unaffected by Origin.
    const get = await request(port, '/bff/devices', { headers: { ...ownerHeaders, origin: 'https://evil.example' } })
    assert.equal(get.status, 200)

    // No Origin header (curl, same-origin navigation) is allowed.
    const bare = await request(port, '/bff/push/unsubscribe', {
      method: 'POST',
      headers: { ...ownerHeaders, ...jsonHeaders },
      body: '{}',
    })
    assert.equal(bare.status, 200)

    // The request Host also counts as the app origin.
    const sameHost = await request(port, '/bff/push/unsubscribe', {
      method: 'POST',
      headers: { ...ownerHeaders, ...jsonHeaders, origin: `https://127.0.0.1:${port}` },
      body: '{}',
    })
    assert.equal(sameHost.status, 200)

    // E29: the public host matches, the device is revoked and the cookie cleared.
    const ok = await request(port, '/bff/pair/disconnect', {
      method: 'POST',
      headers: { cookie: device.cookie, origin: 'https://box.tailnet.ts.net' },
    })
    assert.equal(ok.status, 200)
    assert.equal(bff.pairing.listDevices().length, 0)
    assert.match(ok.headers['set-cookie'][0], /Max-Age=0/)
  } finally {
    await bff.close()
  }
})
