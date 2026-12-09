/**
 * tests/ws.test.mjs — the JSON-RPC WebSocket bridge: the BFF terminates the
 * gateway's host/origin guard as a loopback peer, injects the token, and pipes
 * frames transparently. Auth is enforced before the upgrade.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { createServer } from '../server.mjs'
import { createFakeGateway, wsConnect } from './helpers.mjs'
import { MAC_HOST_HEADER, MAC_TOKEN, ORACLE_TOKEN, ownerHeaders, startTwoGateways } from './s08-harness.mjs'

const TOKEN = 'GATEWAY-SECRET-xyz789'
const LOGIN = 'owner@example.com'

async function harness() {
  const home = mkdtempSync(join(tmpdir(), 'bff-ws-'))
  const gateway = createFakeGateway({ token: TOKEN })
  const gwPort = await gateway.listen()
  const bff = createServer({
    hermesHome: home,
    stateDir: join(home, 'runtime', 'bff'),
    gatewayUrl: `http://127.0.0.1:${gwPort}`,
    gatewayToken: TOKEN,
    allowedLogin: LOGIN,
    staticDir: '',
  })
  const addr = await bff.listen(0)
  return { gateway, bff, port: addr.port }
}

test('WS bridge carries a JSON-RPC call through to the gateway', async () => {
  const { gateway, bff, port } = await harness()
  try {
    const ws = await wsConnect(port, '/api/ws?replay=true', { 'tailscale-user-login': LOGIN })
    const request = JSON.stringify({ jsonrpc: '2.0', id: 7, method: 'profiles.list', params: {} })
    ws.send(request)
    const reply = await ws.nextMessage()
    const parsed = JSON.parse(reply)
    assert.equal(parsed.id, 7)
    assert.equal(parsed.result.echo, 'profiles.list')
    assert.equal(parsed.result.marker, 'GATEWAY-OK')
    ws.close()

    // The upstream request carried the gateway token, kept replay=true, and did
    // NOT forward any client-supplied token.
    const upgrade = gateway.seen.find((s) => s.upgrade)
    assert.match(upgrade.url, new RegExp(`token=${TOKEN}`))
    assert.match(upgrade.url, /replay=true/)
    assert.equal(upgrade.headers.origin, `http://127.0.0.1:${gateway.server.address().port}`)
  } finally {
    await bff.close()
    await gateway.close()
  }
})

test('WS upgrade without identity is refused before reaching the gateway', async () => {
  const { gateway, bff, port } = await harness()
  try {
    await assert.rejects(() => wsConnect(port, '/api/ws', {}))
    assert.equal(gateway.seen.filter((s) => s.upgrade).length, 0)
  } finally {
    await bff.close()
    await gateway.close()
  }
})

test('upgrade to an unknown path is refused', async () => {
  const { gateway, bff, port } = await harness()
  try {
    await assert.rejects(() => wsConnect(port, '/api/not-ws', { 'tailscale-user-login': LOGIN }))
  } finally {
    await bff.close()
    await gateway.close()
  }
})

test('single gateway ws sends a loopback Origin', async () => {
  const { gateway, bff, port } = await harness()
  try {
    const ws = await wsConnect(port, '/api/ws', { 'tailscale-user-login': LOGIN })
    ws.close()
    const upgrade = gateway.seen.find((s) => s.upgrade)
    assert.equal(upgrade.headers.origin, `http://${upgrade.headers.host}`)
    assert.match(upgrade.headers.host, /^127\.0\.0\.1:\d+$/)
  } finally {
    await bff.close()
    await gateway.close()
  }
})

test('gw ws and loopback origin', async () => {
  const h = await startTwoGateways()
  try {
    const ws = await wsConnect(h.port, '/gw/mac/api/ws', ownerHeaders)
    ws.send(JSON.stringify({ jsonrpc: '2.0', id: 9, method: 'profiles.list', params: {} }))
    assert.equal(JSON.parse(await ws.nextMessage()).id, 9)
    ws.close()
    const upgrade = h.mac.seen.find((s) => s.upgrade)
    // R6: the Origin is the loopback authority we send as Host, never the gateway URL's authority.
    assert.equal(upgrade.headers.host, MAC_HOST_HEADER)
    assert.equal(upgrade.headers.origin, `http://${MAC_HOST_HEADER}`)
    assert.match(upgrade.url, new RegExp(`token=${MAC_TOKEN}`))
    assert.equal(h.oracle.seen.length, 0)

    // The bare upgrade still goes to the default gateway with its own token.
    const bare = await wsConnect(h.port, '/api/ws', ownerHeaders)
    bare.send(JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'x', params: {} }))
    await bare.nextMessage()
    bare.close()
    assert.match(h.oracle.seen.find((s) => s.upgrade).url, new RegExp(`token=${ORACLE_TOKEN}`))

    // An unknown gateway id is refused with no upstream contact.
    const macSeen = h.mac.seen.length
    const oracleSeen = h.oracle.seen.length
    await assert.rejects(() => wsConnect(h.port, '/gw/ghost/api/ws', ownerHeaders), /404 Not Found/)
    assert.equal(h.mac.seen.length, macSeen)
    assert.equal(h.oracle.seen.length, oracleSeen)
  } finally {
    await h.close()
  }
})
