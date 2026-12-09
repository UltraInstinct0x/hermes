/**
 * S07 R11: the gateway-token startup error line and the fail-closed proxy.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { createServer, loadConfig } from '../server.mjs'
import { createFakeGateway, request, wsConnect } from './helpers.mjs'
import { envelope, ownerHeaders } from './s07-harness.mjs'

const PLACEHOLDER_LINE =
  '[bff] ERROR: gateway token looks like an unexpanded placeholder; set HERMES_GATEWAY_TOKEN to a real value.'
const NO_TOKEN_LINE = '[bff] ERROR: no usable gateway token; set HERMES_GATEWAY_TOKEN (or HERMES_DASHBOARD_SESSION_TOKEN).'

async function startFromEnv(env) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'bff-token-'))
  const logs = []
  const gateway = createFakeGateway()
  const gatewayPort = await gateway.listen()
  const config = loadConfig({
    HERMES_HOME: home,
    BFF_ALLOWED_LOGIN: 'owner@example.com',
    HERMES_GATEWAY_URL: `http://127.0.0.1:${gatewayPort}`,
    ...env,
  })
  const bff = createServer({ ...config, log: (line) => logs.push(String(line)) })
  const addr = await bff.listen(0)
  return {
    port: addr.port,
    logs,
    gateway,
    async close() {
      await bff.close()
      await gateway.close()
    },
  }
}

test('startup error names the env var', async () => {
  // E31: an unexpanded systemd placeholder and no fallback.
  const placeholder = await startFromEnv({ HERMES_GATEWAY_TOKEN: '${HERMES_DASHBOARD_SESSION_TOKEN}' })
  try {
    assert.deepEqual(
      placeholder.logs.filter((l) => l.includes('ERROR')),
      [PLACEHOLDER_LINE],
    )
    assert.equal(placeholder.logs.some((l) => l.includes('${HERMES_DASHBOARD_SESSION_TOKEN}')), false)

    const api = await request(placeholder.port, '/api/profiles', { headers: ownerHeaders })
    assert.equal(api.status, 503)
    assert.deepEqual(
      JSON.parse(api.text),
      envelope('gateway_token_missing', 'The server is not configured to reach the gateway.'),
    )
    assert.equal(placeholder.gateway.seen.length, 0) // an empty token is never forwarded

    const health = await request(placeholder.port, '/bff/health')
    assert.equal(health.status, 200)
    assert.equal(JSON.parse(health.text).gatewayToken, 'missing')

    await assert.rejects(wsConnect(placeholder.port, '/api/ws', ownerHeaders), /503/)
    assert.equal(placeholder.gateway.seen.length, 0)
  } finally {
    await placeholder.close()
  }

  // E32: no token env at all.
  const none = await startFromEnv({})
  try {
    assert.deepEqual(
      none.logs.filter((l) => l.includes('ERROR')),
      [NO_TOKEN_LINE],
    )
  } finally {
    await none.close()
  }

  // A real token: no error line, health says present, the value is never logged or served.
  const real = await startFromEnv({ HERMES_GATEWAY_TOKEN: 'sk-test-0000' })
  try {
    assert.equal(real.logs.some((l) => l.includes('ERROR')), false)
    assert.equal(real.logs.some((l) => l.includes('sk-test-0000')), false)
    const health = await request(real.port, '/bff/health')
    assert.equal(JSON.parse(health.text).gatewayToken, 'present')
    assert.equal(health.text.includes('sk-test-0000'), false)
    const api = await request(real.port, '/api/profiles', { headers: ownerHeaders })
    assert.equal(api.status, 200)
  } finally {
    await real.close()
  }
})
