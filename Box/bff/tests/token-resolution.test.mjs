/**
 * tests/token-resolution.test.mjs — regression for the 2026 tunnel 401.
 *
 * systemd `Environment=HERMES_GATEWAY_TOKEN=${HERMES_DASHBOARD_SESSION_TOKEN}`
 * does NOT expand an `EnvironmentFile=` variable, so the process env held the
 * LITERAL placeholder `${HERMES_DASHBOARD_SESSION_TOKEN}`. The proxy attached
 * that string, the gateway answered 401, and it looked like a proxy bug.
 *
 * The fix: resolve the token, refuse an unexpanded placeholder, fall back to
 * `HERMES_DASHBOARD_SESSION_TOKEN`. These tests pin the header the gateway
 * actually receives.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { createServer, loadConfig, looksUnexpanded, resolveGatewayToken } from '../server.mjs'
import { createFakeGateway, request } from './helpers.mjs'

const REAL = 'REAL-DASHBOARD-TOKEN-not-a-secret'
const PLACEHOLDER = '${HERMES_DASHBOARD_SESSION_TOKEN}'
const LOGIN = 'owner@example.com'

test('looksUnexpanded flags a systemd placeholder, passes a real token', () => {
  assert.equal(looksUnexpanded(PLACEHOLDER), true)
  assert.equal(looksUnexpanded('$HERMES_FOO'), true)
  assert.equal(looksUnexpanded(REAL), false)
  assert.equal(looksUnexpanded(''), false)
  assert.equal(looksUnexpanded(undefined), false)
})

test('resolveGatewayToken falls back past an unexpanded placeholder', () => {
  assert.equal(resolveGatewayToken({ HERMES_GATEWAY_TOKEN: REAL }), REAL)
  // the exact broken unit wiring: placeholder direct + real dashboard var
  assert.equal(
    resolveGatewayToken({
      HERMES_GATEWAY_TOKEN: PLACEHOLDER,
      HERMES_DASHBOARD_SESSION_TOKEN: REAL,
    }),
    REAL,
  )
  // fail closed when nothing real is available (never emit the placeholder)
  assert.equal(resolveGatewayToken({ HERMES_GATEWAY_TOKEN: PLACEHOLDER }), '')
  assert.equal(resolveGatewayToken({}), '')
})

test('loadConfig wires the fallback through', () => {
  const cfg = loadConfig({
    HERMES_GATEWAY_TOKEN: PLACEHOLDER,
    HERMES_DASHBOARD_SESSION_TOKEN: REAL,
    HERMES_HOME: '/tmp/whatever',
  })
  assert.equal(cfg.gatewayToken, REAL)
})

test('proxy sends the real token (not the placeholder) to the gateway', async () => {
  const home = mkdtempSync(join(tmpdir(), 'bff-token-'))
  const gateway = createFakeGateway({ token: REAL })
  const gwPort = await gateway.listen()

  // Build the server EXACTLY the way main() does: from the process env, which
  // in the broken deployment held the unexpanded placeholder.
  const cfg = loadConfig({
    HERMES_HOME: home,
    BFF_STATE_DIR: join(home, 'runtime', 'bff'),
    HERMES_GATEWAY_URL: `http://127.0.0.1:${gwPort}`,
    HERMES_GATEWAY_TOKEN: PLACEHOLDER,
    HERMES_DASHBOARD_SESSION_TOKEN: REAL,
    BFF_ALLOWED_LOGIN: LOGIN,
    BFF_STATIC_DIR: '',
  })
  const bff = createServer({ ...cfg, fetchImpl: undefined })
  const { port } = await bff.listen(0)

  try {
    const res = await request(port, '/api/profiles', { headers: { 'tailscale-user-login': LOGIN } })
    assert.equal(res.status, 200)
    const seen = gateway.seen.at(-1)
    assert.equal(seen.headers['x-hermes-session-token'], REAL)
    assert.notEqual(seen.headers['x-hermes-session-token'], PLACEHOLDER)
    assert.equal(String(seen.headers['x-hermes-session-token']).includes('${'), false)
  } finally {
    await bff.close()
    await gateway.close()
  }
})
