/**
 * S08 R1, R14, R15: the gateway config, the token file and the Mac runbook in the README.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { loadConfig } from '../server.mjs'
import { request } from './helpers.mjs'
import { MAC_TOKEN, ownerHeaders, startTwoGateways, writeTokenFile } from './s08-harness.mjs'

const TWO_GATEWAYS = [
  { id: 'oracle', label: 'Oracle', url: 'http://127.0.0.1:19119' },
  {
    id: 'mac',
    label: 'Mac',
    url: 'https://mac.tail0000.ts.net:8443',
    hostHeader: '127.0.0.1:9120',
    tokenFile: '/home/ubuntu/.hermes/runtime/bff/gateway-mac.token',
  },
]

test('config parses gateway list', () => {
  // E1: unset means exactly today's single gateway.
  const single = loadConfig({ HERMES_GATEWAY_URL: 'http://127.0.0.1:19119' }, { log: () => {} })
  assert.deepEqual(single.gateways, [{ id: 'oracle', label: 'Oracle', url: 'http://127.0.0.1:19119' }])
  assert.equal(single.gatewayUrl, 'http://127.0.0.1:19119')

  // The documented two-gateway JSON parses to both entries with the exact fields.
  const lines = []
  const two = loadConfig({ BFF_GATEWAYS: JSON.stringify(TWO_GATEWAYS) }, { log: (l) => lines.push(l) })
  assert.deepEqual(two.gateways, TWO_GATEWAYS)
  assert.equal(two.gatewayUrl, 'http://127.0.0.1:19119')
  assert.deepEqual(lines, [])

  // E5: every malformed shape logs exactly one error line and falls back to the single default.
  const malformed = [
    'not json',
    '{}',
    '[]',
    JSON.stringify([{ label: 'x', url: 'http://a' }]),
    JSON.stringify([{ id: 'Bad Id', label: 'x', url: 'http://a' }]),
    JSON.stringify([{ id: 'a', url: 'http://a' }]),
    JSON.stringify([{ id: 'a', label: 'A', url: 'ftp://a' }]),
    JSON.stringify([{ id: 'a', label: 'A', url: 'http://a', tokenFile: 'relative.token' }]),
    JSON.stringify([
      { id: 'a', label: 'A', url: 'http://a' },
      { id: 'a', label: 'B', url: 'http://b' },
    ]),
  ]
  for (const text of malformed) {
    const logged = []
    const config = loadConfig({ BFF_GATEWAYS: text, HERMES_GATEWAY_URL: 'http://127.0.0.1:19119' }, { log: (l) => logged.push(l) })
    assert.equal(logged.length, 1, text)
    assert.match(logged[0], /BFF_GATEWAYS is malformed/)
    assert.doesNotMatch(logged[0], /not json/)
    assert.deepEqual(config.gateways, [{ id: 'oracle', label: 'Oracle', url: 'http://127.0.0.1:19119' }])
  }
})

test('token file and missing', async () => {
  const h = await startTwoGateways()
  try {
    const res = await request(h.port, '/gw/mac/api/profiles', { headers: ownerHeaders })
    assert.equal(res.status, 200)
    // E20: the token value is in no response body and no log line.
    assert.ok(!res.text.includes(MAC_TOKEN))
    assert.ok(!h.logs.join('\n').includes(MAC_TOKEN))
    const health = await request(h.port, '/bff/gateways', { headers: ownerHeaders })
    assert.ok(!health.text.includes(MAC_TOKEN))
    assert.ok(h.logs.some((l) => l.includes('gateway token loaded (mac)')))

    // Rotation: rewrite the file, signal a reload, the next call carries the new value.
    writeTokenFile(h.home, 'sk-test-mac-rotated')
    h.bff.reloadGatewayTokens()
    const before = h.mac.seen.length
    await request(h.port, '/gw/mac/api/profiles', { headers: ownerHeaders })
    assert.equal(h.mac.seen.length, before + 1)
    assert.equal(h.mac.seen.at(-1).headers['x-hermes-session-token'], 'sk-test-mac-rotated')
    assert.ok(!h.logs.join('\n').includes('sk-test-mac-rotated'))
  } finally {
    await h.close()
  }

  // E13: an unreadable token file means 503, never a forwarded empty token, and oracle is unaffected.
  const missing = await startTwoGateways({ tokenFile: false, bffOverrides: { gatewayToken: '' } })
  try {
    const res = await request(missing.port, '/gw/mac/api/profiles', { headers: ownerHeaders })
    assert.equal(res.status, 503)
    assert.deepEqual(JSON.parse(res.text), {
      ok: false,
      error: { code: 'gateway_token_missing', message: 'The server is not configured to reach the gateway.' },
    })
    assert.equal(missing.mac.seen.length, 0)
    assert.ok(missing.logs.some((l) => l.includes('no usable token for gateway mac')))
    const health = JSON.parse((await request(missing.port, '/bff/gateways', { headers: ownerHeaders })).text)
    assert.equal(health.gateways.find((g) => g.id === 'mac').mode, 'error')
  } finally {
    await missing.close()
  }
})

test('token file never falls back to the process token', async () => {
  const h = await startTwoGateways({ tokenFile: false })
  try {
    // oracle still has the process token; the mac token file is absent, so mac must NOT borrow it.
    const res = await request(h.port, '/gw/mac/api/profiles', { headers: ownerHeaders })
    assert.equal(res.status, 503)
    assert.equal(h.mac.seen.length, 0)
  } finally {
    await h.close()
  }
})

test('readme runbook', () => {
  const readme = fs.readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'README.md'), 'utf8')
  const anchors = [
    '--https=8443 http://127.0.0.1:9120',
    'tailscale serve status',
    'chmod 600',
    'BFF_GATEWAYS=',
    'SIGHUP',
    'tailscale down',
    'admin console',
    'as privileged as the Mac user',
    'never be logged or passed on a command line',
    'no `dashboard.public_url`',
    '/home/ubuntu/.hermes/runtime/bff/gateway-mac.token',
    'caffeinate -s',
    'pmset -c disablesleep 1',
  ]
  for (const anchor of anchors) assert.ok(readme.includes(anchor), `README is missing: ${anchor}`)
  // The runbook must never instruct setting it (a literal assignment would be the trap).
  assert.doesNotMatch(readme, /dashboard\.public_url\s*[:=]/)
})
