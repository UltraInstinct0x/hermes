/**
 * tests/auth.test.mjs — the tailnet-identity allow/deny table.
 *
 * Pure decision + the live HTTP path (loopback + real header accepted; missing
 * header rejected 403). Non-loopback forging is proven at the pure-function
 * level because an in-process test client always connects from 127.0.0.1.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'

import { authorize, isLoopback } from '../auth.mjs'
import { createServer } from '../server.mjs'
import { request } from './helpers.mjs'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const ALLOWED = 'owner@example.com'

test('authorize: loopback + allowed login -> ok', () => {
  const r = authorize({ remoteAddress: '127.0.0.1', login: ALLOWED, allowedLogin: ALLOWED })
  assert.equal(r.ok, true)
})

test('authorize: IPv6 loopback + allowed login -> ok', () => {
  assert.equal(authorize({ remoteAddress: '::1', login: ALLOWED, allowedLogin: ALLOWED }).ok, true)
})

test('authorize: FORGED header from a non-loopback peer -> 403', () => {
  const r = authorize({ remoteAddress: '10.0.0.5', login: ALLOWED, allowedLogin: ALLOWED })
  assert.equal(r.ok, false)
  assert.equal(r.status, 403)
  assert.match(r.reason, /loopback/)
})

test('authorize: loopback but wrong login -> 403', () => {
  const r = authorize({ remoteAddress: '127.0.0.1', login: 'intruder@x', allowedLogin: ALLOWED })
  assert.equal(r.ok, false)
  assert.equal(r.status, 403)
})

test('authorize: loopback but missing header -> 403', () => {
  const r = authorize({ remoteAddress: '127.0.0.1', login: undefined, allowedLogin: ALLOWED })
  assert.equal(r.status, 403)
})

test('authorize: no allowlist configured fails closed', () => {
  const r = authorize({ remoteAddress: '127.0.0.1', login: ALLOWED, allowedLogin: '' })
  assert.equal(r.status, 403)
})

test('isLoopback recognises v4-mapped and 127/8', () => {
  assert.equal(isLoopback('::ffff:127.0.0.1'), true)
  assert.equal(isLoopback('127.0.0.2'), true)
  assert.equal(isLoopback('192.168.1.1'), false)
  assert.equal(isLoopback(undefined), false)
})

test('HTTP: loopback + allowed identity header -> 200; without header -> 403', async () => {
  const hermesHome = mkdtempSync(join(tmpdir(), 'bff-auth-'))
  const bff = createServer({
    ...createServerConfig(hermesHome),
    allowedLogin: ALLOWED,
  })
  const addr = await bff.listen(0)
  try {
    const ok = await request(addr.port, '/bff/health', { headers: { 'tailscale-user-login': ALLOWED } })
    // health is loopback-exempt, but a real route should require identity:
    const denied = await request(addr.port, '/bff/presence', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ surface: 'phone', active: true }),
    })
    const forged = await request(addr.port, '/bff/presence', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'tailscale-user-login': 'other@x' },
      body: JSON.stringify({ surface: 'phone', active: true }),
    })
    const good = await request(addr.port, '/bff/presence', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'tailscale-user-login': ALLOWED },
      body: JSON.stringify({ surface: 'phone', active: true }),
    })
    assert.equal(ok.status, 200)
    assert.equal(denied.status, 403)
    assert.equal(forged.status, 403)
    assert.equal(good.status, 200)
  } finally {
    await bff.close()
  }
})

export function createServerConfig(hermesHome) {
  return {
    hermesHome,
    stateDir: join(hermesHome, 'runtime', 'bff'),
    gatewayUrl: 'http://127.0.0.1:9',
    gatewayToken: 'x',
    staticDir: '',
    maxBytes: 1024,
  }
}
