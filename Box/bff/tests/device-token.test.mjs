/**
 * S18 R2 (A1, A2): the native client's device token. `POST /bff/pair/redeem {client:"ios"}` returns a
 * separate bearer secret once, stored hashed; `Authorization: Bearer` works on HTTP routes and on the
 * `/api/ws` upgrade (a fake upstream here); a wrong or revoked token is refused with the closed
 * envelope; revoking a device closes its open sockets.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import crypto from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

import { createFakeGateway } from './helpers.mjs'
import { request } from './helpers.mjs'
import { envelope, jsonHeaders, ownerHeaders, startBff } from './s07-harness.mjs'
import { rawWsClient, waitFor } from './raw-ws.mjs'

const UNAUTHORIZED = envelope('unauthorized', 'You are not allowed to do that.')
const sha256 = (text) => crypto.createHash('sha256').update(text).digest('base64url')

/** Pair a device through the real routes; `client` is passed straight to redeem. */
async function pair(port, client) {
  const create = await request(port, '/bff/pair/create', { method: 'POST', headers: ownerHeaders })
  const token = JSON.parse(create.text).url.split('#')[1]
  const redeem = await request(port, '/bff/pair/redeem', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ token, deviceLabel: 'phone', client }),
  })
  return { body: JSON.parse(redeem.text), text: redeem.text, setCookie: redeem.headers['set-cookie'][0] }
}

async function startWithGateway() {
  const gateway = createFakeGateway({ token: 'sk-test-0000' })
  const gwPort = await gateway.listen()
  const started = await startBff({ gatewayUrl: `http://127.0.0.1:${gwPort}` })
  return {
    ...started,
    gateway,
    async close() {
      await started.bff.close()
      await gateway.close()
    },
  }
}

test('redeem with client ios returns the device token once; the store holds only hashes', async () => {
  const h = await startBff()
  try {
    const ios = await pair(h.port, 'ios')
    const { deviceToken } = ios.body
    assert.match(deviceToken, /^[A-Za-z0-9_-]{43}$/) // 32 random bytes, base64url
    const raw = fs.readFileSync(path.join(h.stateDir, 'devices.json'), 'utf8')
    assert.equal(raw.includes(deviceToken), false)
    assert.equal(JSON.parse(raw)[0].tokenHash, sha256(deviceToken))

    // Never again: the listing and the status door carry no token.
    const list = await request(h.port, '/bff/devices', { headers: ownerHeaders })
    assert.equal(list.text.includes(deviceToken), false)

    // The PWA path is unchanged: no client field, no token.
    const web = await pair(h.port, undefined)
    assert.equal('deviceToken' in web.body, false)
    assert.equal('tokenHash' in JSON.parse(fs.readFileSync(path.join(h.stateDir, 'devices.json'), 'utf8'))[1], false)
    for (const line of h.logs) assert.equal(line.includes(deviceToken), false)
  } finally {
    await h.bff.close()
  }
})

test('Bearer device token is accepted on device routes; wrong and revoked tokens get the closed envelope', async () => {
  const h = await startWithGateway()
  try {
    const { body } = await pair(h.port, 'ios')
    const bearer = { authorization: `Bearer ${body.deviceToken}` }

    const own = await request(h.port, '/bff/devices', { headers: bearer })
    assert.equal(own.status, 200)
    assert.deepEqual(JSON.parse(own.text).devices.map((d) => d.id), [body.device.id])
    const status = await request(h.port, '/bff/pair/status', { headers: bearer })
    assert.equal(JSON.parse(status.text).paired, true)

    // The token is never forwarded upstream; the gateway sees only its own.
    const proxied = await request(h.port, '/api/profiles', { headers: bearer })
    assert.equal(proxied.status, 200)
    assert.equal(h.gateway.seen.at(-1).headers.authorization, undefined)
    assert.equal(h.gateway.seen.at(-1).headers['x-hermes-session-token'], 'sk-test-0000')

    const wrong = await request(h.port, '/bff/devices', { headers: { authorization: 'Bearer not-the-token' } })
    assert.equal(wrong.status, 403)
    assert.deepEqual(JSON.parse(wrong.text), UNAUTHORIZED)
    assert.equal((await request(h.port, '/api/profiles', { headers: { authorization: 'Basic abc' } })).status, 403)
    // The device id (handle) is not the credential either.
    const asHandle = await request(h.port, '/bff/devices', { headers: { authorization: `Bearer ${body.device.id}` } })
    assert.equal(asHandle.status, 403)

    const revoke = await request(h.port, `/bff/devices/${body.device.id}`, { method: 'DELETE', headers: bearer })
    assert.deepEqual(JSON.parse(revoke.text), { ok: true, revoked: 1 })
    const revoked = await request(h.port, '/bff/devices', { headers: bearer })
    assert.equal(revoked.status, 403)
    assert.deepEqual(JSON.parse(revoked.text), UNAUTHORIZED)
  } finally {
    await h.close()
  }
})

