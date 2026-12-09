/**
 * Grok Live's socket (`Tools/hermes-bot-grok-live`): the BFF bridges only that exact path, only to the box's own
 * gateway, with the same auth and token injection as `/api/ws`. The plugin's close codes (4503 no xAI sign-in,
 * 4401, 1009...) must reach the app unchanged. The upstream is scripted: nothing here reaches xAI.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { GROK_LIVE_SOCKET_PATH, createServer } from '../server.mjs'
import { ORACLE_TOKEN, OWNER_LOGIN, ownerHeaders, writeTokenFile } from './s08-harness.mjs'
import { clientFrame, closeFrame, createScriptedUpstream, rawWsClient, serverFrame, waitFor } from './raw-ws.mjs'

async function twoUpstreams(script) {
  const oracle = createScriptedUpstream(script)
  const mac = createScriptedUpstream(script)
  const oraclePort = await oracle.listen()
  const macPort = await mac.listen()
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'bff-grok-'))
  const gateways = [
    { id: 'oracle', label: 'Oracle', url: `http://127.0.0.1:${oraclePort}` },
    { id: 'mac', label: 'Mac', url: `http://127.0.0.1:${macPort}`, tokenFile: writeTokenFile(home) },
  ]
  const bff = createServer({
    hermesHome: home,
    stateDir: path.join(home, 'runtime', 'bff'),
    gateways,
    gatewayUrl: gateways[0].url,
    gatewayToken: ORACLE_TOKEN,
    allowedLogin: OWNER_LOGIN,
    staticDir: '',
    log: () => {},
  })
  const addr = await bff.listen(0)
  return {
    port: addr.port,
    oracle,
    mac,
    async close() {
      await bff.close()
      await oracle.close()
      await mac.close()
    },
  }
}

test('grok live socket: bare and default-gateway routes bridge with the box token, frames and close codes unchanged', async () => {
  const updated = serverFrame(0x1, JSON.stringify({ type: 'session.updated', session: {} }))
  const close = closeFrame(4503, 'Grok Live needs xAI on the Hermes box')
  const frames = Buffer.concat([updated, close])
  const h = await twoUpstreams((socket) => socket.write(frames))
  try {
    for (const route of [`${GROK_LIVE_SOCKET_PATH}?token=FORGED`, `/gw/oracle${GROK_LIVE_SOCKET_PATH}`]) {
      const client = await rawWsClient(h.port, route, ownerHeaders)
      client.send(clientFrame(0x1, JSON.stringify({ type: 'session.update', session: { instructions: 'x' } })))
      await waitFor(() => client.bytes().length >= frames.length)
      assert.deepEqual(client.bytes(), frames)
      assert.equal(client.bytes().subarray(-close.length).readUInt16BE(2), 4503)
      const upstreamUrl = new URL(h.oracle.seen.at(-1).url, 'http://x')
      assert.equal(upstreamUrl.pathname, GROK_LIVE_SOCKET_PATH)
      // The client's token is dropped; the box's own goes upstream; no device handle on this socket.
      assert.deepEqual(upstreamUrl.searchParams.getAll('token'), [ORACLE_TOKEN])
      assert.equal(upstreamUrl.searchParams.get('device'), null)
      client.destroy()
    }
  } finally {
    await h.close()
  }
})

test('grok live socket: only the exact path on the box gateway, never without the gate', async () => {
  const h = await twoUpstreams(() => {})
  try {
    const before = h.oracle.seen.length + h.mac.seen.length
    // Another gateway, an unknown one, a sibling path and a missing gate never reach an upstream.
    await assert.rejects(() => rawWsClient(h.port, `/gw/mac${GROK_LIVE_SOCKET_PATH}`, ownerHeaders), /404 Not Found/)
    await assert.rejects(() => rawWsClient(h.port, `/gw/ghost${GROK_LIVE_SOCKET_PATH}`, ownerHeaders), /404 Not Found/)
    await assert.rejects(() => rawWsClient(h.port, '/api/plugins/hermes-bot-grok-live/status', ownerHeaders), /404 Not Found/)
    await assert.rejects(() => rawWsClient(h.port, `${GROK_LIVE_SOCKET_PATH}/x`, ownerHeaders), /404 Not Found/)
    await assert.rejects(() => rawWsClient(h.port, '/api/plugins/kanban/events', ownerHeaders), /404 Not Found/)
    await assert.rejects(() => rawWsClient(h.port, GROK_LIVE_SOCKET_PATH, {}), /403 Forbidden/)
    assert.equal(h.oracle.seen.length + h.mac.seen.length, before)
  } finally {
    await h.close()
  }
})

test('grok live socket: a page from another site is refused, the app (no Origin, or its own) is not', async () => {
  const h = await twoUpstreams(() => {})
  try {
    const before = h.oracle.seen.length
    // The owner's tailnet identity rides along on a foreign page's upgrade; its Origin gives it away.
    for (const origin of ['https://evil.example', 'http://127.0.0.1', 'null']) {
      await assert.rejects(
        () => rawWsClient(h.port, GROK_LIVE_SOCKET_PATH, { ...ownerHeaders, Origin: origin }),
        /403 Forbidden/,
        origin,
      )
    }
    assert.equal(h.oracle.seen.length, before)
    for (const headers of [ownerHeaders, { ...ownerHeaders, Origin: 'https://127.0.0.1' }]) {
      const client = await rawWsClient(h.port, GROK_LIVE_SOCKET_PATH, headers)
      await waitFor(() => h.oracle.seen.length > before)
      client.destroy()
    }
  } finally {
    await h.close()
  }
})
