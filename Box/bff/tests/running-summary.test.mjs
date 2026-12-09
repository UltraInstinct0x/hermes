/**
 * S25: the running-session summary words, table-tested against the SAME table the iPhone's `RunningSummary` uses,
 * and the planner with the new `running.state` event on a fake clock (throttle, coalescing, hand-over, expiry, size).
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { createApnsRegistry } from '../apns-registry.mjs'
import {
  BASE_MIN_GAP_MS,
  FOREGROUND_TTL_MS,
  RUNNING_SOURCE_TTL_MS,
  baseContentState,
  createPushPlanner,
  normalizeEvent,
} from '../push-planner.mjs'
import { coalesceRunning, summarizeRunning, runningLine, taskTopic, tasksLabel } from '../running-summary.mjs'
import { createFakeClient, createFakeClock, hexToken } from './apns-harness.mjs'

const here = path.dirname(fileURLToPath(import.meta.url))
const CASES = JSON.parse(
  fs.readFileSync(path.join(here, 'fixtures/running-summary-cases.json'), 'utf8'),
).cases

for (const c of CASES) {
  test(`summary table: ${c.name}`, () => {
    assert.deepEqual(summarizeRunning(c.rows), c.expect)
  })
}

test('summary words carry no em-dash and match the chat wording', () => {
  assert.equal(tasksLabel({ done: 3 }), 'Opened 3 chats')
  assert.equal(tasksLabel({ working: 1 }), 'Opened 1 chat')
  assert.equal(taskTopic(''), '')
  assert.equal(runningLine({ kind: 'tasks', working: 1 }), 'Working in a chat')
  for (const c of CASES) for (const r of summarizeRunning(c.rows).running) assert.ok(!r.line.includes('—') && !r.line.includes('–'))
})

// ------------------------------------------------------------------ the planner

const HANDLE = 'devHandle01'

function setup() {
  const logs = []
  const clock = createFakeClock()
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'apns-run-'))
  const registry = createApnsRegistry({ stateDir: dir, defaultEnvironment: 'sandbox', now: clock.now })
  const client = createFakeClient()
  const tokens = { device: hexToken(), base: hexToken() }
  registry.register(HANDLE, { deviceToken: tokens.device, prefs: { alwaysOn: true, approvals: true, call: true, notifications: true } })
  registry.register(HANDLE, { activity: { id: 'b1', kind: 'base', token: tokens.base, startedAt: Math.floor(clock.now() / 1000) } })
  const planner = createPushPlanner({ client, registry, now: clock.now, setTimer: clock.setTimer, clearTimer: clock.clearTimer, log: (l) => logs.push(String(l)) })
  return { clock, registry, client, planner, logs }
}

const nowS = (s) => Math.floor(s.clock.now() / 1000)
const runningEvent = (over = {}) =>
  normalizeEvent({ type: 'running.state', source: 'hermesbot:4242', profile: 'hermesbot', rows: [], ...over })
const states = (s) => s.client.sent.filter((c) => c.payload.aps.event === 'update').map((c) => c.payload.aps['content-state'])

async function settled(s) {
  await s.planner.onRegistered(HANDLE, { activityKind: 'base' })
  await s.clock.advance(BASE_MIN_GAP_MS)
  s.client.sent.length = 0
}

test('intake: running.state is validated and bounded; junk rows and a bad source are refused', () => {
  assert.equal(runningEvent({ source: 'bad source!' }).ok, false)
  assert.equal(runningEvent({ profile: '' }).ok, false)
  const ok = runningEvent({
    rows: [
      { kind: 'turn', startedAt: 10.7, tool: 'terminal' },
      { kind: 'turn', startedAt: 11, tool: 'rm -rf /; echo' },
      { kind: 'tasks', startedAt: 12, working: 2, done: 1, goal: 'secret plan' },
      { kind: 'tasks', startedAt: 13, working: 1, goal: 'one goal' },
      { kind: 'weird', startedAt: 1 },
      { kind: 'turn' },
    ],
  })
  assert.equal(ok.ok, true)
  assert.equal(ok.event.botKey, 'oracle::hermesbot')
  assert.deepEqual(ok.event.rows, [
    { kind: 'turn', startedAt: 10, tool: 'terminal', phase: 'thinking', since: 10 },
    { kind: 'turn', startedAt: 11, tool: null, phase: 'thinking', since: 11 },
    { kind: 'tasks', startedAt: 12, working: 2, done: 1, failed: 0 },
    { kind: 'tasks', startedAt: 13, working: 1, done: 0, failed: 0, goal: 'one goal' },
  ])
})

test('base: a running turn reaches the bubble; tool changes inside 30 s coalesce to the latest line', async () => {
  const s = setup()
  await settled(s)
  const t0 = nowS(s)
  await s.planner.handle(runningEvent({ rows: [{ kind: 'turn', startedAt: t0, tool: 'terminal' }] }).event)
  await s.clock.advance(1)
  assert.equal(states(s).length, 1)
  assert.deepEqual(states(s)[0].running, [{ botKey: 'oracle::hermesbot', botName: 'Hermes Bot', kind: 'turn', startedAt: t0, line: 'Using terminal' }])
  assert.equal('runningMore' in states(s)[0], false)
  for (const tool of ['read_file', 'web_search', 'patch']) {
    await s.planner.handle(runningEvent({ rows: [{ kind: 'turn', startedAt: t0, tool }] }).event)
    await s.clock.advance(5_000)
  }
  assert.equal(states(s).length, 1, 'nothing more inside the 30 s window')
  await s.clock.advance(BASE_MIN_GAP_MS)
  assert.equal(states(s).length, 2, 'three tool changes became one update')
  assert.equal(states(s)[1].running[0].line, 'Using patch')
  assert.equal(states(s)[1].running[0].startedAt, t0, 'the timer start never moves: the phone counts it')
})

test('base: a heartbeat snapshot with the same rows sends nothing; an empty one clears the rows', async () => {
  const s = setup()
  await settled(s)
  const rows = [{ kind: 'turn', startedAt: nowS(s), tool: 'terminal' }]
  await s.planner.handle(runningEvent({ rows }).event)
  await s.clock.advance(BASE_MIN_GAP_MS)
  const before = s.client.sent.length
  await s.planner.handle(runningEvent({ rows }).event)
  await s.clock.advance(BASE_MIN_GAP_MS)
  assert.equal(s.client.sent.length, before)
  await s.planner.handle(runningEvent({ rows: [] }).event)
  await s.clock.advance(BASE_MIN_GAP_MS)
  const last = states(s).at(-1)
  assert.equal('running' in last, false, 'idle again: the S22 shape, no running key')
})

test('base: two processes merge; more than two rows show two and +N more', async () => {
  const s = setup()
  await settled(s)
  const t = nowS(s)
  await s.planner.handle(runningEvent({ rows: [{ kind: 'turn', startedAt: t - 600, tool: 'terminal' }, { kind: 'tasks', startedAt: t - 300, working: 3 }] }).event)
  await s.planner.handle(runningEvent({ source: 'alan:99', profile: 'alan', rows: [{ kind: 'turn', startedAt: t - 60 }] }).event)
  await s.clock.advance(1)
  const state = states(s).at(-1)
  assert.deepEqual(state.running.map((r) => r.line), ['Using terminal', 'Opened 3 chats'])
  assert.equal(state.runningMore, 1)
})

test('base: rows of a process that stopped reporting are dropped after the TTL', async () => {
  const s = setup()
  await settled(s)
  await s.planner.handle(runningEvent({ rows: [{ kind: 'turn', startedAt: nowS(s) }] }).event)
  await s.clock.advance(BASE_MIN_GAP_MS)
  await s.clock.advance(RUNNING_SOURCE_TTL_MS + 1)
  await s.planner.tick()
  await s.clock.advance(BASE_MIN_GAP_MS)
  assert.equal('running' in states(s).at(-1), false)
  assert.equal(s.planner.snapshot().runningSources, 0)
})

test('hand-over: an app in the foreground drives its bubble; when it leaves the box pushes its state at once', async () => {
  const s = setup()
  await settled(s)
  s.planner.setForeground(HANDLE, true)
  await s.planner.handle(runningEvent({ rows: [{ kind: 'turn', startedAt: nowS(s), tool: 'terminal' }] }).event)
  await s.clock.advance(BASE_MIN_GAP_MS * 2)
  assert.equal(states(s).length, 0, 'no push while the app is in front')
  s.planner.setForeground(HANDLE, false)
  await s.clock.advance(1)
  assert.equal(states(s).length, 1)
  assert.equal(states(s)[0].running[0].line, 'Using terminal')
})

test('hand-over: a routine update waiting out the 30 s gap is replaced by the 5 s hand-over', async () => {
  const s = setup()
  await s.planner.onRegistered(HANDLE, { activityKind: 'base' })
  s.client.sent.length = 0
  s.planner.setForeground(HANDLE, true)
  await s.planner.handle(runningEvent({ rows: [{ kind: 'turn', startedAt: nowS(s), tool: 'terminal' }] }).event)
  await s.clock.advance(1_000)
  s.planner.setForeground(HANDLE, false)
  await s.clock.advance(5_000)
  assert.equal(states(s).length, 1, 'out within 5 s of the last push, not 30')
  assert.equal(states(s)[0].running[0].line, 'Using terminal')
})

test('hand-over: a foreground mark without beats lapses and the box takes over on the next pass', async () => {
  const s = setup()
  await settled(s)
  s.planner.setForeground(HANDLE, true)
  await s.planner.handle(runningEvent({ rows: [{ kind: 'turn', startedAt: nowS(s) }] }).event)
  await s.clock.advance(FOREGROUND_TTL_MS + 1)
  await s.planner.tick()
  await s.clock.advance(1)
  assert.equal(states(s).at(-1).running[0].line, 'Working')
})

test('hand-over: the Test push still reaches a phone that is in front', async () => {
  const s = setup()
  s.planner.setForeground(HANDLE, true)
  const result = await s.planner.sendTest(HANDLE)
  assert.equal(result.activity.sent, true)
})

test('size: the largest base state with two running rows and a call stays well under the 4 KB APNs limit', () => {
  const long = (n) => 'x'.repeat(n)
  const { running, runningMore } = summarizeRunning(
    Array.from({ length: 6 }, (_, i) => ({ botKey: `g${i}::${long(110)}`, botName: long(200), kind: 'turn', startedAt: 1_791_000_000 + i, tool: long(60) })),
  )
  const state = baseContentState({
    mode: 'call', machinesOnline: 9, machinesTotal: 9, waiting: 99, lastEvent: { text: long(60), at: 1 }, nowS: 2,
    call: { botKey: long(120), botName: long(40), stateLine: 'Handing over', startedAt: 1, ownerHere: false, ownerName: long(40) },
    running, runningMore,
  })
  const payload = { aps: { timestamp: 1, event: 'update', 'content-state': state, 'stale-date': 3 } }
  const bytes = Buffer.byteLength(JSON.stringify(payload))
  assert.ok(bytes < 2048, `payload is ${bytes} bytes`)
})

test('22 Oct 19:02: a locked phone that never said away gets its idle bubble within one window plus one pass', async () => {
  assert.equal(FOREGROUND_TTL_MS, 45_000, '1.5 phone beats (30 s)')
  const s = setup()
  await settled(s)
  s.planner.setForeground(HANDLE, true) // the last beat before the lock, then silence (no active:false)
  await s.planner.handle(runningEvent({ rows: [{ kind: 'turn', startedAt: nowS(s) }] }).event)
  await s.clock.advance(5_000)
  await s.planner.handle(runningEvent({ rows: [] }).event) // the 5 s turn ends
  const before = states(s).length
  await s.clock.advance(FOREGROUND_TTL_MS)
  await s.planner.tick() // the 15 s pass
  await s.clock.advance(5_001)
  const after = states(s).slice(before)
  assert.ok(after.length >= 1, 'the box took the bubble back')
  assert.equal((after.at(-1).running ?? []).length, 0, 'and it says idle, not working')
  // "queued", not "deferred": the state is not dropped, handOver() forces it out when the app leaves.
  assert.ok(s.logs.some((l) => /base.update queued reason=app_in_foreground/.test(l)), 'the held-back change is in the log')
})

test('coalesce: the desktop and the gateway reporting the same turn fold into one bot row', () => {
  const folded = coalesceRunning([
    { botKey: 'oracle::hermesbot', kind: 'turn', startedAt: 1_000, tool: 'terminal' },
    { botKey: 'oracle::hermesbot', kind: 'turn', startedAt: 1_000, tool: null },
    { botKey: 'oracle::hermesbot', kind: 'tasks', working: 1, done: 0 },
    { botKey: 'oracle::hermesbot', kind: 'tasks', working: 3, done: 1 },
    { botKey: 'oracle::scout', kind: 'turn', startedAt: 2_000 },
  ])
  assert.equal(folded.length, 3, 'one turn and one task row per bot, plus the other bot')
  const bot = folded.filter((r) => r.botKey === 'oracle::hermesbot')
  assert.equal(bot.find((r) => r.kind === 'turn').startedAt, 1_000, 'the turn began once: the earliest wins')
  assert.equal(bot.find((r) => r.kind === 'tasks').working, 3, 'the fuller task row wins')
})

test("base: two processes of one bot draw ONE running line, and the second source's snapshot sends nothing", async () => {
  const s = setup()
  await settled(s)
  const row = [{ kind: 'turn', startedAt: nowS(s), tool: 'terminal' }]
  await s.planner.handle(runningEvent({ source: 'serve:3249393', rows: row }).event)
  await s.clock.advance(1)
  assert.equal(states(s).length, 1)
  await s.planner.handle(runningEvent({ source: 'gateway:3249580', rows: row }).event)
  await s.clock.advance(BASE_MIN_GAP_MS)
  assert.equal(states(s).length, 1, 'the same turn from the other process is not a new state')
  assert.equal((states(s)[0].running ?? []).length, 1, 'one bot, one line')
  assert.deepEqual(s.planner.runningBots(), ['oracle::hermesbot'])
})

// The one state model, as the BFF serves it: every client draws THIS, never its own guess.
const turnRows = (phase, since) => [{ kind: 'turn', startedAt: 1000, phase, since }]
test('states: turn -> thinking, text streams -> speaking, gap keeps it, end -> idle, request -> waiting', async () => {
  const s = setup()
  await settled(s)
  const post = (rows, over = {}) => s.planner.handle(runningEvent({ rows, ...over }).event)
  const stateOf = () => s.planner.botStates()['oracle::hermesbot']?.state ?? 'idle'
  assert.equal(stateOf(), 'idle', 'nothing running')
  await post(turnRows('thinking', 1000)); assert.equal(stateOf(), 'thinking', 'turn started, no text')
  await post(turnRows('speaking', 1002)); assert.equal(stateOf(), 'speaking', 'first text delta')
  assert.equal(s.planner.botStates()['oracle::hermesbot'].since, 1002, 'since = the edge the plugin saw')
  await post(turnRows('speaking', 1002)); assert.equal(stateOf(), 'speaking', 'a heartbeat mid-stream keeps it')
  await post([]); assert.equal(stateOf(), 'idle', 'turn ended')
  await post(turnRows('thinking', 1000))
  await s.planner.handle(normalizeEvent({ type: 'request.opened', requestId: 'r9', kind: 'approval', profile: 'hermesbot', prompt: 'ls' }).event)
  assert.equal(stateOf(), 'waiting', 'an approval beats the running phase')
  await s.planner.handle(normalizeEvent({ type: 'request.opened', requestId: 'r10', kind: 'clarify', profile: 'hermesbot', prompt: 'which?' }).event)
  assert.equal(stateOf(), 'waiting')
  assert.deepEqual(s.planner.speakingBots(), [])
})

test('states: an older plugin with no phase reads thinking, never a guessed speaking', async () => {
  const s = setup()
  await settled(s)
  await s.planner.handle(runningEvent({ rows: [{ kind: 'turn', startedAt: 1000 }] }).event)
  assert.equal(s.planner.botStates()['oracle::hermesbot'].state, 'thinking')
  assert.deepEqual(s.planner.speakingBots(), [])
})

test('states: two processes for one bot fold, and either one streaming text makes it speak', async () => {
  const s = setup()
  await settled(s)
  await s.planner.handle(runningEvent({ source: 'serve:1', rows: [{ kind: 'turn', startedAt: 990, phase: 'thinking', since: 990 }] }).event)
  await s.planner.handle(runningEvent({ source: 'gw:2', rows: [{ kind: 'turn', startedAt: 1000, phase: 'speaking', since: 1005 }] }).event)
  assert.deepEqual(s.planner.botStates()['oracle::hermesbot'], { state: 'speaking', since: 1005 })
  assert.deepEqual(s.planner.speakingBots(), ['oracle::hermesbot'])
})
