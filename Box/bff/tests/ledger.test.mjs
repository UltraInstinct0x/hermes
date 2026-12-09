import assert from 'node:assert/strict'
import { test } from 'node:test'

import { request } from './helpers.mjs'
import { MAC_HOST_HEADER, MAC_TOKEN, ORACLE_TOKEN, ownerHeaders, startTwoGateways } from './s08-harness.mjs'

const row = (source, profile, id, at) => ({
  ledger_id: `opaque-${source}-${profile}-${id}`,
  request_id: id, profile, state: 'answered', created_at: at,
})

function fakeSources({ offline = false, seen = [], renamed = false } = {}) {
  const entries = {
    oracle: {
      bot: [row('oracle', 'bot', 'b', 10), row('oracle', 'bot', 'a', 10)],
      sibling: [row('oracle', 'sibling', 'a', 12)],
      private: 403,
    },
    mac: { bot: [row('mac', 'bot', 'b', 10)], old: 404 },
  }
  return Object.fromEntries(Object.entries(entries).map(([source, profiles]) => [source, {
    profiles: Object.keys(profiles).map((name) => ({ name })),
    onRequest: ({ url }) => seen.push([source, url]),
    hang: source === 'mac' && offline,
    onRpc({ method, params }, req) {
      const url = new URL(req.url, 'http://localhost')
      assert.equal(url.pathname, '/api/ws')
      assert.equal(url.searchParams.get('token'), source === 'mac' ? MAC_TOKEN : ORACLE_TOKEN)
      if (source === 'mac') assert.equal(req.headers.host, MAC_HOST_HEADER)
      const { profile, before = Infinity, before_id: beforeId, limit } = params
      const data = profiles[profile]
      if (data === 403) return { error: { code: 4001, data: { reason: 'profile_mismatch' } } }
      if (data === 404) return { error: { code: -32601 } }
      if (method === 'plugin.hermes-bot-ledger.list') return { result: {
        open: [data[0]],
        recent: renamed && source === 'oracle' && profile === 'bot' ? [row(source, 'old-bot', 'a', 9)] : [],
      } }
      assert.equal(method, 'plugin.hermes-bot-ledger.history')
      const remaining = data.filter((item) => item.created_at < before
          || (item.created_at === before && item.request_id < beforeId))
      return { result: {
        requests: remaining.slice(0, limit),
        next_before: remaining.length > limit ? remaining[limit - 1].created_at : null,
      } }
    },
  }]))
}

test('the federated ledger uses the owner gateway tokens and isolates denied and unsupported profiles', async (t) => {
  const seen = []
  const h = await startTwoGateways(fakeSources({ seen }))
  t.after(h.close)
  assert.notEqual((await request(h.port, '/bff/ledger')).status, 200)
  assert.equal(seen.length, 0)
  const res = await request(h.port, '/bff/ledger', { headers: ownerHeaders })
  assert.equal(res.status, 200)
  assert.equal(res.headers['cache-control'], 'no-store')
  const data = JSON.parse(res.text)
  assert.equal(data.open_count, 3)
  assert.deepEqual(data.open.map(({ bot_key, request_id, ledger_id }) => [bot_key, request_id, ledger_id]), [
    ['oracle::sibling', 'a', 'opaque-oracle-sibling-a'],
    ['mac::bot', 'b', 'opaque-mac-bot-b'],
    ['oracle::bot', 'b', 'opaque-oracle-bot-b'],
  ])
  assert.deepEqual(data.sources.map(({ gateway_id, profile_id, status }) => [gateway_id, profile_id, status]), [
    ['oracle', 'bot', 'live'], ['oracle', 'sibling', 'live'], ['oracle', 'private', 'not_authorized'],
    ['mac', 'bot', 'live'], ['mac', 'old', 'unsupported'],
  ])
})

test('a pre-rename settlement stays visible under the profile serving its ledger', async (t) => {
  const h = await startTwoGateways(fakeSources({ renamed: true }))
  t.after(h.close)
  const res = await request(h.port, '/bff/ledger', { headers: ownerHeaders })
  assert.equal(res.status, 200)
  const { open, recent, sources } = JSON.parse(res.text)
  assert.ok(open.some((r) => r.bot_key === 'oracle::bot'))
  assert.deepEqual(recent.map(({ profile, profile_id, bot_key, ledger_id }) => ({ profile, profile_id, bot_key, ledger_id })), [
    { profile: 'old-bot', profile_id: 'bot', bot_key: 'oracle::bot', ledger_id: 'opaque-oracle-old-bot-a' },
  ])
  assert.deepEqual(sources[0], { gateway_id: 'oracle', profile_id: 'bot', status: 'live' })
})

test('history cursors advance only the rows emitted, including ties across and within profiles', async (t) => {
  const h = await startTwoGateways(fakeSources())
  t.after(h.close)
  const read = async (before = '') => {
    const res = await request(h.port, `/bff/ledger/history?limit=2${before}`, { headers: ownerHeaders })
    assert.equal(res.status, 200)
    return JSON.parse(res.text)
  }
  const first = await read()
  const second = await read(`&before=${encodeURIComponent(first.next_before)}`)
  assert.deepEqual([...first.requests, ...second.requests].map((r) => r.ledger_id), [
    'opaque-oracle-sibling-a', 'opaque-mac-bot-b', 'opaque-oracle-bot-b', 'opaque-oracle-bot-a',
  ])
  assert.equal(second.next_before, null)
  assert.equal((await request(h.port, '/bff/ledger/history?before=bogus', { headers: ownerHeaders })).status, 400)
})

test('a history cursor round-trips after advancing one hundred profiles', async (t) => {
  const profiles = Array.from({ length: 101 }, (_, i) => `bot-${String(i).padStart(3, '0')}-${'x'.repeat(56)}`)
  const h = await startTwoGateways({
    oracle: {
      profiles: profiles.map((name) => ({ name })),
      onRpc({ params: { profile, before = Infinity, before_id: beforeId } }) {
        const item = row('oracle', profile, 'srq-123456789abc', 10)
        const include = item.created_at < before || (item.created_at === before && item.request_id < beforeId)
        return { result: { requests: include ? [item] : [], next_before: null } }
      },
    },
    mac: { profiles: [] },
  })
  t.after(h.close)
  const path = '/bff/ledger/history?limit=100'
  const first = await request(h.port, path, { headers: ownerHeaders })
  assert.equal(first.status, 200)
  const { requests, next_before } = JSON.parse(first.text)
  assert.equal(requests.length, 100)
  assert.ok(next_before && next_before.length < 512)
  const next = await request(h.port, `${path}&before=${next_before}`, { headers: ownerHeaders })
  assert.equal(next.status, 200)
  const last = JSON.parse(next.text)
  assert.deepEqual([...requests, ...last.requests].map((r) => r.profile_id), profiles)
  assert.equal(last.next_before, null)
})

test('an offline gateway does not erase the other profiles or look unauthorized', async (t) => {
  const h = await startTwoGateways(fakeSources({ offline: true }))
  t.after(h.close)
  const res = await request(h.port, '/bff/ledger', { headers: ownerHeaders })
  assert.equal(res.status, 200)
  const { open, sources } = JSON.parse(res.text)
  assert.equal(open.length, 2)
  assert.deepEqual(sources.at(-1), { gateway_id: 'mac', profile_id: null, status: 'offline' })
})
