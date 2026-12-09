/**
 * S08 R2, R4: /gw/<id>/api/* routing, the bare default, unknown ids and the upstream Host override.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { request } from './helpers.mjs'
import { MAC_HOST_HEADER, MAC_TOKEN, ORACLE_TOKEN, ownerHeaders, startTwoGateways } from './s08-harness.mjs'

test('gw rest routing', async () => {
  const h = await startTwoGateways()
  try {
    const res = await request(h.port, '/gw/mac/api/profiles?x=1', { headers: ownerHeaders })
    assert.equal(res.status, 200)
    assert.deepEqual(JSON.parse(res.text), { ok: true, path: '/api/profiles?x=1' })
    const seen = h.mac.seen.at(-1)
    assert.equal(seen.url, '/api/profiles?x=1')
    assert.equal(seen.headers.host, MAC_HOST_HEADER)
    assert.equal(seen.headers['x-hermes-session-token'], MAC_TOKEN)
    assert.equal(h.oracle.seen.length, 0)
  } finally {
    await h.close()
  }
})

test('bare api stays default', async () => {
  const h = await startTwoGateways()
  try {
    const res = await request(h.port, '/api/profiles', { headers: ownerHeaders })
    assert.equal(res.status, 200)
    assert.equal(h.oracle.seen.at(-1).url, '/api/profiles')
    assert.equal(h.oracle.seen.at(-1).headers['x-hermes-session-token'], ORACLE_TOKEN)
    assert.equal(h.mac.seen.length, 0)
    // the explicit oracle prefix reaches the same gateway
    await request(h.port, '/gw/oracle/api/profiles', { headers: ownerHeaders })
    assert.equal(h.oracle.seen.length, 2)
    assert.equal(h.mac.seen.length, 0)
  } finally {
    await h.close()
  }
})

test('unknown gw refused', async () => {
  const h = await startTwoGateways()
  try {
    const res = await request(h.port, '/gw/nope/api/profiles', { headers: ownerHeaders })
    assert.equal(res.status, 404)
    assert.deepEqual(JSON.parse(res.text), { ok: false, error: { code: 'not_found', message: 'That was not found.' } })
    // a malformed prefix is refused the same way, and nothing was contacted
    const odd = await request(h.port, '/gw/mac/notapi', { headers: ownerHeaders })
    assert.equal(odd.status, 404)
    assert.equal(h.oracle.seen.length + h.mac.seen.length, 0)
    // the other gateways stay reachable
    assert.equal((await request(h.port, '/gw/mac/api/profiles', { headers: ownerHeaders })).status, 200)
  } finally {
    await h.close()
  }
})

test('gw route needs the same gate as /api', async () => {
  const h = await startTwoGateways()
  try {
    assert.equal((await request(h.port, '/gw/mac/api/profiles')).status, 403)
    assert.equal(h.mac.seen.length, 0)
  } finally {
    await h.close()
  }
})

test('loopback host and no public url', async () => {
  // The URL host is the MagicDNS-style name, the Host we send is the loopback authority.
  const calls = []
  const fetchImpl = async (url, init) => {
    calls.push({ url: String(url), headers: init.headers })
    return new Response(JSON.stringify({ profiles: [] }), { status: 200, headers: { 'content-type': 'application/json' } })
  }
  const h = await startTwoGateways({
    macUrl: 'https://mac.tail0000.ts.net:8443',
    bffOverrides: { fetchImpl },
  })
  try {
    const res = await request(h.port, '/gw/mac/api/profiles', { headers: ownerHeaders })
    assert.equal(res.status, 200)
    assert.equal(new URL(calls[0].url).host, 'mac.tail0000.ts.net:8443')
    assert.equal(calls[0].headers.host, '127.0.0.1:9120')
    assert.equal(calls[0].headers['X-Hermes-Session-Token'], MAC_TOKEN)
  } finally {
    await h.close()
  }
  // E10 guard: without a hostHeader the header we send is the URL's own host, so production MUST set it.
  const bare = await startTwoGateways({
    macUrl: 'https://mac.tail0000.ts.net:8443',
    macExtra: { hostHeader: undefined },
    bffOverrides: { fetchImpl },
  })
  try {
    await request(bare.port, '/gw/mac/api/profiles', { headers: ownerHeaders })
    assert.equal(calls.at(-1).headers.host, 'mac.tail0000.ts.net:8443')
  } finally {
    await bare.close()
  }
  // The BFF never sets a public URL on any gateway: no source file in Box/bff does.
  const dir = path.join(path.dirname(fileURLToPath(import.meta.url)), '..')
  for (const file of fs.readdirSync(dir).filter((f) => f.endsWith('.mjs'))) {
    assert.doesNotMatch(fs.readFileSync(path.join(dir, file), 'utf8'), /public_url\s*[:=]/, file)
  }
})
