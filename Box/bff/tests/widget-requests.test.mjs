// Widget questions in the request Live Activity (Box/bff/widget-requests.mjs).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { createWidgetRequests, waitingWidgetEvents, widgetOutcome, widgetStoreDir } from '../widget-requests.mjs'
import { normalizeEvent } from '../push-planner.mjs'

const NOW_S = 1_800_000_000

function choice(id, changes = {}, record = {}) {
  return {
    id,
    revisions: [{ id, rev: 1, type: 'choice', title: 'Flights to San Francisco', question: 'Which flight?',
      options: [{ id: 'a', label: 'UA 1187' }, { id: 'b', label: 'DL 1213' }], ...changes }],
    answered: {}, producer: { bot: 'ops', name: 'Ops' }, session_id: 'sess-1', created_at: NOW_S - 60,
    ...record,
  }
}

function store(...records) {
  return new Map(records.map((r) => [r.id, r]))
}

test('an open question becomes a request event that opens the app', () => {
  const events = waitingWidgetEvents(store(choice('w_flights01')), NOW_S)
  const event = events.get('widget-w_flights01-1')
  assert.equal(events.size, 1)
  assert.equal(event.kind, 'clarify')
  assert.equal(event.profile, 'ops')
  assert.equal(event.sessionId, 'sess-1')
  assert.equal(event.needsApp, true)
  assert.deepEqual(event.choices, [])
  assert.equal(event.prompt, 'Flights to San Francisco: Which flight?')
  const normalized = normalizeEvent(event)
  assert.equal(normalized.ok, true)
  assert.equal(normalized.event.needsApp, true)
  assert.deepEqual(normalized.event.choices, [])
})

test('a private question says only that it waits', () => {
  const event = waitingWidgetEvents(store(choice('w_private01', { sensitivity: 'private' })), NOW_S).get('widget-w_private01-1')
  assert.equal(event.prompt, 'Private request')
  assert.equal(normalizeEvent(event).event.detail, 'Private request')
})

test('answered, resolved, expired, replaced and non-asking widgets do not wait', () => {
  const later = new Date((NOW_S - 1) * 1000).toISOString()
  const events = waitingWidgetEvents(store(
    choice('w_answered1', {}, { answered: { 1: { at: 'x' } } }),
    choice('w_resolved1', { resolution: { state: 'done' } }),
    choice('w_expired01', { expires_at: later }),
    choice('w_metric001', { type: 'metric' }),
    choice('w_suggest01', { style: 'suggestions' }),
    choice('w_child0001', {}, { parent: 'w_stack0001' }),
    choice('w_oldone001'),
    choice('w_newone001', { supersedes: 'w_oldone001' }),
    choice('w_elsewhere', {}, { session_id: 'sess-2' }),
    choice('w_replaced2', { supersedes: 'w_elsewhere' }),
  ), NOW_S)
  // A replacement in another chat leaves the original waiting.
  assert.deepEqual([...events.keys()].sort(), ['widget-w_elsewhere-1', 'widget-w_newone001-1', 'widget-w_replaced2-1'])
})

test('the poller announces new questions once and resolves the ones that stop waiting', async () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'bff-widgets-'))
  const dir = path.join(home, 'widgets')
  fs.mkdirSync(dir)
  const write = (record) => fs.writeFileSync(path.join(dir, `${record.id}.json`), JSON.stringify(record))
  write(choice('w_flights01'))
  fs.writeFileSync(path.join(dir, 'not-a-widget.json'), '{}')
  const sent = []
  const poller = createWidgetRequests({ hermesHome: home, intake: async (e) => { sent.push(e); return { ok: true } }, now: () => NOW_S * 1000 })
  await poller.poll()
  await poller.poll()
  assert.deepEqual(sent.map((e) => [e.type, e.requestId]), [['request.opened', 'widget-w_flights01-1']])
  write(choice('w_flights01', {}, { answered: { 1: { at: 'x' } } }))
  await poller.poll()
  assert.deepEqual(sent.at(-1), { type: 'request.resolved', requestId: 'widget-w_flights01-1', outcome: 'answeredElsewhere' })
  fs.rmSync(home, { recursive: true, force: true })
})

test('the store is read from the Hermes root, also when the BFF runs as a profile', () => {
  assert.equal(widgetStoreDir('/home/u/.hermes'), path.join('/home/u/.hermes', 'widgets'))
  assert.equal(widgetStoreDir('/home/u/.hermes/profiles/ops'), path.join('/home/u/.hermes', 'widgets'))
})

test('every outcome a question stops with is one the planner keeps', () => {
  const records = new Map([
    ['w_answered01', { ...choice('w_answered01'), answered: { 1: { at: NOW_S } } }],
    ['w_expired001', choice('w_expired001', { expires_at: new Date((NOW_S - 1) * 1000).toISOString() })],
  ])
  const outcomes = [
    widgetOutcome(records, 'widget-w_answered01-1', NOW_S),
    widgetOutcome(records, 'widget-w_expired001-1', NOW_S),
    widgetOutcome(records, 'widget-w_missing001-1', NOW_S),
  ]
  assert.deepEqual(outcomes, ['answeredElsewhere', 'expired', 'noLongerWaiting'])
  for (const [index, outcome] of outcomes.entries()) {
    const result = normalizeEvent({ type: 'request.resolved', requestId: `widget-w_x${index}abcdefg-1`, outcome })
    assert.equal(result.ok, true)
    assert.equal(result.event.outcome, outcome)
  }
})
