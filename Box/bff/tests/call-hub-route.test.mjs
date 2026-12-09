/**
 * S19 section 11: the call hub socket `/api/call/ws` and `/gw/<id>/api/call/ws`.
 *
 * A scripted fake hub plays the hub's part on loopback. Nothing here talks to a real hub, gateway or voice
 * service. The checks: the route does not exist by default, the gate matches the gateway upgrade, the hub
 * sees only headers the BFF built, bytes and close codes cross untouched, limits and revocation hold.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { buildUpstreamRequest } from '../ws-bridge.mjs'
import { identityHandle, resolveCallHub } from '../call-hub-route.mjs'
import { request } from './helpers.mjs'
import { jsonHeaders, ownerHeaders, startBff, OWNER_LOGIN } from './s07-harness.mjs'
import { clientFrame, closeFrame, createScriptedUpstream, rawWsClient, serverFrame, waitFor } from './raw-ws.mjs'

const HUB_SECRET = 'f'.repeat(64)

async function startWithHub({ script = () => {}, hub = {}, bff = {} } = {}) {
  const fake = createScriptedUpstream(script)
  const hubPort = await fake.listen()
  const started = await startBff({
    callHub: { enabled: true, host: '127.0.0.1', port: hubPort, gatewayId: 'oracle', secret: HUB_SECRET, secretFile: '/nonexistent', ...hub },
    ...bff,
  })
  return {
    ...started,
    fake,
    async close() {
      await started.bff.close()
      await fake.close()
    },
  }
}

async function pairIos(port) {
  const create = await request(port, '/bff/pair/create', { method: 'POST', headers: ownerHeaders })
  const token = JSON.parse(create.text).url.split('#')[1]
  const redeem = await request(port, '/bff/pair/redeem', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ token, deviceLabel: 'My iPhone', client: 'ios' }),
  })
  const body = JSON.parse(redeem.text)
  return { handle: body.device.id, token: body.deviceToken, cookie: redeem.headers['set-cookie'][0].split(';')[0] }
}

test('disabled by default: no BFF_CALL_HUB_URL means the route does not exist and health says so', async () => {
  const fake = createScriptedUpstream(() => {})
  await fake.listen()
  const { bff, port } = await startBff()
  try {
    await assert.rejects(() => rawWsClient(port, '/api/call/ws', ownerHeaders), /404 Not Found/)
    await assert.rejects(() => rawWsClient(port, '/gw/oracle/api/call/ws', ownerHeaders), /404 Not Found/)
    assert.equal(fake.seen.length, 0)
    const health = JSON.parse((await request(port, '/bff/health')).text)
    assert.equal(health.callHub, 'disabled')
  } finally {
    await bff.close()
    await fake.close()
  }
})

test('config: unset, malformed and non-loopback addresses keep the route disabled', () => {
  const logs = []
  const log = (line) => logs.push(line)
  assert.equal(resolveCallHub({}, { log }).enabled, false)
  assert.equal(resolveCallHub({ BFF_CALL_HUB_URL: 'not a url' }, { log }).enabled, false)
  assert.equal(resolveCallHub({ BFF_CALL_HUB_URL: 'http://10.0.0.5:8791' }, { log }).enabled, false)
  assert.equal(resolveCallHub({ BFF_CALL_HUB_URL: 'https://127.0.0.1:8791' }, { log }).enabled, false)
  const ok = resolveCallHub({ BFF_CALL_HUB_URL: 'http://127.0.0.1:8791', HERMES_HOME: '/h' }, { log, defaultGatewayId: 'oracle' })
  assert.deepEqual([ok.enabled, ok.host, ok.port, ok.gatewayId], [true, '127.0.0.1', 8791, 'oracle'])
  assert.equal(ok.secretFile, path.join('/h', 'runtime', 'bot-hub', 'hub-secret'))
  assert.equal(logs.length, 3)
})

test('the hub sees the secret and the device headers, built by the BFF; client copies are gone', async () => {
  const h = await startWithHub()
  try {
    const ios = await pairIos(h.port)
    const client = await rawWsClient(h.port, '/api/call/ws?device=EVIL&token=EVIL&x=1', {
      authorization: `Bearer ${ios.token}`,
      cookie: ios.cookie,
      'x-hermes-hub-secret': 'EVIL',
      'x-hermes-device': 'EVIL-HANDLE',
      'x-hermes-device-kind': 'desktop',
      'X-Hermes-Device-Label': 'EVIL',
      'x-hermes-extra': 'EVIL',
    })
    assert.ok(await waitFor(() => h.fake.seen.length === 1))
    const seen = h.fake.seen[0]
    assert.equal(seen.url, '/call/ws') // no client query, fixed hub path
    assert.equal(seen.headers['x-hermes-hub-secret'], HUB_SECRET)
    assert.equal(seen.headers['x-hermes-device'], ios.handle)
    assert.equal(seen.headers['x-hermes-device-kind'], 'ios')
    assert.equal(seen.headers['x-hermes-device-label'], 'My iPhone')
    assert.equal(seen.headers['x-hermes-extra'], undefined)
    for (const name of ['authorization', 'cookie', 'tailscale-user-login']) assert.equal(seen.headers[name], undefined)
    assert.equal(JSON.stringify(seen.headers).includes('EVIL'), false)
    client.destroy()
  } finally {
    await h.close()
  }
})

test('caller kinds: a cookie PWA is pwa, tailnet identity alone is a derived desktop handle', async () => {
  const h = await startWithHub()
  try {
    const web = await pairIos(h.port) // any paired device; use only its cookie here
    const viaCookie = await rawWsClient(h.port, '/gw/oracle/api/call/ws', { ...ownerHeaders, cookie: web.cookie })
    const viaIdentity = await rawWsClient(h.port, '/api/call/ws', ownerHeaders)
    assert.ok(await waitFor(() => h.fake.seen.length === 2))
    const [a, b] = h.fake.seen
    assert.equal(a.headers['x-hermes-device'], web.handle)
    assert.equal(a.headers['x-hermes-device-kind'], 'pwa')
    assert.equal(b.headers['x-hermes-device'], identityHandle(OWNER_LOGIN))
    assert.match(b.headers['x-hermes-device'], /^id-[0-9a-f]{16}$/)
    assert.equal(b.headers['x-hermes-device-kind'], 'desktop')
    assert.equal(JSON.stringify(b.headers).includes(OWNER_LOGIN), false)
    viaCookie.destroy()
    viaIdentity.destroy()
  } finally {
    await h.close()
  }
})

test('auth failures never reach the hub: no auth, bad token, cookie alone, foreign Origin, unknown gateway, sibling path', async () => {
  const h = await startWithHub()
  try {
    const ios = await pairIos(h.port)
    await assert.rejects(() => rawWsClient(h.port, '/api/call/ws', {}), /403 Forbidden/)
    await assert.rejects(() => rawWsClient(h.port, '/api/call/ws', { authorization: 'Bearer nope' }), /403 Forbidden/)
    // A cookie never authorizes an upgrade (same rule as the gateway socket).
    await assert.rejects(() => rawWsClient(h.port, '/api/call/ws', { cookie: ios.cookie }), /403 Forbidden/)
    await assert.rejects(() => rawWsClient(h.port, '/api/call/ws', { ...ownerHeaders, origin: 'https://evil.example' }), /403 Forbidden/)
    await assert.rejects(() => rawWsClient(h.port, '/gw/ghost/api/call/ws', ownerHeaders), /404 Not Found/)
    await assert.rejects(() => rawWsClient(h.port, '/api/call/ws/x', ownerHeaders), /404 Not Found/)
    await assert.rejects(() => rawWsClient(h.port, '/api/call/other', ownerHeaders), /404 Not Found/)
    await assert.rejects(() => rawWsClient(h.port, '/call/ws', ownerHeaders), /404 Not Found/)
    assert.equal(h.fake.seen.length, 0)
  } finally {
    await h.close()
  }
})

test('a hub fronting another gateway is only reachable under its own /gw/<id>', async () => {
  const h = await startWithHub({ hub: { gatewayId: 'mac' } })
  try {
    await assert.rejects(() => rawWsClient(h.port, '/api/call/ws', ownerHeaders), /404 Not Found/)
    await assert.rejects(() => rawWsClient(h.port, '/gw/oracle/api/call/ws', ownerHeaders), /404 Not Found/)
    assert.equal(h.fake.seen.length, 0)
  } finally {
    await h.close()
  }
})

test('binary frames and close codes cross the bridge byte for byte, both directions', async () => {
  const pcm = Buffer.from([0x02, 0, 0, 0, 7, 0xff, 0x00, 0x80, 0x7f]) // a downlink audio frame, not UTF-8
  const close = closeFrame(1013, 'busy')
  const frames = Buffer.concat([serverFrame(0x2, pcm), serverFrame(0x1, '{"type":"pong"}'), close])
  const h = await startWithHub({ script: (socket, record) => record.received.length >= 11 && socket.write(frames) })
  try {
    const client = await rawWsClient(h.port, '/api/call/ws', ownerHeaders)
    const up = clientFrame(0x2, Buffer.from([0x01, 0, 0, 0, 1, 9, 9, 9])) // uplink audio, masked
    client.send(up)
    await waitFor(() => client.bytes().length >= frames.length)
    assert.deepEqual(client.bytes(), frames)
    assert.equal(client.bytes().subarray(-close.length).readUInt16BE(2), 1013)
    assert.deepEqual(h.fake.seen[0].received, up)
    client.destroy()
  } finally {
    await h.close()
  }
})

test('limits: opens per minute and sockets held at once are capped per caller, and audited without secrets', async () => {
  const h = await startWithHub({ bff: { callWsMaxPerMin: 3, callWsMaxConcurrent: 2 } })
  try {
    const a = await rawWsClient(h.port, '/api/call/ws', ownerHeaders)
    const b = await rawWsClient(h.port, '/api/call/ws', ownerHeaders)
    await assert.rejects(() => rawWsClient(h.port, '/api/call/ws', ownerHeaders), /429/)
    a.destroy()
    // the slot frees once the bridge has torn the closed socket down: the third open of the minute
    let c = null
    for (let i = 0; i < 50 && !c; i++) {
      c = await rawWsClient(h.port, '/api/call/ws', ownerHeaders).catch(() => null)
      if (!c) await new Promise((r) => setTimeout(r, 20))
    }
    assert.ok(c, 'a slot should free after a closed socket')
    await assert.rejects(() => rawWsClient(h.port, '/api/call/ws', ownerHeaders), /429/)
    for (const s of [b, c]) s.destroy()
    const lines = h.bff.audit.read()
    assert.equal(lines.filter((l) => l.event === 'call.ws.open').length, 3)
    assert.ok(lines.some((l) => l.event === 'call.ws.refuse' && l.detail.reason === 'too_many_open'))
    assert.ok(lines.some((l) => l.event === 'call.ws.refuse' && l.detail.reason === 'rate_limited'))
    const everything = JSON.stringify(lines) + h.logs.join('\n') + fs.readFileSync(h.bff.audit.path, 'utf8')
    assert.equal(everything.includes(HUB_SECRET), false)
    assert.equal(everything.includes(OWNER_LOGIN), false)
  } finally {
    await h.close()
  }
})

test('revoking a device closes its call socket', async () => {
  const h = await startWithHub()
  try {
    const ios = await pairIos(h.port)
    const client = await rawWsClient(h.port, '/api/call/ws', { authorization: `Bearer ${ios.token}` })
    const res = await request(h.port, `/bff/devices/${encodeURIComponent(ios.handle)}`, { method: 'DELETE', headers: ownerHeaders })
    assert.equal(res.status, 200)
    assert.equal(await Promise.race([client.closed, new Promise((r) => setTimeout(() => r('open'), 1500))]), true)
  } finally {
    await h.close()
  }
})

test('the secret comes from the hub file when no env value is set, read lazily; absent it fails closed with 503', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bff-hubsecret-'))
  const secretFile = path.join(dir, 'hub-secret')
  const h = await startWithHub({ hub: { secret: '', secretFile } })
  try {
    await assert.rejects(() => rawWsClient(h.port, '/api/call/ws', ownerHeaders), /503/)
    assert.equal(h.fake.seen.length, 0)
    fs.writeFileSync(secretFile, `${'a'.repeat(64)}\n`, { mode: 0o600 }) // the hub started later
    const client = await rawWsClient(h.port, '/api/call/ws', ownerHeaders)
    assert.ok(await waitFor(() => h.fake.seen.length === 1))
    assert.equal(h.fake.seen[0].headers['x-hermes-hub-secret'], 'a'.repeat(64))
    client.destroy()
  } finally {
    await h.close()
  }
})

test('an unreachable hub is a 502 and an audit line, never a hang', async () => {
  const h = await startWithHub({ hub: { port: 9 } })
  try {
    await assert.rejects(() => rawWsClient(h.port, '/api/call/ws', ownerHeaders), /502/)
    assert.ok(await waitFor(() => h.bff.audit.read().some((l) => l.detail.reason === 'hub_unreachable')))
  } finally {
    await h.close()
  }
})

test('buildUpstreamRequest: extra headers cannot split the request or override the bridge-owned ones', () => {
  const text = buildUpstreamRequest({
    path: '/call/ws',
    hostHeader: '127.0.0.1:1',
    extraHeaders: {
      'x-ok': 'fine',
      'x-split': 'a\r\nX-Injected: 1',
      'bad name': 'v',
      Host: 'evil',
      Upgrade: 'evil',
      'Sec-WebSocket-Key': 'evil',
    },
  })
  assert.match(text, /x-ok: fine\r\n/)
  assert.equal(text.includes('X-Injected'), false)
  assert.equal(text.includes('bad name'), false)
  assert.equal(text.includes('evil'), false)
  assert.equal(text.match(/^Host:/gm).length, 1)
})
