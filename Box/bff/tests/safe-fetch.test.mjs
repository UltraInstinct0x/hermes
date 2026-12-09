/**
 * S07 R4-R7: the shared safe-fetch guard. Fakes only: no socket, no real DNS.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

import {
  SAFE_FETCH_MAX_BYTES,
  SAFE_FETCH_TIMEOUT_MS,
  blockedHostReason,
  isSafeFetchUrl,
  resolveSafeAddress,
  safeFetch,
} from '../safe-fetch.mjs'
import { request } from './helpers.mjs'

// The rich card needs the page parsers from the old desktop app (`electron/link-preview.mjs`, loaded by
// ../linkpreview.mjs from ../../electron). That tree is not in this repo and not on the box either, so the
// route answers the plain card there; the rich-card check runs only where the parsers exist.
const HAS_LINK_PARSERS = fs.existsSync(fileURLToPath(new URL('../../../electron/link-preview.mjs', import.meta.url)))
import { startBff } from './s07-harness.mjs'

const PUBLIC = [{ address: '93.184.216.34', family: 4 }]
const lookupPublic = async () => PUBLIC

function htmlResponse(body = '<title>x</title>', type = 'text/html; charset=utf-8') {
  return new Response(body, { status: 200, headers: { 'content-type': type } })
}

function redirectTo(location) {
  return new Response(null, { status: 302, headers: { location } })
}

test('hostile host table', () => {
  const table = [
    [['127.0.0.1', '127.9.9.9'], 'IPv4 loopback'],
    [['0.0.0.0'], 'IPv4 unspecified'],
    [['10.0.0.5'], 'IPv4 private'],
    [['172.16.0.1', '172.31.255.254'], 'IPv4 private'],
    [['192.168.1.1'], 'IPv4 private'],
    [['169.254.169.254'], 'IPv4 link-local'],
    [['100.64.0.1', '100.127.255.254', '100.100.100.200'], 'IPv4 carrier-grade NAT (tailnet)'],
    [['224.0.0.1'], 'IPv4 multicast'],
    [['::', '0:0:0:0:0:0:0:0'], 'IPv6 unspecified'],
    [['::1'], 'IPv6 loopback'],
    [['fd00::1', 'fcff::1'], 'IPv6 unique-local'],
    [['fe80::1'], 'IPv6 link-local'],
    [['localhost', 'api.localhost'], 'localhost'],
    [['printer.local'], 'reserved name .local'],
    [['metadata.google.internal', 'metadata.aws.internal'], 'metadata host'],
  ]
  for (const [hosts, reason] of table) {
    for (const host of hosts) assert.equal(blockedHostReason(host), reason, host)
  }
  assert.equal(blockedHostReason('example.com'), null)
  assert.equal(blockedHostReason('93.184.216.34'), null)
  // The rest of the R5 ranges.
  for (const host of ['192.0.0.8', '198.18.0.1', '198.19.255.255', '240.0.0.1', '255.255.255.255']) {
    assert.notEqual(blockedHostReason(host), null, host)
  }
  // IPv4-mapped IPv6 is judged by the embedded address, bracketed literals are unwrapped.
  assert.notEqual(blockedHostReason('::ffff:127.0.0.1'), null)
  assert.notEqual(blockedHostReason('[::ffff:7f00:1]'), null)
  assert.equal(blockedHostReason('2606:4700::1111'), null)
  assert.equal(isSafeFetchUrl('https://example.com/a'), true)
  assert.equal(isSafeFetchUrl('https://[::1]/'), false)
  assert.equal(isSafeFetchUrl('http://example.com/'), false)
})

test('dns rebound name is refused', async () => {
  let fetched = 0
  const fetchImpl = async () => {
    fetched++
    return htmlResponse()
  }
  const rebind = await safeFetch('https://rebind.example/', {
    fetchImpl,
    lookupImpl: async () => [{ address: '10.0.0.7', family: 4 }],
  })
  assert.equal(rebind.ok, false)
  assert.equal(rebind.reason, 'name resolves to a blocked address')
  assert.equal(fetched, 0)

  // One bad answer among good ones still refuses the name.
  const mixed = await resolveSafeAddress('mixed.example', {
    lookupImpl: async () => [...PUBLIC, { address: '100.64.0.9', family: 4 }],
  })
  assert.equal(mixed, 'name resolves to a blocked address')

  const failed = await safeFetch('https://nxdomain.example/', {
    fetchImpl,
    lookupImpl: async () => {
      throw Object.assign(new Error('getaddrinfo ENOTFOUND'), { code: 'ENOTFOUND' })
    },
  })
  assert.deepEqual({ ok: failed.ok, reason: failed.reason }, { ok: false, reason: 'dns lookup failed' })

  const ok = await safeFetch('https://public.example/', { fetchImpl, lookupImpl: lookupPublic })
  assert.equal(ok.ok, true)
  assert.equal(ok.contentType, 'text/html')
  assert.equal(fetched, 1)
})

test('scheme redirects and headers', async () => {
  const never = async () => assert.fail('must not fetch')
  const http = await safeFetch('http://example.com/', { fetchImpl: never, lookupImpl: lookupPublic })
  assert.equal(http.reason, 'scheme is not https')
  const creds = await safeFetch('https://user:pw@example.com/', { fetchImpl: never, lookupImpl: lookupPublic })
  assert.equal(creds.reason, 'credentials in url')
  assert.equal(creds.url, 'https://user:pw@example.com/')

  // E12: the hop to the metadata address is never fetched.
  const calls = []
  const toMetadata = await safeFetch('https://example.com/', {
    lookupImpl: lookupPublic,
    fetchImpl: async (u) => {
      calls.push(u)
      return redirectTo('https://169.254.169.254/latest/meta-data/')
    },
  })
  assert.equal(toMetadata.reason, 'redirect to a blocked target')
  assert.deepEqual(calls, ['https://example.com/'])

  // A redirect to a name that resolves privately is also blocked.
  const rebindHop = await safeFetch('https://example.com/', {
    fetchImpl: async () => redirectTo('https://evil.example/'),
    lookupImpl: async (host) => (host === 'evil.example' ? [{ address: '192.168.0.9', family: 4 }] : PUBLIC),
  })
  assert.equal(rebindHop.reason, 'redirect to a blocked target')

  // E13: four chained redirects exceed the budget of three.
  let hops = 0
  const chain = await safeFetch('https://example.com/0', {
    lookupImpl: lookupPublic,
    fetchImpl: async () => redirectTo(`https://example.com/${++hops}`),
  })
  assert.equal(chain.reason, 'too many redirects')
  assert.equal(hops, 4)

  // Three redirects are fine.
  let n = 0
  const three = await safeFetch('https://example.com/0', {
    lookupImpl: lookupPublic,
    fetchImpl: async () => (n++ < 3 ? redirectTo(`https://example.com/${n}`) : htmlResponse()),
  })
  assert.equal(three.ok, true)
  assert.equal(three.finalUrl, 'https://example.com/3')

  // E14: content type.
  const zip = await safeFetch('https://example.com/', {
    lookupImpl: lookupPublic,
    fetchImpl: async () => htmlResponse('PK', 'application/zip'),
  })
  assert.equal(zip.reason, 'content-type not allowed')

  // E17: no cookie, no authorization, manual redirects, set-cookie stripped from the result.
  let seen
  const clean = await safeFetch('https://example.com/', {
    lookupImpl: lookupPublic,
    fetchImpl: async (u, options) => {
      seen = options
      return new Response('<p>hi</p>', {
        status: 200,
        headers: { 'content-type': 'text/html', 'set-cookie': 'sid=abc' },
      })
    },
  })
  assert.equal(clean.ok, true)
  assert.equal(seen.redirect, 'manual')
  const sentHeaders = Object.keys(seen.headers).map((h) => h.toLowerCase())
  assert.equal(sentHeaders.includes('cookie'), false)
  assert.equal(sentHeaders.includes('authorization'), false)
  assert.equal(JSON.stringify(clean).includes('sid=abc'), false)
})

test('cap and timeout', async () => {
  const big = 'a'.repeat(2 * 1024 * 1024)
  const capped = await safeFetch('https://example.com/', {
    lookupImpl: lookupPublic,
    fetchImpl: async () => htmlResponse(big),
  })
  assert.equal(capped.ok, true)
  assert.equal(capped.body.length, SAFE_FETCH_MAX_BYTES)
  assert.equal(SAFE_FETCH_MAX_BYTES, 1_048_576)
  assert.equal(SAFE_FETCH_TIMEOUT_MS, 6_000)

  const started = Date.now()
  const slow = await safeFetch('https://example.com/', {
    lookupImpl: lookupPublic,
    fetchImpl: () => new Promise(() => {}),
    timeoutMs: 60,
  })
  assert.equal(slow.reason, 'timeout')
  assert.equal(slow.ok, false)
  assert.ok(Date.now() - started < 2_000)
})

test('link-preview route is honest', async (t) => {
  let fetched = 0
  const { bff, port, logs } = await startBff({
    linkPreviewFetchImpl: async () => {
      fetched++
      return htmlResponse('PK', 'application/zip')
    },
    lookupImpl: async (host) => (host === 'rebind.example' ? [{ address: '10.1.1.1', family: 4 }] : PUBLIC),
  })
  try {
    const headers = { 'tailscale-user-login': 'owner@example.com' }
    const literal = await request(port, `/bff/link-preview?url=${encodeURIComponent('https://127.0.0.1/')}`, { headers })
    assert.equal(literal.status, 200)
    assert.deepEqual(JSON.parse(literal.text), { kind: 'plain', url: 'https://127.0.0.1/' })

    const rebind = await request(port, `/bff/link-preview?url=${encodeURIComponent('https://rebind.example/x')}`, { headers })
    assert.deepEqual(JSON.parse(rebind.text), { kind: 'plain', url: 'https://rebind.example/x' })
    assert.equal(fetched, 0)

    // A fetched page that is not allowed (zip) is also the honest plain card, never an error string.
    const bare = await request(port, `/bff/link-preview?url=${encodeURIComponent('https://public.example/')}`, { headers })
    assert.deepEqual(JSON.parse(bare.text), { kind: 'plain', url: 'https://public.example/' })
    for (const word of ['Error', 'ENOTFOUND', ' at ']) assert.equal(bare.text.includes(word), false)

    if (!HAS_LINK_PARSERS) {
      t.diagnostic('rich-card check skipped: electron/link-preview.mjs is not in this tree (nor on the box)')
      assert.equal(logs.some((l) => l.includes('sk-test-0000')), false)
      return
    }
    const og = await startBff({
      linkPreviewFetchImpl: async () => htmlResponse('<html><head><title>Hello</title><meta property="og:title" content="Hello"></head></html>'),
      lookupImpl: lookupPublic,
    })
    try {
      const res = await request(og.port, `/bff/link-preview?url=${encodeURIComponent('https://public.example/p')}`, { headers })
      assert.equal(JSON.parse(res.text).kind, 'link')
    } finally {
      await og.bff.close()
    }
    assert.equal(logs.some((l) => l.includes('sk-test-0000')), false)
  } finally {
    await bff.close()
  }
})
