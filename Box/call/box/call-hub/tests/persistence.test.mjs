// Persistence: calls, participants and events on disk; recovery after a restart; 90 day retention; privacy.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'

import { RETENTION_MS, createStore } from '../store.mjs'
import { buildHub, createClock, fakeConn, settle, startFreeCall, tmpDir } from './helpers.mjs'

const ID = '00000000-0000-4000-8000-000000000009'

test('a call is saved as a 0600 file inside a 0700 directory, atomically, with no temp leftovers', () => {
  const dir = tmpDir()
  const store = createStore({ dir })
  store.saveCall({ call_id: ID, state: 'active' })
  const file = path.join(dir, 'calls', `${ID}.json`)
  assert.equal(fs.statSync(file).mode & 0o777, 0o600)
  assert.equal(fs.statSync(path.join(dir, 'calls')).mode & 0o777, 0o700)
  assert.deepEqual(fs.readdirSync(path.join(dir, 'calls')), [`${ID}.json`])
  assert.deepEqual(store.loadCalls(), [{ call_id: ID, state: 'active' }])
})

test('events append one per line and read back after a given seq; a torn last line is skipped', () => {
  const dir = tmpDir()
  const store = createStore({ dir })
  for (let seq = 1; seq <= 5; seq += 1) store.appendEvent(ID, { seq, type: 'call.transcript', text: `t${seq}` })
  fs.appendFileSync(path.join(dir, 'events', `${ID}.jsonl`), '{"seq":6,"type":"cal')
  assert.deepEqual(store.readEvents(ID, { since: 3 }).map((e) => e.seq), [4, 5])
  assert.equal(fs.statSync(path.join(dir, 'events', `${ID}.jsonl`)).mode & 0o777, 0o600)
})

test('ids that are not UUID-shaped never reach the filesystem', () => {
  const store = createStore({ dir: tmpDir() })
  assert.throws(() => store.saveCall({ call_id: '../../etc/passwd' }), /invalid call id/)
  assert.throws(() => store.appendEvent('../x', {}), /invalid call id/)
})

test('retention: calls ended more than 90 days ago are removed with their events; live and recent ones stay', () => {
  const clock = createClock()
  const dir = tmpDir()
  const store = createStore({ dir, now: clock.now })
  const old = '00000000-0000-4000-8000-0000000000a1'
  const recent = '00000000-0000-4000-8000-0000000000a2'
  const live = '00000000-0000-4000-8000-0000000000a3'
  store.saveCall({ call_id: old, state: 'ended', ended_at: clock.now() - RETENTION_MS - 1000 })
  store.saveCall({ call_id: recent, state: 'ended', ended_at: clock.now() - RETENTION_MS + 60_000 })
  store.saveCall({ call_id: live, state: 'active', ended_at: null })
  for (const id of [old, recent, live]) store.appendEvent(id, { seq: 1 })
  assert.equal(store.prune(), 1)
  assert.deepEqual(store.loadCalls().map((c) => c.call_id).sort(), [recent, live])
  assert.equal(fs.existsSync(path.join(dir, 'events', `${old}.jsonl`)), false)
  assert.equal(RETENTION_MS, 90 * 24 * 3_600_000)
})

test('a running hub persists the call, its participants and its events', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  await h.hub.handleMessage(a, { type: 'call.say_text', call_id: callId, text: 'gizli olmayan söz' })
  await settle()
  const record = h.store.loadCalls().find((c) => c.call_id === callId)
  assert.equal(record.state, 'active')
  assert.equal(record.owner_client_id, 'devA00001')
  assert.equal(record.participants[0].label, 'devA00001 phone')
  const events = h.store.readEvents(callId)
  const types = events.map((e) => e.type)
  assert.ok(types.includes('call.started') && types.includes('call.state') && types.includes('call.transcript'))
  assert.deepEqual(events.map((e) => e.seq), [...events.map((e) => e.seq)].sort((x, y) => x - y), 'seq only goes up')
  // partials are never stored
  const partial = events.filter((e) => e.row_id === 'partial')
  assert.equal(partial.length, 0)
})

test('the audio itself is never written anywhere', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  await startFreeCall(h, a)
  const { pcmFrame } = await import('./helpers.mjs')
  for (let i = 0; i < 10; i += 1) h.hub.handleBinary(a, pcmFrame(1))
  await settle()
  const files = fs.readdirSync(h.dir, { recursive: true }).map(String)
  assert.ok(files.every((f) => /\.(json|jsonl)$|^calls$|^events$/.test(f)), files.join(','))
})

test('recover: a call that was live when the hub stopped is closed as hub_restart, never resumed', async () => {
  const dir = tmpDir()
  const first = buildHub({ dir })
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(first, a)
  // a fresh hub on the same directory = a restart
  const second = buildHub({ dir })
  assert.deepEqual(second.hub.recover(), { closed: 1, pruned: 0 })
  const record = second.store.loadCalls().find((c) => c.call_id === callId)
  assert.deepEqual([record.state, record.ended_reason], ['ended', 'hub_restart'])
  assert.equal(second.hub.stats().calls, 0)
  assert.equal(second.hub.recover().closed, 0, 'idempotent')
  const events = second.store.readEvents(callId)
  assert.equal(events.at(-1).reason, 'hub_restart')
})
