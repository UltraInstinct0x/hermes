/**
 * tests/snapshot.test.mjs — GET /bff/snapshot: the phone's bootstrap read.
 *
 * Regression under test: `/bff/snapshot` used to be an unknown path, so the SPA fallback answered
 * `index.html` (200 text/html). The phone then drew an EMPTY snapshot and never learned its Bot's
 * canonical chat, so the app painted the demo fixture instead of the real `Bot Chat` thread. These
 * tests pin the route (JSON, keyed to the gateway's own rows) and the session-ref derivation.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { createServer } from '../server.mjs'
import { buildSnapshot, deriveSessionRefs, isBotProfile } from '../snapshot.mjs'
import { request } from './helpers.mjs'

const LOGIN = 'owner@example.com'
const auth = { 'tailscale-user-login': LOGIN }

function jsonOk(body) {
  return { ok: true, status: 200, json: async () => body }
}

/** A fake gateway answering only the two doors snapshot reads. */
function fakeGateway({ profiles, sessions }) {
  return async (url) => {
    const u = String(url)
    if (u.includes('/api/profiles')) return jsonOk({ profiles })
    const m = /\/api\/sessions\?profile=([^&]+)/.exec(u)
    if (m) return jsonOk({ sessions: sessions[m[1]] ?? [] })
    return { ok: false, status: 404, json: async () => ({}) }
  }
}

const HERMESBOT = { name: 'hermesbot', bot_title: 'Hermes Bot', ui_meta: { 'hermes-bots': { title: 'Hermes Bot' } } }

test('deriveSessionRefs: the canonical chat is the row titled "Bot Chat", cron runs are ignored', () => {
  const rows = [
    { id: 'cron_1', title: 'Good morning', last_activity_at: 999 },
    { id: '20261006_141128_d2c225', title: 'Bot Chat', message_count: 99, started_at: 1, last_activity_at: 500 },
    { id: 'other', title: 'Other chat', last_activity_at: 800 },
  ]
  const refs = deriveSessionRefs(rows)
  assert.equal(refs.canonicalSession.id, '20261006_141128_d2c225')
  assert.equal(refs.canonicalSession.title, 'Bot Chat')
  // The cron run is newer than every conversation, but it is NOT what the phone opens.
  assert.equal(refs.lastSession.id, 'other')
})

test('isBotProfile: only a published bot_title or hermes-bots ui_meta is a Bot', () => {
  assert.equal(isBotProfile(HERMESBOT), true)
  assert.equal(isBotProfile({ name: 'default', display_name: 'Hermes' }), false)
})

test('buildSnapshot: enriches the gateway rows with the canonical/last session refs', async () => {
  const snap = await buildSnapshot({
    gatewayUrl: 'http://gw',
    token: 'T',
    fetchImpl: fakeGateway({
      profiles: [HERMESBOT, { name: 'default' }],
      sessions: {
        hermesbot: [
          { id: 'cron_1', title: 'Good morning', last_activity_at: 999 },
          { id: '20261006_141128_d2c225', title: 'Bot Chat', message_count: 99, last_activity_at: 500 },
        ],
      },
    }),
  })
  assert.equal(snap.connection.mode, 'live')
  assert.equal(snap.profiles.length, 1) // the non-Bot profile is not a roster row
  assert.equal(snap.profiles[0].name, 'hermesbot')
  assert.equal(snap.profiles[0].canonical_session.title, 'Bot Chat')
  assert.equal(snap.profiles[0].canonical_session.id, '20261006_141128_d2c225')
  assert.equal(snap.profiles[0].last_session.id, '20261006_141128_d2c225')
})

test('buildSnapshot: a failing sessions door degrades to no stored thread, never a blank roster', async () => {
  const snap = await buildSnapshot({
    gatewayUrl: 'http://gw',
    token: 'T',
    fetchImpl: async (url) => {
      if (String(url).includes('/api/profiles')) return jsonOk({ profiles: [HERMESBOT] })
      return { ok: false, status: 500, json: async () => ({}) }
    },
  })
  assert.equal(snap.profiles.length, 1)
  assert.equal(snap.profiles[0].canonical_session, undefined)
})

test('GET /bff/snapshot answers JSON built from the gateway, not the SPA shell', async () => {
  const home = mkdtempSync(join(tmpdir(), 'bff-snap-'))
  const bff = createServer({
    hermesHome: home,
    stateDir: join(home, 'runtime', 'bff'),
    gatewayUrl: 'http://gw',
    gatewayToken: 'T',
    allowedLogin: LOGIN,
    staticDir: '',
    fetchImpl: fakeGateway({
      profiles: [HERMESBOT],
      sessions: { hermesbot: [{ id: '20261006_141128_d2c225', title: 'Bot Chat', message_count: 99 }] },
    }),
  })
  const addr = await bff.listen(0)
  try {
    const res = await request(addr.port, '/bff/snapshot', { headers: auth })
    assert.equal(res.status, 200)
    assert.match(res.headers['content-type'], /application\/json/)
    const body = JSON.parse(res.text)
    assert.equal(body.connection.mode, 'live')
    assert.equal(body.profiles[0].canonical_session.title, 'Bot Chat')
  } finally {
    await bff.close()
  }
})

test('GET /bff/snapshot is 502 (JSON, not HTML) when the gateway is unreachable', async () => {
  const home = mkdtempSync(join(tmpdir(), 'bff-snap-'))
  const bff = createServer({
    hermesHome: home,
    stateDir: join(home, 'runtime', 'bff'),
    gatewayUrl: 'http://gw',
    gatewayToken: 'T',
    allowedLogin: LOGIN,
    staticDir: '',
    fetchImpl: async () => {
      throw new Error('connect ECONNREFUSED')
    },
  })
  const addr = await bff.listen(0)
  try {
    const res = await request(addr.port, '/bff/snapshot', { headers: auth })
    assert.equal(res.status, 502)
    assert.match(res.headers['content-type'], /application\/json/)
    assert.equal(JSON.parse(res.text).ok, false)
  } finally {
    await bff.close()
  }
})
