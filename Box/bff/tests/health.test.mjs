/**
 * S08 R7, R8: GET /bff/gateways. Exact shape, exact reasons, and a sleeping gateway never blocks.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'

import { request } from './helpers.mjs'
import { ownerHeaders, startTwoGateways } from './s08-harness.mjs'

const THREE = [{ name: 'a' }, { name: 'b' }, { name: 'c' }]

test('gateway health modes', async () => {
  const h = await startTwoGateways({ oracle: { profiles: THREE }, mac: { profiles: [{ name: 'work' }] } })
  try {
    const res = await request(h.port, '/bff/gateways', { headers: ownerHeaders })
    assert.equal(res.status, 200)
    assert.deepEqual(JSON.parse(res.text), {
      ok: true,
      gateways: [
        { id: 'oracle', label: 'Oracle', mode: 'live', reason: 'Connected.', botCount: 3 },
        { id: 'mac', label: 'Mac', mode: 'live', reason: 'Connected.', botCount: 1 },
      ],
    })
    // the probe carries the mac loopback Host and its own token only
    assert.equal(h.mac.seen.at(-1).headers.host, '127.0.0.1:9120')
  } finally {
    await h.close()
  }

  // E12: a rotated token answers 401, which is `error` with its own reason; oracle stays live.
  const rotated = await startTwoGateways({ oracle: { profiles: THREE }, mac: { token: 'a-different-token' } })
  try {
    const body = JSON.parse((await request(rotated.port, '/bff/gateways', { headers: ownerHeaders })).text)
    assert.deepEqual(body.gateways, [
      { id: 'oracle', label: 'Oracle', mode: 'live', reason: 'Connected.', botCount: 3 },
      { id: 'mac', label: 'Mac', mode: 'error', reason: 'This gateway rejected the connection.', botCount: 0 },
    ])
  } finally {
    await rotated.close()
  }

  // A refused connection (the Mac node is off the tailnet) is offline, not error.
  const refused = await startTwoGateways({ oracle: { profiles: THREE } })
  try {
    await refused.mac.close()
    const body = JSON.parse((await request(refused.port, '/bff/gateways', { headers: ownerHeaders })).text)
    assert.equal(body.gateways[1].mode, 'offline')
    assert.equal(body.gateways[1].reason, 'This gateway is offline.')
    assert.equal(body.gateways[0].mode, 'live')
  } finally {
    await refused.close()
  }
})

test('gateway health needs the gate', async () => {
  const h = await startTwoGateways()
  try {
    assert.equal((await request(h.port, '/bff/gateways')).status, 403)
  } finally {
    await h.close()
  }
})

test('sleeping gateway does not block', async () => {
  const h = await startTwoGateways({ oracle: { profiles: THREE }, mac: { hang: true } })
  try {
    const started = Date.now()
    const res = await request(h.port, '/bff/gateways', { headers: ownerHeaders })
    const elapsed = Date.now() - started
    assert.equal(res.status, 200)
    assert.deepEqual(JSON.parse(res.text), {
      ok: true,
      gateways: [
        { id: 'oracle', label: 'Oracle', mode: 'live', reason: 'Connected.', botCount: 3 },
        { id: 'mac', label: 'Mac', mode: 'offline', reason: 'This gateway is offline.', botCount: 0 },
      ],
    })
    assert.ok(elapsed < 3500, `took ${elapsed} ms`)
    // Oracle is unblocked while the mac request is still hanging.
    const oracleStarted = Date.now()
    const oracle = await request(h.port, '/gw/oracle/api/profiles', { headers: ownerHeaders })
    assert.equal(oracle.status, 200)
    assert.ok(Date.now() - oracleStarted < 1000)
  } finally {
    await h.close()
  }
})
