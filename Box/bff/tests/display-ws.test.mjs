/**
 * S18 R6, R7 (A6, A7): the Bot Screen socket and the pipe fidelity.
 *
 * The BFF only stops refusing `/api/display/ws` and `/gw/<id>/api/display/ws`: same auth, same token
 * injection, same verbatim bridge as `/api/ws`. The gateway keeps the lease, so every test here uses a
 * scripted upstream that plays the gateway's part and checks the bytes that cross.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { createServer } from '../server.mjs'
import { MAC_TOKEN, ORACLE_TOKEN, OWNER_LOGIN, ownerHeaders, writeTokenFile } from './s08-harness.mjs'
import { clientFrame, closeFrame, createScriptedUpstream, rawWsClient, serverFrame, waitFor } from './raw-ws.mjs'

/** A BFF in front of two scripted upstreams (oracle default, mac with its own token file). */
async function twoUpstreams(script) {
  const oracle = createScriptedUpstream(script)
  const mac = createScriptedUpstream(script)
  const oraclePort = await oracle.listen()
  const macPort = await mac.listen()
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'bff-display-'))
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

const SCREEN_FRAME = Buffer.from([0x00, 0xff, 0x10, 0x80, 0x7f, 0x00, 0x01]) // not valid UTF-8 on purpose
const CONTROL_TAKEN = 4000

test('display socket: both routes upgrade with the gateway token injected and frames cross unchanged', async () => {
  const close = closeFrame(CONTROL_TAKEN, 'control-taken')
  const frames = Buffer.concat([serverFrame(0x2, SCREEN_FRAME), close])
  const h = await twoUpstreams((socket) => socket.write(frames))
  try {
    for (const [route, upstream, token, ticket] of [
      ['/api/display/ws?ticket=T1', h.oracle, ORACLE_TOKEN, 'T1'],
      ['/gw/mac/api/display/ws?ticket=T2&viewer=v', h.mac, MAC_TOKEN, 'T2'],
    ]) {
      const client = await rawWsClient(h.port, route, ownerHeaders)
      client.send(clientFrame(0x2, Buffer.from([1, 2, 3, 4]))) // a viewer input frame, masked
      await waitFor(() => client.bytes().length >= frames.length)
      // The binary frame and the 4000 close frame arrive byte for byte.
      assert.deepEqual(client.bytes(), frames)
      assert.equal(client.bytes().subarray(-close.length).readUInt16BE(2), CONTROL_TAKEN)
      const upstreamUrl = new URL(upstream.seen.at(-1).url, 'http://x')
      assert.equal(upstreamUrl.pathname, '/api/display/ws')
      assert.equal(upstreamUrl.searchParams.get('token'), token)
      assert.equal(upstreamUrl.searchParams.get('ticket'), ticket)
      client.destroy()
    }
  } finally {
    await h.close()
  }
})

test('display socket: a client token is replaced; unknown gateways and callers without a gate never reach upstream', async () => {
  const h = await twoUpstreams(() => {})
  try {
    const forged = await rawWsClient(h.port, '/api/display/ws?token=FORGED&ticket=T', ownerHeaders)
    forged.destroy()
    const seen = new URL(h.oracle.seen.at(-1).url, 'http://x')
    assert.deepEqual(seen.searchParams.getAll('token'), [ORACLE_TOKEN])

    const before = h.oracle.seen.length + h.mac.seen.length
    await assert.rejects(() => rawWsClient(h.port, '/gw/ghost/api/display/ws', ownerHeaders), /404 Not Found/)
    await assert.rejects(() => rawWsClient(h.port, '/api/display/ws', {}), /403 Forbidden/)
    await assert.rejects(() => rawWsClient(h.port, '/gw/mac/api/display/ws', {}), /403 Forbidden/)
    // Only the two documented socket paths pass; a sibling path is still refused.
    await assert.rejects(() => rawWsClient(h.port, '/api/display/other', ownerHeaders), /404 Not Found/)
    await assert.rejects(() => rawWsClient(h.port, '/gw/mac/api/display/ws/x', ownerHeaders), /404 Not Found/)
    assert.equal(h.oracle.seen.length + h.mac.seen.length, before)
  } finally {
    await h.close()
  }
})

test('pipe fidelity: a server request frame and an open_requests result cross the bridge byte for byte', async () => {
  const serverRequest = serverFrame(
    0x1,
    JSON.stringify({
      jsonrpc: '2.0',
      id: 'srv-1',
      method: 'approval',
      params: { session_id: 's1', request_id: 'r1', tool_name: 'terminal', command: 'rm -rf build', choices: ['once', 'deny'] },
    }),
  )
  const resumeResult = serverFrame(
    0x1,
    JSON.stringify({
      jsonrpc: '2.0',
      id: 7,
      result: { session_id: 's1', open_requests: [{ id: 'srv-1', method: 'approval', replayed: true, params: { session_id: 's1', request_id: 'r1' } }] },
    }),
  )
  const unicode = serverFrame(0x1, JSON.stringify({ jsonrpc: '2.0', method: 'event', params: { text: 'Merhaba, çay ☕' } }))
  const frames = Buffer.concat([serverRequest, resumeResult, unicode])
  const answer = clientFrame(0x1, JSON.stringify({ jsonrpc: '2.0', id: 'srv-1', result: { resolved: true } }))
  const h = await twoUpstreams((socket, record) => {
    if (record.received.length >= answer.length) socket.write(frames)
  })
  try {
    const client = await rawWsClient(h.port, '/gw/oracle/api/ws', ownerHeaders)
    client.send(answer)
    await waitFor(() => client.bytes().length >= frames.length)
    assert.deepEqual(client.bytes(), frames) // gateway to client, untouched
    assert.deepEqual(h.oracle.seen.at(-1).received, answer) // client to gateway, still masked, untouched
    client.destroy()
  } finally {
    await h.close()
  }
})
