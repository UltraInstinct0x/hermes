/**
 * S18 R10 (A9, second half): a `devices.json` written before hashing (plaintext `id`) is migrated at
 * start to `secretHash` plus a new public handle, and the paired cookie keeps working.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import crypto from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { DEVICE_COOKIE, createPairing, migrateLegacyDevices } from '../pair.mjs'
import { request } from './helpers.mjs'
import { ownerHeaders, startBff } from './s07-harness.mjs'

const OLD_ID = 'legacyPlaintextDeviceId0123456'
const sha256 = (text) => crypto.createHash('sha256').update(text).digest('base64url')

function legacyState() {
  const stateDir = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'bff-hash-')), 'runtime', 'bff')
  fs.mkdirSync(stateDir, { recursive: true })
  const file = path.join(stateDir, 'devices.json')
  fs.writeFileSync(file, JSON.stringify([{ id: OLD_ID, label: 'old iPhone', createdAt: 1000, lastSeenAt: 2000 }]), { mode: 0o600 })
  return { stateDir, file }
}

test('migrateLegacyDevices: old id becomes sha256 secretHash, handle is new, plaintext is dropped', () => {
  const { devices, migrated } = migrateLegacyDevices([{ id: OLD_ID, label: 'x', createdAt: 1, lastSeenAt: 2 }])
  assert.equal(migrated, 1)
  assert.equal(devices[0].secretHash, sha256(OLD_ID))
  assert.equal('id' in devices[0], false)
  assert.ok(devices[0].handle && devices[0].handle !== OLD_ID)
  assert.deepEqual([devices[0].label, devices[0].createdAt, devices[0].lastSeenAt], ['x', 1, 2])
})

test('creating the pairing migrates the file once; the old cookie value still authenticates', () => {
  const { stateDir, file } = legacyState()
  const pairing = createPairing({ stateDir })
  assert.equal(pairing.migrated, 1)

  const raw = fs.readFileSync(file, 'utf8')
  assert.equal(raw.includes(OLD_ID), false) // no plaintext lingers on disk
  const [record] = JSON.parse(raw)
  assert.equal(record.secretHash, sha256(OLD_ID))
  assert.equal(fs.statSync(file).mode & 0o777, 0o600)

  const device = pairing.authFromCookie(`${DEVICE_COOKIE}=${OLD_ID}`)
  assert.ok(device)
  assert.equal(device.id, record.handle) // the API id is now the public handle
  assert.notEqual(device.id, OLD_ID)
  assert.equal(pairing.authFromCookie(`${DEVICE_COOKIE}=${record.handle}`), null) // the handle is no credential
  assert.equal(pairing.authFromCookie(`${DEVICE_COOKIE}=${sha256(OLD_ID)}`), null) // nor is the hash

  // A second start changes nothing: same handle, nothing to migrate.
  const again = createPairing({ stateDir })
  assert.equal(again.migrated, 0)
  assert.equal(JSON.parse(fs.readFileSync(file, 'utf8'))[0].handle, record.handle)
})

test('a migrated device works end to end through the server and appears under its handle only', async () => {
  const stateDir = legacyState().stateDir
  const { bff, port, logs } = await startBff({ stateDir })
  try {
    const status = await request(port, '/bff/pair/status', { headers: { cookie: `${DEVICE_COOKIE}=${OLD_ID}` } })
    assert.equal(JSON.parse(status.text).paired, true)
    const list = await request(port, '/bff/devices', { headers: ownerHeaders })
    const rows = JSON.parse(list.text).devices
    assert.equal(rows.length, 1)
    assert.equal(list.text.includes(OLD_ID), false)
    assert.equal(list.text.includes('secretHash'), false)
    // Revocation works by handle and ends the old cookie.
    await request(port, `/bff/devices/${rows[0].id}`, { method: 'DELETE', headers: ownerHeaders })
    const after = await request(port, '/bff/pair/status', { headers: { cookie: `${DEVICE_COOKIE}=${OLD_ID}` } })
    assert.equal(JSON.parse(after.text).paired, false)
    for (const line of logs) assert.equal(line.includes(OLD_ID), false)
  } finally {
    await bff.close()
  }
})

test('new devices are stored hashed from the start: no plaintext cookie value in devices.json', async () => {
  const { bff, port, stateDir } = await startBff()
  try {
    const create = await request(port, '/bff/pair/create', { method: 'POST', headers: ownerHeaders })
    const token = JSON.parse(create.text).url.split('#')[1]
    const redeem = await request(port, '/bff/pair/redeem', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ token, deviceLabel: 'fresh' }),
    })
    const secret = redeem.headers['set-cookie'][0].split(';')[0].split('=')[1]
    const raw = fs.readFileSync(path.join(stateDir, 'devices.json'), 'utf8')
    assert.equal(raw.includes(secret), false)
    assert.equal(JSON.parse(raw)[0].secretHash, sha256(secret))
  } finally {
    await bff.close()
  }
})
