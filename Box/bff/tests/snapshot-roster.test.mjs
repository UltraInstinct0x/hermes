/**
 * S18 R9 (A9, first half): `/bff/snapshot` carries a roster from every gateway of the registry.
 * The default-gateway fields are unchanged (the frozen PWA reads them), the roster is additive, an
 * offline or erroring gateway is listed with its mode and never fails the snapshot. The phone's own
 * roster source (`/bff/gateways` + `/gw/<id>/api/profiles`) is checked against the same fakes.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'

import { request } from './helpers.mjs'
import { ownerHeaders, startTwoGateways } from './s08-harness.mjs'

const bot = (name, title = name) => ({ name, bot_title: title, ui_meta: { 'hermes-bots': { title } } })
const ORACLE_BOTS = [bot('hermesbot', 'Hermes Bot'), { name: 'default' }]
const MAC_BOTS = [bot('poke-mac', 'Poke'), bot('freeworker', 'Free Worker')]

async function snapshot(h) {
  const res = await request(h.port, '/bff/snapshot', { headers: ownerHeaders })
  return { res, body: res.status === 200 ? JSON.parse(res.text) : null }
}

test('snapshot lists bots from both gateways with their gatewayId; legacy fields are the default gateway only', async () => {
  const h = await startTwoGateways({ oracle: { profiles: ORACLE_BOTS }, mac: { profiles: MAC_BOTS } })
  try {
    const { res, body } = await snapshot(h)
    assert.equal(res.status, 200)

    // Additive roster: every bot of every live gateway, keyed by gatewayId + name.
    assert.deepEqual(
      body.roster.profiles.map((p) => `${p.gatewayId}::${p.name}`),
      ['oracle::hermesbot', 'mac::poke-mac', 'mac::freeworker'],
    )
    assert.deepEqual(body.roster.gateways, [
      { id: 'oracle', label: 'Oracle', mode: 'live', reason: 'Connected.', botCount: 1 },
      { id: 'mac', label: 'Mac', mode: 'live', reason: 'Connected.', botCount: 2 },
    ])

    // Unchanged legacy shape: default gateway rows without a gatewayId, same connection block.
    assert.deepEqual(body.profiles.map((p) => p.name), ['hermesbot'])
    assert.equal('gatewayId' in body.profiles[0], false)
    assert.equal(body.connection.mode, 'live')
    assert.equal(body.connection.gateway.id, 'oracle')
    assert.equal(body.connection.gateway.isDefault, true)
    assert.deepEqual(body.connection.gateways.map((g) => g.id), ['oracle'])
    assert.equal(body.selectedBotId, null)

    // The mac read used the mac's own token and loopback Host, never oracle's.
    const macRead = h.mac.seen.find((s) => s.url.startsWith('/api/profiles'))
    assert.equal(macRead.headers['x-hermes-session-token'], 'sk-test-mac-0000')
    assert.equal(macRead.headers.host, '127.0.0.1:9120')
  } finally {
    await h.close()
  }
})

test('an offline gateway is listed with its mode and does not fail the snapshot', async () => {
  const h = await startTwoGateways({ oracle: { profiles: ORACLE_BOTS }, mac: { profiles: MAC_BOTS } })
  try {
    await h.mac.close() // the Mac left the tailnet: connection refused
    const { res, body } = await snapshot(h)
    assert.equal(res.status, 200)
    assert.deepEqual(body.profiles.map((p) => p.name), ['hermesbot'])
    assert.deepEqual(body.roster.profiles.map((p) => `${p.gatewayId}::${p.name}`), ['oracle::hermesbot'])
    assert.deepEqual(body.roster.gateways[1], {
      id: 'mac',
      label: 'Mac',
      mode: 'offline',
      reason: 'This gateway is offline.',
      botCount: 0,
    })
  } finally {
    await h.close()
  }
})

test('a rejecting or tokenless gateway is listed as error; a sleeping one is offline within the budget', async () => {
  const rotated = await startTwoGateways({ oracle: { profiles: ORACLE_BOTS }, mac: { token: 'a-different-token', profiles: MAC_BOTS } })
  try {
    const { res, body } = await snapshot(rotated)
    assert.equal(res.status, 200)
    assert.equal(body.roster.gateways[1].mode, 'error')
    assert.equal(body.roster.gateways[1].reason, 'This gateway rejected the connection.')
  } finally {
    await rotated.close()
  }

  const tokenless = await startTwoGateways({ oracle: { profiles: ORACLE_BOTS }, tokenFile: false })
  try {
    const { body } = await snapshot(tokenless)
    assert.equal(body.roster.gateways[1].mode, 'error')
    assert.equal(tokenless.mac.seen.length, 0) // no token, no upstream contact
  } finally {
    await tokenless.close()
  }

  const sleeping = await startTwoGateways({ oracle: { profiles: ORACLE_BOTS }, mac: { hang: true } })
  try {
    const started = Date.now()
    const { res, body } = await snapshot(sleeping)
    assert.equal(res.status, 200)
    assert.equal(body.roster.gateways[1].mode, 'offline')
    assert.ok(Date.now() - started < 4000)
    assert.deepEqual(body.profiles.map((p) => p.name), ['hermesbot'])
  } finally {
    await sleeping.close()
  }
})

test('the phone roster sources agree with the snapshot: /bff/gateways and /gw/<id>/api/profiles', async () => {
  const h = await startTwoGateways({ oracle: { profiles: ORACLE_BOTS }, mac: { profiles: MAC_BOTS } })
  try {
    const gateways = JSON.parse((await request(h.port, '/bff/gateways', { headers: ownerHeaders })).text).gateways
    assert.deepEqual(gateways.map((g) => [g.id, g.mode]), [['oracle', 'live'], ['mac', 'live']])
    const fromRoutes = []
    for (const g of gateways) {
      const res = await request(h.port, `/gw/${g.id}/api/profiles`, { headers: ownerHeaders })
      assert.equal(res.status, 200)
      for (const p of JSON.parse(res.text).profiles) fromRoutes.push(`${g.id}::${p.name}`)
    }
    const { body } = await snapshot(h)
    const botKeys = body.roster.profiles.map((p) => `${p.gatewayId}::${p.name}`)
    // Every snapshot bot is among the route rows (the routes also carry non-bot profiles).
    for (const key of botKeys) assert.ok(fromRoutes.includes(key), key)
    assert.ok(fromRoutes.includes('oracle::default'))
    assert.equal(botKeys.includes('oracle::default'), false)

    // An unknown gateway id is 404 with no upstream contact.
    const seen = h.oracle.seen.length + h.mac.seen.length
    assert.equal((await request(h.port, '/gw/ghost/api/profiles', { headers: ownerHeaders })).status, 404)
    assert.equal(h.oracle.seen.length + h.mac.seen.length, seen)
  } finally {
    await h.close()
  }
})
