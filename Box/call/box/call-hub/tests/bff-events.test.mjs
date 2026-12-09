// S22: the optional call events to the BFF. A fake fetch and a temp secret file: no network.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'

import { createBffEventPoster, resolveBffEvents } from '../bff-events.mjs'
import { buildHub, fakeConn, startFreeCall, tmpDir, settle } from './helpers.mjs'

const SECRET = 'a'.repeat(64)

function poster({ secret = SECRET, fetchImpl } = {}) {
  const dir = tmpDir()
  const secretFile = path.join(dir, 'secret')
  if (secret) fs.writeFileSync(secretFile, `${secret}\n`)
  const calls = []
  const logs = []
  const impl = fetchImpl ?? (async (url, init) => (calls.push({ url, init }), { ok: true, status: 200 }))
  return { calls, logs, p: createBffEventPoster({ url: 'http://127.0.0.1:8790/bff/internal/push-event', secretFile, fetchImpl: impl, log: (l) => logs.push(l) }) }
}

const summary = (over = {}) => ({ call_id: 'c1', bot_key: 'oracle::hermesbot', state: 'active', owner_client_id: 'devA00001', started_at: 1_700_000_000_000, ...over })

test('resolveBffEvents: unset is off; only an http loopback URL is accepted', () => {
  assert.equal(resolveBffEvents({}), null)
  assert.equal(resolveBffEvents({ BFF_EVENT_URL: 'https://example.com/x' }), null)
  assert.equal(resolveBffEvents({ BFF_EVENT_URL: 'http://10.0.0.5/x' }), null)
  const ok = resolveBffEvents({ BFF_EVENT_URL: 'http://127.0.0.1:8790/bff/internal/push-event', HERMES_HOME: '/h' })
  assert.equal(ok.secretFile, '/h/runtime/bff/push-intake-secret')
})

test('the poster sends the shared secret header and only the call summary fields', async () => {
  const { calls, p } = poster()
  assert.equal(await p.post(summary()), true)
  assert.equal(calls[0].init.headers['x-hermes-push-secret'], SECRET)
  assert.deepEqual(JSON.parse(calls[0].init.body), { type: 'call.state', callId: 'c1', botKey: 'oracle::hermesbot', state: 'active', ownerHandle: 'devA00001', startedAt: 1_700_000_000_000 })
})

test('a ring and its outcome ride along (origin, endedReason) and nothing else is added', async () => {
  const { calls, p } = poster()
  await p.post(summary({ state: 'ended', origin: 'ring', ended_reason: 'no_answer' }))
  assert.deepEqual(JSON.parse(calls[0].init.body), { type: 'call.state', callId: 'c1', botKey: 'oracle::hermesbot', state: 'ended', ownerHandle: 'devA00001', startedAt: 1_700_000_000_000, origin: 'ring', endedReason: 'no_answer' })
})

test('the poster posts on a change of state or owner only, and forgets a finished call', async () => {
  const { calls, p } = poster()
  await p.post(summary())
  await p.post(summary())
  await p.post(summary({ owner_client_id: 'devB00001' }))
  await p.post(summary({ state: 'ended' }))
  assert.equal(calls.length, 3)
})

test('fail quiet: a missing secret or a dead BFF only logs; the secret is never logged', async () => {
  const none = poster({ secret: '' })
  assert.equal(await none.p.post(summary()), false)
  assert.ok(none.logs.length === 1)
  const dead = poster({ fetchImpl: async () => { throw Object.assign(new Error('connect ECONNREFUSED'), { name: 'TypeError' }) } })
  assert.equal(await dead.p.post(summary()), false)
  assert.ok(!dead.logs.join('\n').includes(SECRET))
})

test('the hub reports every call state change through onCallState, and an observer that throws never breaks the call', async () => {
  const seen = []
  const h = buildHub({ hubOptions: { onCallState: (s) => (seen.push(s.state), (() => { throw new Error('boom') })()) } })
  const a = fakeConn('devA00001')
  await startFreeCall(h, a)
  await settle()
  assert.ok(seen.includes('starting') && seen.includes('active'))
  assert.equal(a.last('call.started').call.state, 'active')
})
