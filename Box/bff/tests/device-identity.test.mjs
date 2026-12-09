/**
 * The BFF names the authenticated device to the gateway: every `/api/ws` upgrade it forwards carries
 * `device=<public handle>` (the fork trusts it as the client identity). A client-supplied `device` is
 * always dropped, the secret/token never reaches the URL, and a request without a paired device gets none.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'

import { createFakeGateway, request } from './helpers.mjs'
import { jsonHeaders, ownerHeaders, startBff } from './s07-harness.mjs'
import { rawWsClient, waitFor } from './raw-ws.mjs'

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

async function pair(port, client) {
  const create = await request(port, '/bff/pair/create', { method: 'POST', headers: ownerHeaders })
  const token = JSON.parse(create.text).url.split('#')[1]
  const redeem = await request(port, '/bff/pair/redeem', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ token, deviceLabel: 'phone', client }),
  })
  const body = JSON.parse(redeem.text)
  return { body, handle: body.device.id, cookie: redeem.headers['set-cookie'][0].split(';')[0] }
}

/** Open a socket and return the query of the upgrade URL the gateway saw (new upgrades only). */
async function forwardedQuery(h, path, headers) {
  const before = h.gateway.seen.filter((s) => s.upgrade).length
  const socket = await rawWsClient(h.port, path, headers)
  assert.ok(await waitFor(() => h.gateway.seen.filter((s) => s.upgrade).length > before))
  socket.destroy()
  const upgrades = h.gateway.seen.filter((s) => s.upgrade)
  return new URL(upgrades[upgrades.length - 1].url, 'http://x').searchParams
}

test('a Bearer iOS device: its handle is appended, no secret in the URL', async () => {
  const h = await startWithGateway()
  try {
    const ios = await pair(h.port, 'ios')
    const query = await forwardedQuery(h, '/api/ws', { authorization: `Bearer ${ios.body.deviceToken}` })
    assert.equal(query.get('device'), ios.handle)
    assert.equal(query.get('token'), 'sk-test-0000')
    assert.equal(query.getAll('device').length, 1)
    const upgrade = h.gateway.seen.find((s) => s.upgrade)
    assert.equal(upgrade.url.includes(ios.body.deviceToken), false)
    assert.equal(upgrade.url.includes(ios.body.secret ?? '\0'), false)
  } finally {
    await h.close()
  }
})

test('a cookie PWA device behind tailnet identity: handle appended on the bare and /gw/<id> paths', async () => {
  const h = await startWithGateway()
  try {
    const web = await pair(h.port, undefined)
    const headers = { ...ownerHeaders, cookie: web.cookie }
    const bare = await forwardedQuery(h, '/api/ws', headers)
    assert.equal(bare.get('device'), web.handle)
    const secretValue = web.cookie.split('=')[1]
    const routed = await forwardedQuery(h, '/gw/oracle/api/ws', headers)
    assert.equal(routed.get('device'), web.handle)
    for (const s of h.gateway.seen) assert.equal(String(s.url).includes(secretValue), false)
  } finally {
    await h.close()
  }
})

test('a client-supplied device is stripped and replaced; with no device it is simply removed', async () => {
  const h = await startWithGateway()
  try {
    const ios = await pair(h.port, 'ios')
    const spoof = await forwardedQuery(h, '/api/ws?device=device:evil&device=other&x=1', {
      authorization: `Bearer ${ios.body.deviceToken}`,
    })
    assert.deepEqual(spoof.getAll('device'), [ios.handle])
    assert.equal(spoof.get('x'), '1')

    const identityOnly = await forwardedQuery(h, '/api/ws?device=evil', ownerHeaders)
    assert.equal(identityOnly.has('device'), false)
    assert.equal(identityOnly.get('token'), 'sk-test-0000')
  } finally {
    await h.close()
  }
})

test('identity-only desktop and a revoked cookie get no device param', async () => {
  const h = await startWithGateway()
  try {
    const none = await forwardedQuery(h, '/api/ws', ownerHeaders)
    assert.equal(none.has('device'), false)

    const web = await pair(h.port, undefined)
    await request(h.port, `/bff/devices/${web.handle}`, { method: 'DELETE', headers: ownerHeaders })
    const revoked = await forwardedQuery(h, '/api/ws', { ...ownerHeaders, cookie: web.cookie })
    assert.equal(revoked.has('device'), false)
  } finally {
    await h.close()
  }
})

test('the display socket never gets a device param, and a supplied one is stripped', async () => {
  const h = await startWithGateway()
  try {
    const ios = await pair(h.port, 'ios')
    const query = await forwardedQuery(h, '/api/display/ws?device=evil', { authorization: `Bearer ${ios.body.deviceToken}` })
    assert.equal(query.has('device'), false)
  } finally {
    await h.close()
  }
})

test('logs and audit never carry a handle next to a token', async () => {
  const h = await startWithGateway()
  try {
    const ios = await pair(h.port, 'ios')
    await forwardedQuery(h, '/api/ws', { authorization: `Bearer ${ios.body.deviceToken}` })
    const everything = [...h.logs, JSON.stringify(h.bff.audit.read())].join('\n')
    assert.equal(everything.includes(ios.body.deviceToken), false)
    assert.equal(everything.includes('sk-test-0000'), false)
    assert.equal(everything.includes(ios.handle), false)
  } finally {
    await h.close()
  }
})
