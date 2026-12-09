/**
 * tests/proxy.test.mjs — the authenticated reverse proxy: the gateway token is
 * attached upstream, never echoes to the browser, client credentials are
 * stripped, fs queries are guarded and bodies are size-capped.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { Readable } from 'node:stream'

import { createNodeFetch, proxyRequest } from '../proxy.mjs'
import { createServer } from '../server.mjs'
import { createFakeGateway, request } from './helpers.mjs'

const TOKEN = 'GATEWAY-SECRET-abc123'
const LOGIN = 'owner@example.com'

async function harness({ maxBytes } = {}) {
  const home = mkdtempSync(join(tmpdir(), 'bff-proxy-'))
  const gateway = createFakeGateway({ token: TOKEN })
  const gwPort = await gateway.listen()
  const bff = createServer({
    hermesHome: home,
    stateDir: join(home, 'runtime', 'bff'),
    gatewayUrl: `http://127.0.0.1:${gwPort}`,
    gatewayToken: TOKEN,
    allowedLogin: LOGIN,
    staticDir: '',
    maxBytes: maxBytes ?? 20 * 1024 * 1024,
  })
  const addr = await bff.listen(0)
  return { gateway, bff, port: addr.port, home }
}

const auth = { 'tailscale-user-login': LOGIN }

test('REST proxy forwards with the gateway token and strips client credentials', async () => {
  const { gateway, bff, port } = await harness()
  try {
    const res = await request(port, '/api/profiles', {
      headers: {
        ...auth,
        authorization: 'Bearer CLIENT-FORGED',
        'x-hermes-session-token': 'CLIENT-FORGED-TOKEN',
      },
    })
    assert.equal(res.status, 200)
    assert.deepEqual(JSON.parse(res.text).path, '/api/profiles')

    const seen = gateway.seen.at(-1)
    assert.equal(seen.headers['x-hermes-session-token'], TOKEN) // BFF token wins
    assert.equal(seen.headers.authorization, undefined) // client credential dropped
    assert.equal(seen.headers.host, `127.0.0.1:${gateway.server.address().port}`)
  } finally {
    await bff.close()
    await gateway.close()
  }
})

test('the gateway token NEVER appears in the proxied response (body or headers)', async () => {
  const { gateway, bff, port } = await harness()
  try {
    const res = await request(port, '/api/sessions', { headers: auth })
    assert.equal(res.status, 200)
    assert.equal(res.text.includes(TOKEN), false)
    for (const value of Object.values(res.headers)) {
      assert.equal(String(value).includes(TOKEN), false)
    }
  } finally {
    await bff.close()
    await gateway.close()
  }
})

test('unauthenticated proxy request is refused before reaching the gateway', async () => {
  const { gateway, bff, port } = await harness()
  try {
    const before = gateway.seen.length
    const res = await request(port, '/api/profiles')
    assert.equal(res.status, 403)
    assert.equal(gateway.seen.length, before)
  } finally {
    await bff.close()
    await gateway.close()
  }
})

test('/api/fs/* forwards only the guarded query keys (path, profile)', async () => {
  const { gateway, bff, port } = await harness()
  try {
    const res = await request(
      port,
      '/api/fs/read-data-url?path=/tmp/x.png&profile=hermesbot&evil=1&cmd=rm',
      { headers: auth },
    )
    assert.equal(res.status, 200)
    const seen = gateway.seen.at(-1)
    assert.match(seen.url, /path=%2Ftmp%2Fx\.png/)
    assert.match(seen.url, /profile=hermesbot/)
    assert.equal(seen.url.includes('evil'), false)
    assert.equal(seen.url.includes('cmd'), false)
  } finally {
    await bff.close()
    await gateway.close()
  }
})

test('request bodies over the cap are rejected with 413', async () => {
  const { gateway, bff, port } = await harness({ maxBytes: 1024 })
  try {
    const res = await request(port, '/api/image/attach', {
      method: 'POST',
      headers: { ...auth, 'content-type': 'application/octet-stream' },
      body: Buffer.alloc(4096, 'a'),
    })
    assert.equal(res.status, 413)
  } finally {
    await bff.close()
    await gateway.close()
  }
})

function fakeRequest() {
  return Object.assign(new Readable({ read() {} }), { method: 'GET', headers: {} })
}

test('host override', async () => {
  // S08 R4: the upstream Host is the descriptor's hostHeader; with none it is the URL's own host.
  const seen = []
  const fetchImpl = async (url, init) => {
    seen.push({ url: String(url), headers: init.headers })
    return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } })
  }
  const res = { writeHead() {}, end() {} }
  const run = async (gateway) => {
    await proxyRequest(fakeRequest(), res, { gateway, token: 'sk-test-0000', url: new URL('http://x/api/profiles'), fetchImpl })
    return seen.at(-1)
  }
  const mac = await run({ url: 'https://mac.tail0000.ts.net:8443', hostHeader: '127.0.0.1:9120' })
  assert.equal(mac.headers.host, '127.0.0.1:9120')
  assert.equal(new URL(mac.url).host, 'mac.tail0000.ts.net:8443')
  const oracle = await run({ url: 'http://127.0.0.1:19119' })
  assert.equal(oracle.headers.host, '127.0.0.1:19119')
  // The legacy single-url form (older callers) is unchanged.
  await proxyRequest(fakeRequest(), res, { gatewayUrl: 'http://127.0.0.1:19119', token: 't', url: new URL('http://x/api/a'), fetchImpl })
  assert.equal(seen.at(-1).headers.host, '127.0.0.1:19119')
})

test('node transport sends the Host override on the wire', async () => {
  // Global fetch ignores a Host override; the BFF transport must not.
  const gateway = createFakeGateway({ token: TOKEN })
  const port = await gateway.listen()
  try {
    const res = await createNodeFetch()(`http://127.0.0.1:${port}/api/profiles`, { headers: { host: '127.0.0.1:9120' } })
    assert.equal(res.status, 200)
    assert.equal(gateway.seen.at(-1).headers.host, '127.0.0.1:9120')
  } finally {
    await gateway.close()
  }
})
