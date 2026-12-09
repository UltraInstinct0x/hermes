/**
 * S07 R8, R13, R14: one stable error envelope, generic messages, details only
 * in the log; the README carries the kill-switch runbook and threat table.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { ERROR_TABLE } from '../server.mjs'
import { request } from './helpers.mjs'
import { envelope, jsonHeaders, ownerHeaders, startBff } from './s07-harness.mjs'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const README = fs.readFileSync(path.join(HERE, '..', 'README.md'), 'utf8')

test('envelope and generic messages', async () => {
  // The closed table is exactly the spec's.
  const expected = {
    bad_request: [400, 'The request could not be understood.'],
    unauthorized: [403, 'You are not allowed to do that.'],
    invalid_pairing_token: [403, 'invalid or expired pairing token'],
    not_found: [404, 'That was not found.'],
    method_not_allowed: [405, 'That method is not allowed.'],
    too_large: [413, 'That is too large.'],
    rate_limited: [429, 'Too many attempts. Try again in a minute.'],
    internal: [500, 'Something went wrong on the server.'],
    gateway_unavailable: [502, 'The server could not reach the gateway.'],
    snapshot_unavailable: [502, 'The snapshot is not available right now.'],
    gateway_token_missing: [503, 'The server is not configured to reach the gateway.'],
  }
  for (const [code, pair] of Object.entries(expected)) assert.deepEqual(ERROR_TABLE[code], pair, code)

  const { bff, port, home, logs } = await startBff()
  try {
    // E18: too large.
    const big = await request(port, '/bff/presence', {
      method: 'POST',
      headers: { ...ownerHeaders, ...jsonHeaders },
      body: JSON.stringify({ surface: 'phone', active: true, pad: 'x'.repeat(70 * 1024) }),
    })
    assert.equal(big.status, 413)
    assert.deepEqual(JSON.parse(big.text), envelope('too_large', 'That is too large.'))
    assert.ok(logs.some((l) => l.startsWith('error too_large: ')))

    // E19: malformed JSON.
    const bad = await request(port, '/bff/presence', {
      method: 'POST',
      headers: { ...ownerHeaders, ...jsonHeaders },
      body: '{nope',
    })
    assert.equal(bad.status, 400)
    assert.deepEqual(JSON.parse(bad.text), envelope('bad_request', 'The request could not be understood.'))

    // E24: wrong identity, no cookie. The internal reason stays out of the body.
    const wrong = await request(port, '/bff/devices', { headers: { 'tailscale-user-login': 'intruder@example.com' } })
    assert.equal(wrong.status, 403)
    assert.deepEqual(JSON.parse(wrong.text), envelope('unauthorized', 'You are not allowed to do that.'))
    assert.equal(wrong.text.includes('allowlist'), false)
    assert.ok(logs.some((l) => l.includes('error unauthorized: ') && l.includes('login not in allowlist')))

    // Unknown route and wrong method.
    const missing = await request(port, '/bff/nope', { headers: ownerHeaders })
    assert.equal(missing.status, 404)
    const method = await request(port, '/bff/pair/create', { headers: ownerHeaders })
    assert.equal(method.status, 405)
    assert.deepEqual(JSON.parse(method.text), envelope('method_not_allowed', 'That method is not allowed.'))

    // E22: link-preview with no url.
    const noUrl = await request(port, '/bff/link-preview', { headers: ownerHeaders })
    assert.equal(noUrl.status, 400)
    assert.deepEqual(JSON.parse(noUrl.text), envelope('bad_request', 'The request could not be understood.'))

    // E20: a handler that throws with a path in its message. Point hermesHome at a regular file
    // so the presence write fails with an ENOTDIR/ENOENT that names a path.
    const fileAsHome = path.join(home, 'not-a-dir')
    fs.writeFileSync(fileAsHome, 'x')
    const broken = await startBff({ hermesHome: fileAsHome })
    try {
      const res = await request(broken.port, '/bff/presence', {
        method: 'POST',
        headers: { ...ownerHeaders, ...jsonHeaders },
        body: JSON.stringify({ surface: 'phone', active: true }),
      })
      assert.equal(res.status, 502)
      assert.deepEqual(JSON.parse(res.text), envelope('gateway_unavailable', 'The server could not reach the gateway.'))
      for (const leak of ['ENOENT', 'ENOTDIR', '/home/', 'not-a-dir', 'devices.json', os.tmpdir()]) {
        assert.equal(res.text.includes(leak), false, leak)
      }
      assert.ok(broken.logs.some((l) => l.startsWith('error gateway_unavailable: ') && l.includes('not-a-dir')))
    } finally {
      await broken.bff.close()
    }
  } finally {
    await bff.close()
  }
})

test('snapshot and body errors', async () => {
  const { bff, port, logs } = await startBff({
    fetchImpl: async () => {
      throw new Error('connect ECONNREFUSED 127.0.0.1:19119 /api/profiles')
    },
  })
  try {
    const res = await request(port, '/bff/snapshot', { headers: ownerHeaders })
    assert.equal(res.status, 502)
    assert.deepEqual(JSON.parse(res.text), envelope('snapshot_unavailable', 'The snapshot is not available right now.'))
    assert.equal(res.text.includes('ECONNREFUSED'), false)
    assert.ok(logs.some((l) => l.startsWith('error snapshot_unavailable: ') && l.includes('ECONNREFUSED')))

    const bad = await request(port, '/bff/pair/redeem', { method: 'POST', headers: jsonHeaders, body: '{' })
    assert.equal(bad.status, 400)
    assert.equal(JSON.parse(bad.text).error.code, 'bad_request')

    const large = await request(port, '/bff/pair/redeem', {
      method: 'POST',
      headers: jsonHeaders,
      body: JSON.stringify({ token: 'x'.repeat(70 * 1024) }),
    })
    assert.equal(large.status, 413)
    assert.equal(JSON.parse(large.text).error.code, 'too_large')
  } finally {
    await bff.close()
  }
})

test('readme runbook and threat table', () => {
  const runbook = [
    '## Kill switch',
    '# 1. Remove the tailnet front (the service becomes unreachable off-box)',
    'sudo tailscale serve --https=9443 off',
    'sudo tailscale serve status        # expect: no 9443 mapping',
    '# 2. Stop the service',
    'sudo systemctl disable --now hermes-bff',
    '# 3. Device-level kill switch (the whole tailnet off, for one device)',
    'sudo tailscale down',
    '# 4. Rotate the gateway token (invalidates the token the BFF holds)',
    '#    Edit HERMES_DASHBOARD_SESSION_TOKEN in the hermes-serve unit AND in /etc/hermes/bff.env, then:',
    'sudo systemctl restart hermes-serve',
    'sudo systemctl restart hermes-bff',
    '# 5. Wipe every paired device and push subscription',
    'sudo rm -f /home/hermes/.hermes/runtime/bff/devices.json',
    'sudo rm -f /home/hermes/.hermes/runtime/bff/subscriptions.json',
    'sudo tailscale serve --bg --https=9443 http://127.0.0.1:8790',
    'sudo systemctl enable --now hermes-bff',
  ]
  let cursor = 0
  for (const line of runbook) {
    const at = README.indexOf(line, cursor)
    assert.ok(at >= 0, `missing or out of order: ${line}`)
    cursor = at
  }
  assert.match(README, /removes access, not data/i)

  assert.match(README, /\| asset \| actor \| abuse \| current control \| gap \| requirement id \|/)
  for (const row of ['G016', 'G017', 'G019', 'G018', 'G021', 'R10', 'R12', 'R13', 'R14']) {
    assert.ok(README.includes(row), `threat table missing ${row}`)
  }
})
