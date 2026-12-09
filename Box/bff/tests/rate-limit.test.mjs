/**
 * S07 R10 (a)(b)(c): redeem lockout, pair/status window cap, cookie flags.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'

import { buildDeviceCookie, clearDeviceCookie } from '../pair.mjs'
import { request } from './helpers.mjs'
import { envelope, jsonHeaders, pairDevice, startBff } from './s07-harness.mjs'

test('redeem lockout and status cap', async () => {
  const { bff, port } = await startBff({ statusMaxPerMin: 5 })
  try {
    const redeem = () =>
      request(port, '/bff/pair/redeem', {
        method: 'POST',
        headers: jsonHeaders,
        body: JSON.stringify({ token: 'bogus' }),
      })
    for (let i = 0; i < 5; i++) {
      const res = await redeem()
      assert.equal(res.status, 403)
      assert.deepEqual(
        JSON.parse(res.text),
        envelope('invalid_pairing_token', 'invalid or expired pairing token'),
      )
    }
    const sixth = await redeem()
    assert.equal(sixth.status, 429)
    assert.deepEqual(JSON.parse(sixth.text), envelope('rate_limited', 'Too many attempts. Try again in a minute.'))

    // E30: the 200 shape is unchanged until the window cap, then 429.
    for (let i = 0; i < 5; i++) {
      const res = await request(port, '/bff/pair/status')
      assert.equal(res.status, 200)
      assert.deepEqual(JSON.parse(res.text), { ok: true, paired: false, deviceId: null })
    }
    const capped = await request(port, '/bff/pair/status')
    assert.equal(capped.status, 429)
    assert.deepEqual(JSON.parse(capped.text), envelope('rate_limited', 'Too many attempts. Try again in a minute.'))
  } finally {
    await bff.close()
  }
})

test('status window rolls forward', async () => {
  let at = 1_700_000_000_000
  const { bff, port } = await startBff({ statusMaxPerMin: 2, now: () => at })
  try {
    assert.equal((await request(port, '/bff/pair/status')).status, 200)
    assert.equal((await request(port, '/bff/pair/status')).status, 200)
    assert.equal((await request(port, '/bff/pair/status')).status, 429)
    at += 61_000
    assert.equal((await request(port, '/bff/pair/status')).status, 200)
  } finally {
    await bff.close()
  }
})

test('cookie flags', async () => {
  assert.equal(
    buildDeviceCookie('abc'),
    'bff_device=abc; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=15552000',
  )
  assert.equal(clearDeviceCookie(), 'bff_device=; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=0')

  const { bff, port } = await startBff()
  try {
    const device = await pairDevice(port)
    assert.equal(device.setCookie, `bff_device=${device.secret}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=15552000`)
    const out = await request(port, '/bff/pair/disconnect', { method: 'POST', headers: { cookie: device.cookie } })
    assert.match(out.headers['set-cookie'][0], /Max-Age=0/)
  } finally {
    await bff.close()
  }
})
