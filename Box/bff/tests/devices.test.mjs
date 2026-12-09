/**
 * S07 R1-R3: device-revoke ownership and listing scope.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'

import { request } from './helpers.mjs'
import { envelope, ownerHeaders, pairDevice, startBff } from './s07-harness.mjs'

const FORBIDDEN = envelope('forbidden', 'A device may only revoke itself.')

test('cookie may only revoke itself', async () => {
  const { bff, port } = await startBff()
  try {
    const a = await pairDevice(port, 'A')
    const b = await pairDevice(port, 'B')

    const refused = await request(port, `/bff/devices/${b.id}`, { method: 'DELETE', headers: { cookie: a.cookie } })
    assert.equal(refused.status, 403)
    assert.deepEqual(JSON.parse(refused.text), FORBIDDEN)
    assert.equal(bff.pairing.listDevices().some((d) => d.id === b.id), true)

    // E7: a partial id is also a foreign id.
    const partial = await request(port, `/bff/devices/${b.id.slice(0, 6)}`, {
      method: 'DELETE',
      headers: { cookie: a.cookie },
    })
    assert.equal(partial.status, 403)
    assert.deepEqual(JSON.parse(partial.text), FORBIDDEN)
    assert.equal(bff.pairing.listDevices().length, 2)

    const allowed = await request(port, `/bff/devices/${b.id}`, { method: 'DELETE', headers: ownerHeaders })
    assert.equal(allowed.status, 200)
    assert.deepEqual(JSON.parse(allowed.text), { ok: true, revoked: 1 })
    assert.equal(bff.pairing.listDevices().some((d) => d.id === b.id), false)
  } finally {
    await bff.close()
  }
})

test('a paired phone that also carries the tailnet identity header keeps device rights only', async () => {
  const { bff, port } = await startBff()
  try {
    const a = await pairDevice(port, 'A')
    const b = await pairDevice(port, 'B')
    const res = await request(port, `/bff/devices/${b.id}`, {
      method: 'DELETE',
      headers: { ...ownerHeaders, cookie: a.cookie },
    })
    assert.equal(res.status, 403)
    assert.equal(bff.pairing.listDevices().length, 2)
  } finally {
    await bff.close()
  }
})

test('self revoke and idempotent unknown', async () => {
  const { bff, port } = await startBff()
  try {
    const a = await pairDevice(port, 'A')
    const self = await request(port, `/bff/devices/${a.id}`, { method: 'DELETE', headers: { cookie: a.cookie } })
    assert.equal(self.status, 200)
    assert.deepEqual(JSON.parse(self.text), { ok: true, revoked: 1 })
    const after = await request(port, '/bff/devices', { headers: { cookie: a.cookie } })
    assert.equal(after.status, 403) // the cookie no longer authenticates

    const unknown = await request(port, '/bff/devices/nonexistent', { method: 'DELETE', headers: ownerHeaders })
    assert.equal(unknown.status, 200)
    assert.deepEqual(JSON.parse(unknown.text), { ok: true, revoked: 0 })
  } finally {
    await bff.close()
  }
})

test('device listing scope', async () => {
  const { bff, port } = await startBff()
  try {
    const a = await pairDevice(port, 'A')
    const b = await pairDevice(port, 'B')

    const mine = await request(port, '/bff/devices', { headers: { cookie: a.cookie } })
    assert.equal(mine.status, 200)
    const rows = JSON.parse(mine.text).devices
    assert.equal(rows.length, 1)
    assert.equal(rows[0].id, a.id)
    assert.equal(mine.text.includes(b.id), false)

    const all = await request(port, '/bff/devices', { headers: ownerHeaders })
    const ids = JSON.parse(all.text).devices.map((d) => d.id)
    assert.deepEqual(ids.sort(), [a.id, b.id].sort())
  } finally {
    await bff.close()
  }
})
