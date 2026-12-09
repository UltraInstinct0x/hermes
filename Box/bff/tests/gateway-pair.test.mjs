/**
 * Hermes Neo pairs by its own gateway login (`POST /bff/pair/gateway`): the BFF forwards ONLY the session token
 * header and the dashboard session cookies to the default gateway, mints a native device when the gateway says
 * 200, refuses 401/403 and a missing credential (counted: five refusals in ten minutes close the route), and
 * answers 502 without counting when the gateway cannot be reached. The device token is returned once.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'

import { GATEWAY_PAIR_PATH, gatewayCredentialHeaders } from '../gateway-login.mjs'
import { request } from './helpers.mjs'
import { jsonHeaders, startBff } from './s07-harness.mjs'

const GOOD = 'session-token-good-0123456789'

/** A fake gateway check: records what reached it; 200 for the good token or a good session cookie. */
function fakeGateway({ down = false } = {}) {
  const seen = []
  const fetchImpl = async (url, init) => {
    seen.push({ url: String(url), headers: { ...init.headers } })
    if (down) throw new Error('connect ECONNREFUSED')
    const ok = init.headers['X-Hermes-Session-Token'] === GOOD || /hermes_session_at=good/.test(init.headers.Cookie ?? '')
    return { status: ok ? 200 : 401 }
  }
  return { seen, fetchImpl }
}

const pair = (port, headers, body = { deviceLabel: 'HermesNeo', client: 'ios' }) =>
  request(port, GATEWAY_PAIR_PATH, { method: 'POST', headers: { ...jsonHeaders, ...headers }, body: JSON.stringify(body) })

test('only the session token header and hermes_session_* cookies are forwarded, nothing else of the request', () => {
  assert.deepEqual(
    gatewayCredentialHeaders({ 'x-hermes-session-token': ` ${GOOD} `, cookie: 'other=1; hermes_session_at=a; bff_device=x; hermes_session_rt=r', authorization: 'Bearer y' }),
    { 'X-Hermes-Session-Token': GOOD, Cookie: 'hermes_session_at=a; hermes_session_rt=r' },
  )
  assert.deepEqual(gatewayCredentialHeaders({ cookie: 'bff_device=x' }), {})
  // REGRESSION (2026-11-26, HermesNeo got 403 no_credential): over gated https the cookies are `__Host-` prefixed
  assert.deepEqual(gatewayCredentialHeaders({ cookie: '__Host-hermes_session_at=a; __Host-hermes_session_rt=r; x__Host-hermes_session_at=z' }), {
    Cookie: '__Host-hermes_session_at=a; __Host-hermes_session_rt=r',
  })
  assert.deepEqual(gatewayCredentialHeaders({ cookie: '__Secure-hermes_session_at=a' }), { Cookie: '__Secure-hermes_session_at=a' })
})

test('a valid gateway login mints a native device: 200 with a device token, audited without it; the gateway saw only the credential', async () => {
  const gw = fakeGateway()
  const s = await startBff({ gatewayLoginFetch: gw.fetchImpl })
  try {
    const res = await pair(s.port, { 'x-hermes-session-token': GOOD, 'tailscale-user-login': 'someone@example.com' })
    assert.equal(res.status, 200, res.text)
    const body = JSON.parse(res.text)
    assert.equal(body.ok, true)
    assert.equal(body.device.label, 'HermesNeo')
    assert.match(body.deviceToken, /.{20,}/)
    assert.equal(gw.seen.length, 1)
    assert.match(gw.seen[0].url, /\/api\/sessions\?limit=1$/)
    assert.deepEqual(Object.keys(gw.seen[0].headers), ['X-Hermes-Session-Token'])

    const viaCookie = await pair(s.port, { cookie: 'hermes_session_at=good; theme=dark' })
    assert.equal(viaCookie.status, 200, viaCookie.text)
    assert.deepEqual(gw.seen[1].headers, { Cookie: 'hermes_session_at=good' })

    const devices = JSON.parse(fs.readFileSync(path.join(s.stateDir, 'devices.json'), 'utf8'))
    assert.equal(devices.length, 2)
    const audit = fs.readFileSync(path.join(s.stateDir, 'audit.log'), 'utf8')
    assert.match(audit, /pair\.gateway\.ok/)
    for (const secret of [GOOD, body.deviceToken]) assert.ok(![...s.logs, audit].join('\n').includes(secret), 'leaked into a log or the audit')
  } finally {
    await s.bff.close()
  }
})

test('a refused or missing credential is 403 and mints nothing; five refusals close the route (429) for good logins too', async () => {
  const gw = fakeGateway()
  const s = await startBff({ gatewayLoginFetch: gw.fetchImpl })
  try {
    assert.equal((await pair(s.port, { 'x-hermes-session-token': 'wrong' })).status, 403)
    assert.equal((await pair(s.port, {})).status, 403, 'no credential')
    for (let i = 0; i < 3; i += 1) await pair(s.port, { 'x-hermes-session-token': 'wrong' })
    assert.equal((await pair(s.port, { 'x-hermes-session-token': GOOD })).status, 429)
    assert.equal(fs.existsSync(path.join(s.stateDir, 'devices.json')) ? JSON.parse(fs.readFileSync(path.join(s.stateDir, 'devices.json'), 'utf8')).length : 0, 0)
  } finally {
    await s.bff.close()
  }
})

test('a gateway that cannot be reached is 502 and not counted as a refusal', async () => {
  const gw = fakeGateway({ down: true })
  const s = await startBff({ gatewayLoginFetch: gw.fetchImpl })
  try {
    for (let i = 0; i < 6; i += 1) assert.equal((await pair(s.port, { 'x-hermes-session-token': GOOD })).status, 502)
  } finally {
    await s.bff.close()
  }
})