test('the token issue is audited with a 6 character handle and no secret', async () => {
  const h = await startBff()
  try {
    const { body } = await pair(h.port, 'ios')
    const issued = h.bff.audit.read().filter((e) => e.event === 'device.token.issue')
    assert.equal(issued.length, 1)
    assert.deepEqual(issued[0].detail, { deviceId6: body.device.id.slice(0, 6) })
    assert.equal(JSON.stringify(h.bff.audit.read()).includes(body.deviceToken), false)
  } finally {
    await h.bff.close()
  }
})

test('the /api/ws upgrade accepts a device token without identity, and refuses a wrong one', async () => {
  const h = await startWithGateway()
  try {
    const { body } = await pair(h.port, 'ios')
    const socket = await rawWsClient(h.port, '/api/ws', { authorization: `Bearer ${body.deviceToken}` })
    assert.ok(await waitFor(() => h.gateway.seen.some((s) => s.upgrade)))
    // The device token never goes upstream, the gateway token does.
    const upgrade = h.gateway.seen.find((s) => s.upgrade)
    assert.equal(upgrade.headers.authorization, undefined)
    assert.match(upgrade.url, /token=sk-test-0000/)
    socket.destroy()

    const before = h.gateway.seen.length
    await assert.rejects(() => rawWsClient(h.port, '/api/ws', { authorization: 'Bearer wrong' }), /403 Forbidden/)
    await assert.rejects(() => rawWsClient(h.port, '/api/ws', {}), /403 Forbidden/)
    assert.equal(h.gateway.seen.length, before)
  } finally {
    await h.close()
  }
})

test('revoking a device closes its open socket (desktop revoke and self revoke); others stay open', async () => {
  const h = await startWithGateway()
  try {
    const a = (await pair(h.port, 'ios')).body
    const b = (await pair(h.port, 'ios')).body
    const sockA = await rawWsClient(h.port, '/api/ws', { authorization: `Bearer ${a.deviceToken}` })
    const sockB = await rawWsClient(h.port, '/gw/oracle/api/ws', { authorization: `Bearer ${b.deviceToken}` })
    // An identity-only socket is not tied to a device and must survive.
    const desktop = await rawWsClient(h.port, '/api/ws', ownerHeaders)

    await request(h.port, `/bff/devices/${a.device.id}`, { method: 'DELETE', headers: ownerHeaders })
    assert.equal(await Promise.race([sockA.closed, new Promise((r) => setTimeout(() => r('open'), 2000))]), true)
    const stillOpen = await Promise.race([sockB.closed, new Promise((r) => setTimeout(() => r('open'), 150))])
    assert.equal(stillOpen, 'open')

    await request(h.port, '/bff/pair/disconnect', { method: 'POST', headers: { authorization: `Bearer ${b.deviceToken}` } })
    assert.equal(await Promise.race([sockB.closed, new Promise((r) => setTimeout(() => r('open'), 2000))]), true)
    const desktopState = await Promise.race([desktop.closed, new Promise((r) => setTimeout(() => r('open'), 150))])
    assert.equal(desktopState, 'open')
    desktop.destroy()
  } finally {
    await h.close()
  }
})
