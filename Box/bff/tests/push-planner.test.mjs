/**
 * S22: the registry and the push planner on a FAKE clock and a recording fake client. No network.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { createApnsRegistry } from '../apns-registry.mjs'
import { openForTests, publicKeyForTests } from '../phone-seal.mjs'
import {
  BASE_HEARTBEAT_MS,
  BASE_MIN_GAP_MS,
  BASE_RENEW_AFTER_MS,
  PHONE_CLEAR_ALERT,
  PHONE_TTL_S,
  REFERENCE_EPOCH_S,
  createPushPlanner,
  normalizeEvent,
  requestContentState,
} from '../push-planner.mjs'
import { createFakeClient, createFakeClock, hexToken } from './apns-harness.mjs'

const HANDLE = 'devHandle01'

function setup({ prefs = {}, respond, presence = false, device = {}, allowedTopics, log } = {}) {
  const clock = createFakeClock()
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'apns-reg-'))
  const registry = createApnsRegistry({ stateDir: dir, defaultEnvironment: 'sandbox', now: clock.now, allowedTopics })
  const client = createFakeClient(respond)
  const tokens = { device: hexToken(), start: hexToken(), base: hexToken(), requests: hexToken() }
  registry.register(HANDLE, { deviceToken: tokens.device, pushToStartToken: tokens.start, prefs: { alwaysOn: false, approvals: true, call: true, notifications: true, ...prefs }, ...device })
  const planner = createPushPlanner({ client, registry, presenceFresh: () => presence, now: clock.now, setTimer: clock.setTimer, clearTimer: clock.clearTimer, ...(log ? { log } : {}) })
  return { clock, dir, registry, client, tokens, planner }
}

const opened = (over = {}) => normalizeEvent({ type: 'request.opened', requestId: 'r1', kind: 'approval', profile: 'hermesbot', prompt: 'rm -rf build', ...over }).event
const resolved = (over = {}) => normalizeEvent({ type: 'request.resolved', requestId: 'r1', outcome: 'allowedOnce', ...over }).event
const activity = (s, kind, id = `${kind}-1`, startedAt) => s.registry.register(HANDLE, { activity: { id, kind, token: s.tokens[kind], startedAt } })

// ------------------------------------------------------------------ registry

test('registry: file is 0600, validates tokens, keeps one activity per kind, never stores a bad token', () => {
  const s = setup()
  const mode = fs.statSync(s.registry.path).mode & 0o777
  assert.equal(mode, 0o600)
  assert.equal(s.registry.register(HANDLE, { deviceToken: 'zz' }).reason, 'bad_deviceToken')
  assert.equal(s.registry.register(HANDLE, { environment: 'moon' }).reason, 'bad_environment')
  assert.equal(s.registry.register(HANDLE, { activity: { id: 'a', kind: 'weird', token: s.tokens.base } }).reason, 'bad_activity')
  activity(s, 'base', 'one')
  activity(s, 'base', 'two')
  assert.deepEqual(Object.keys(s.registry.get(HANDLE).activities), ['two'])
  assert.equal(s.registry.get(HANDLE).environment, 'sandbox')
})

test('registry: changing environment clears tokens of the other one; dropToken forgets a dead token everywhere', () => {
  const s = setup()
  activity(s, 'requests')
  s.registry.register(HANDLE, { environment: 'production' })
  assert.equal(s.registry.get(HANDLE).deviceToken, undefined)
  assert.deepEqual(s.registry.get(HANDLE).activities, {})
  s.registry.register(HANDLE, { deviceToken: s.tokens.device })
  assert.equal(s.registry.dropToken(HANDLE, s.tokens.device), true)
  assert.equal(s.registry.get(HANDLE).deviceToken, undefined)
})

test('registry: a push-to-start token belongs to one activity type; the single form sets both', async () => {
  const s = setup()
  const only = hexToken()
  s.registry.unregister(HANDLE, { pushToStart: true })
  assert.equal(s.registry.register(HANDLE, { pushToStartTokens: { base: only } }).ok, true)
  assert.deepEqual(s.registry.get(HANDLE).pushToStart, { base: only })
  await s.planner.handle(opened())
  assert.equal(s.client.sent.some((c) => c.payload.aps.event === 'start'), false, 'no requests token: no approvals start')
  assert.equal(s.registry.register(HANDLE, { pushToStartTokens: { requests: 'zz' } }).ok, false)
  s.registry.dropToken(HANDLE, only)
  assert.deepEqual(s.registry.get(HANDLE).pushToStart, {})
})

test('registry: a user dismissal is remembered, launch clears it, revoke removes the record', () => {
  const s = setup()
  activity(s, 'base', 'b1')
  s.registry.unregister(HANDLE, { activityId: 'b1', byUser: true })
  assert.equal(s.registry.get(HANDLE).baseDismissedByUser, true)
  s.registry.register(HANDLE, { launch: true })
  assert.equal(s.registry.get(HANDLE).baseDismissedByUser, false)
  assert.equal(s.registry.remove(HANDLE), true)
  assert.equal(s.registry.get(HANDLE), null)
})

// ------------------------------------------------------------------ intake validation

test('normalizeEvent: bounds text, hides prompts of sudo and secret, rejects junk', () => {
  assert.equal(normalizeEvent({ type: 'nope' }).ok, false)
  assert.equal(normalizeEvent({ type: 'request.opened', requestId: 'bad id!', kind: 'approval', profile: 'p' }).ok, false)
  const long = opened({ prompt: 'word '.repeat(100) })
  assert.ok(long.detail.length <= 123)
  const sudo = opened({ kind: 'sudo', prompt: 'echo hunter2 | sudo -S ls', choices: ['a'] })
  assert.equal(sudo.detail, '')
  assert.deepEqual(sudo.choices, [])
  const exact = opened({ kind: 'clarify', choices: ['US  East', 'EU'], questionId: 'q1' })
  assert.deepEqual(exact.choices, ['US  East', 'EU'])
  const longChoice = opened({ kind: 'clarify', choices: ['a'.repeat(41), 'short'], questionId: 'q1' })
  assert.deepEqual([longChoice.choices, longChoice.needsApp], [[], true])
  assert.equal(opened().botKey, 'oracle::hermesbot')
})

// ------------------------------------------------------------------ approvals bubble

test('request opened: push-to-start when no activity runs, carrying attributes, state and an alert', async () => {
  const s = setup()
  await s.planner.handle(opened({ expiresAt: Math.floor(s.clock.now() / 1000) + 90, createdAt: Math.floor(s.clock.now() / 1000) }))
  const sent = s.client.sent[0]
  assert.equal(sent.pushType, 'liveactivity')
  assert.equal(sent.token, s.tokens.start)
  assert.equal(sent.environment, 'sandbox')
  assert.equal(sent.priority, 10)
  const aps = sent.payload.aps
  assert.equal(aps.event, 'start')
  assert.equal(aps['attributes-type'], 'RequestActivityAttributes')
  assert.deepEqual(aps.attributes, { title: 'Waiting for you' })
  assert.equal(aps.alert.title, 'Hermes Bot needs your approval')
  const state = aps['content-state']
  assert.equal(state.style, 'approval')
  assert.equal(state.detail, 'rm -rf build')
  assert.equal(state.moreWaiting, 0)
  assert.equal(state.deadline, Math.floor(s.clock.now() / 1000) + 90 - REFERENCE_EPOCH_S, 'dates are seconds since 2001 (default Codable)')
  assert.ok(JSON.stringify(sent.payload).length < 4096)
})

test('request opened: a running activity is UPDATED, with the next request counted', async () => {
  const s = setup()
  activity(s, 'requests')
  await s.planner.handle(opened())
  await s.planner.handle(opened({ requestId: 'r2', kind: 'clarify', prompt: 'Which branch?', choices: ['main', 'dev'], questionId: 'q1' }))
  const [a, b] = s.client.sent
  assert.equal(a.token, s.tokens.requests)
  assert.equal(a.payload.aps.event, 'update')
  assert.equal(b.payload.aps['content-state'].moreWaiting, 1)
  assert.equal(b.payload.aps['content-state'].requestId, 'r1', 'the earlier request with an unknown deadline stays the head')
})

test('request opened: a start in flight is not repeated; the latest state follows once the activity reports its token', async () => {
  const s = setup()
  await s.planner.handle(opened())
  await s.planner.handle(opened({ requestId: 'r2' }))
  assert.equal(s.client.sent.length, 1, 'one start only')
  activity(s, 'requests')
  await s.planner.onRegistered(HANDLE, { activityKind: 'requests' })
  assert.equal(s.client.sent[1].payload.aps.event, 'update')
  assert.equal(s.client.sent[1].payload.aps['content-state'].moreWaiting, 1)
})

test('request opened: a registered activity that just ended does not suppress the next start', async () => {
  const s = setup({ prefs: { notifications: false } })
  await s.planner.handle(opened())
  activity(s, 'requests')
  await s.planner.onRegistered(HANDLE, { activityKind: 'requests' })
  await s.planner.handle(resolved())
  await s.clock.advance(1_000)
  await s.planner.handle(opened({ requestId: 'r2' }))
  assert.deepEqual(s.client.sent.map((sent) => sent.payload.aps.event), ['start', 'end', 'start'])
  assert.equal(s.client.sent[2].payload.aps['content-state'].requestId, 'r2')
})

test('request resolved after the token wait: the late activity still receives the final state', async () => {
  const s = setup()
  await s.planner.handle(opened())
  await s.clock.advance(61_000)
  await s.planner.handle(resolved())
  activity(s, 'requests')
  await s.planner.onRegistered(HANDLE, { activityKind: 'requests' })
  assert.deepEqual(s.client.sent.map((sent) => sent.payload.aps.event), ['start', 'end'])
  assert.equal(s.client.sent[1].token, s.tokens.requests)
  assert.equal(s.client.sent[1].payload.aps['content-state'].requestId, 'r1')
  assert.deepEqual(s.registry.get(HANDLE).activities, {})
})

test('request opened: a follow-up alerts once on token timeout, then updates the original activity', async () => {
  const topic = 'dev.supersaiyan.hermesneo'
  const s = setup({ prefs: { notifications: false }, device: { topic }, allowedTopics: [topic] })
  await s.planner.handle(opened())
  await s.planner.handle(opened({ requestId: 'r2' }))
  await s.clock.advance(59_000)
  await s.planner.tick()
  assert.equal(s.client.sent.length, 1, 'give the in-flight activity a chance to register')
  await s.clock.advance(1_000)
  await s.planner.tick()
  assert.deepEqual(s.client.sent.map((sent) => sent.pushType), ['liveactivity', 'alert'])
  assert.equal(s.client.sent[1].payload.requestId, 'r2', 'alert for the deferred request, not the original head')
  await s.planner.handle(resolved())
  await s.planner.tick()
  assert.equal(s.client.sent.length, 2, 'the next tick does not repeat the alert')
  activity(s, 'requests')
  await s.planner.onRegistered(HANDLE, { activityKind: 'requests' })
  assert.equal(s.client.sent[2].payload.aps.event, 'update')
  assert.equal(s.client.sent[2].payload.aps['content-state'].requestId, 'r2')
  assert.equal(s.client.sent[2].payload.aps.alert, undefined, 'the alert already went out')
  await s.planner.handle(resolved({ requestId: 'r2' }))
  assert.equal(s.client.sent[3].payload.aps.event, 'end')
  assert.equal(s.client.sent[3].token, s.tokens.requests)
})

test('request opened: an APNs rejection lets the next request start an activity', async () => {
  let attempts = 0
  const s = setup({ prefs: { notifications: false }, respond: () => ++attempts === 1 ? { ok: false, status: 503 } : {} })
  await s.planner.handle(opened())
  await s.planner.handle(resolved())
  await s.planner.handle(opened({ requestId: 'r2' }))
  assert.deepEqual(s.client.sent.map((sent) => sent.payload.aps.event), ['start', 'start'])
  assert.equal(s.client.sent[1].payload.aps['content-state'].requestId, 'r2')
})

const refusedStart = { ok: false, status: 400, reason: 'BadDeviceToken', drop: true }
for (const { name, response, hasAlertToken = true, presence = false, expectAlert = false } of [
  { name: 'refused', response: refusedStart, expectAlert: true },
  { name: 'accepted', response: {} },
  { name: 'refused without an alert token', response: refusedStart, hasAlertToken: false },
  { name: 'refused with fresh desktop presence', response: refusedStart, presence: true },
  { name: 'no response', response: { ok: false, status: 0 } },
]) {
  test(`Neo request opened: alert fallback after a push-to-start result (${name})`, async () => {
    const topic = 'dev.supersaiyan.hermesneo'
    const s = setup({
      respond: ({ pushType }) => pushType === 'liveactivity' ? response : {},
      prefs: { notifications: false },
      device: { topic },
      allowedTopics: [topic],
      presence,
    })
    if (!hasAlertToken) s.registry.unregister(HANDLE, { deviceToken: true })
    await s.planner.handle(opened())
    await s.planner.handle(opened())
    assert.deepEqual(s.client.sent.map((sent) => sent.pushType), expectAlert ? ['liveactivity', 'alert'] : ['liveactivity'])
    assert.equal(s.client.sent[0].token, s.tokens.start)
    if (expectAlert) {
      const alert = s.client.sent[1]
      assert.equal(alert.token, s.tokens.device)
      assert.equal(alert.topic, topic)
      assert.equal(alert.payload.requestId, 'r1')
      assert.equal(alert.collapseId, 'r1')
    }
  })
}

test('request opened: every still-open queued request gets its own fallback alert', async () => {
  const s = setup()
  await s.planner.handle(opened())
  for (const requestId of ['r2', 'r3', 'r4']) await s.planner.handle(opened({ requestId }))
  await s.planner.handle(resolved({ requestId: 'r3' }))
  await s.clock.advance(60_000)
  await s.planner.tick()
  await s.planner.tick()
  assert.deepEqual(s.client.sent.map((sent) => sent.pushType), ['liveactivity', 'alert', 'alert'])
  assert.deepEqual(s.client.sent.slice(1).map((sent) => sent.payload.requestId), ['r2', 'r4'])
})

test('request opened: a missing token cannot block starts past the activity lifetime', async () => {
  const s = setup({ prefs: { notifications: false } })
  await s.planner.handle(opened())
  await s.planner.handle(resolved())
  await s.clock.advance((8 * 60 * 60 + 600) * 1000 - 1)
  await s.planner.handle(opened({ requestId: 'r2' }))
  assert.equal(s.client.sent.length, 1, 'the previous activity may still be alive')
  await s.planner.handle(resolved({ requestId: 'r2' }))
  await s.clock.advance(1)
  await s.planner.handle(opened({ requestId: 'r3' }))
  assert.deepEqual(s.client.sent.map((sent) => sent.payload.aps.event), ['start', 'start'])
  assert.equal(s.client.sent[1].payload.aps['content-state'].requestId, 'r3')
})

test('request opened: a late token updates the follow-up instead of ending the activity', async () => {
  const s = setup({ prefs: { notifications: false } })
  await s.planner.handle(opened())
  await s.planner.handle(resolved())
  await s.planner.handle(opened({ requestId: 'r2' }))
  activity(s, 'requests')
  await s.planner.onRegistered(HANDLE, { activityKind: 'requests' })
  assert.deepEqual(s.client.sent.map((sent) => sent.payload.aps.event), ['start', 'update'])
  assert.equal(s.client.sent[1].payload.aps['content-state'].requestId, 'r2')
  assert.ok(s.client.sent[1].payload.aps.alert)
})

test('request opened without a push-to-start token: an alert with the category, only when nobody is present', async () => {
  const quiet = setup({ device: {} })
  quiet.registry.unregister(HANDLE, { pushToStart: true })
  await quiet.planner.handle(opened())
  const alert = quiet.client.sent[0]
  assert.equal(alert.pushType, 'alert')
  assert.equal(alert.token, quiet.tokens.device)
  assert.equal(alert.payload.aps.category, 'hermes.request.approval')
  assert.equal(alert.payload.requestId, 'r1')
  assert.equal(alert.payload.botKey, 'oracle::hermesbot')
  assert.equal(alert.collapseId, 'r1')

  const present = setup({ presence: true })
  present.registry.unregister(HANDLE, { pushToStart: true })
  await present.planner.handle(opened())
  assert.equal(present.client.sent.length, 0, 'a fresh presence heartbeat keeps alerts silent')
})

test('request resolved: updates to the next request, then ends with the final line and a short dismissal', async () => {
  const s = setup()
  activity(s, 'requests')
  await s.planner.handle(opened())
  await s.planner.handle(opened({ requestId: 'r2', prompt: 'ls' }))
  s.client.sent.length = 0
  await s.planner.handle(resolved())
  assert.equal(s.client.sent[0].payload.aps.event, 'update')
  assert.equal(s.client.sent[0].payload.aps['content-state'].requestId, 'r2')
  await s.planner.handle(resolved({ requestId: 'r2', outcome: 'denied' }))
  const end = s.client.sent.at(-1).payload.aps
  assert.equal(end.event, 'end')
  assert.equal(end['content-state'].outcome, 'denied')
  assert.equal(end['dismissal-date'], Math.floor(s.clock.now() / 1000) + 8)
  assert.equal(Object.keys(s.registry.get(HANDLE).activities).length, 0, 'ended activity token forgotten')
})

test('request resolved before the started activity reported a token: it is ended as soon as it does', async () => {
  const s = setup()
  await s.planner.handle(opened())
  await s.planner.handle(resolved({ outcome: 'expired' }))
  assert.equal(s.client.sent.length, 1)
  activity(s, 'requests')
  await s.planner.onRegistered(HANDLE, { activityKind: 'requests' })
  assert.equal(s.client.sent[1].payload.aps.event, 'end')
  assert.equal(s.client.sent[1].payload.aps['content-state'].outcome, 'expired')
})

test('a request nobody resolves expires after its deadline plus grace; sudo content never carries text', async () => {
  const s = setup()
  activity(s, 'requests')
  const nowS = Math.floor(s.clock.now() / 1000)
  await s.planner.handle(opened({ kind: 'sudo', prompt: 'secret thing', expiresAt: nowS + 90 }))
  assert.equal(JSON.stringify(s.client.sent[0].payload).includes('secret thing'), false)
  assert.equal(s.client.sent[0].payload.aps['content-state'].style, 'computerOnly')
  await s.clock.advance(300_000)
  await s.planner.tick()
  assert.equal(s.client.sent.at(-1).payload.aps.event, 'end')
  assert.equal(s.client.sent.at(-1).payload.aps['content-state'].outcome, 'expired')
})

test('a request is closed as expired just after its deadline plus the 10 s grace, not before', async () => {
  const s = setup()
  activity(s, 'requests')
  const nowS = Math.floor(s.clock.now() / 1000)
  await s.planner.handle(opened({ expiresAt: nowS + 90 }))
  s.client.sent.length = 0
  await s.clock.advance(95_000)
  await s.planner.tick()
  assert.equal(s.client.sent.length, 0, 'inside the grace')
  await s.clock.advance(10_000)
  await s.planner.tick()
  assert.equal(s.client.sent.at(-1).payload.aps.event, 'end')
  assert.equal(s.client.sent.at(-1).payload.aps['content-state'].outcome, 'expired')
})

test('a 410 from Apple drops the token and later events do not use it', async () => {
  const s = setup({ prefs: { notifications: false }, respond: (a) => (a.pushType === 'liveactivity' ? { ok: false, status: 410, reason: 'Unregistered', drop: true } : {}) })
  await s.planner.handle(opened())
  assert.equal(s.registry.get(HANDLE).pushToStart.requests, undefined)
  assert.equal(s.registry.get(HANDLE).lastPushStatus, 410)
})

test('requestContentState omits unset optionals and never invents text', () => {
  const state = requestContentState({ botKey: 'g::p', requestId: 'r', botName: 'p', style: 'question', detail: 'Which?', toolName: null, deadline: null, since: REFERENCE_EPOCH_S + 5, choices: [], needsApp: false, questionId: null }, 0)
  assert.deepEqual(Object.keys(state).sort(), ['botKey', 'botName', 'choices', 'detail', 'moreWaiting', 'needsApp', 'requestId', 'since', 'style'])
})

// ------------------------------------------------------------------ base bubble

test('base: changes are throttled to one update per 30 s per device and coalesced to the latest state', async () => {
  const s = setup({ prefs: { alwaysOn: true } })
  activity(s, 'base', 'base-1', Math.floor(s.clock.now() / 1000))
  s.client.sent.length = 0
  s.planner.setGateways({ online: 2, total: 2 })
  await s.clock.advance(1)
  assert.equal(s.client.sent.length, 1, 'the first change goes out at once')
  const first = s.client.sent[0].payload.aps['content-state']
  assert.deepEqual([first.mode, first.machinesOnline, first.machinesTotal, first.waiting], ['idle', 2, 2, 0])
  // three changes inside the window become ONE update carrying the latest values
  s.planner.setGateways({ online: 1, total: 2, changes: ['Mac went offline'] })
  await s.clock.advance(5_000)
  await s.planner.handle(opened({ kind: 'clarify', prompt: 'Which?' }))
  await s.clock.advance(5_000)
  s.planner.setGateways({ online: 2, total: 2, changes: ['Mac is back online'] })
  assert.equal(s.client.sent.filter((c) => c.payload.aps['content-state']?.mode).length, 1, 'nothing more inside the 30 s window')
  await s.clock.advance(BASE_MIN_GAP_MS)
  const updates = s.client.sent.filter((c) => c.payload.aps['content-state']?.mode)
  assert.equal(updates.length, 2, 'three changes became one update')
  const last = updates.at(-1)
  assert.equal(last.priority, 5)
  assert.equal(last.payload.aps['content-state'].waiting, 1)
  assert.equal(last.payload.aps['content-state'].lastEvent, 'Mac is back online')
  assert.ok(last.payload.aps['stale-date'] > Math.floor(s.clock.now() / 1000), 'stale date is set so the phone can say not updating')
})

test('base: an unchanged state sends nothing; the 3 minute heartbeat refreshes the stale date', async () => {
  const s = setup({ prefs: { alwaysOn: true } })
  activity(s, 'base', 'base-1', Math.floor(s.clock.now() / 1000))
  await s.planner.onRegistered(HANDLE, { activityKind: 'base' })
  const baseline = s.client.sent.length
  await s.clock.advance(BASE_HEARTBEAT_MS / 2)
  await s.planner.tick()
  assert.equal(s.client.sent.length, baseline)
  await s.clock.advance(BASE_HEARTBEAT_MS)
  await s.planner.tick()
  assert.equal(s.client.sent.length, baseline + 1)
})

test('base: renewed by push-to-start at 7.5 h, the old bubble ended after the new one was accepted', async () => {
  const s = setup({ prefs: { alwaysOn: true } })
  activity(s, 'base', 'old', Math.floor(s.clock.now() / 1000))
  await s.clock.advance(BASE_RENEW_AFTER_MS - 60_000)
  await s.planner.tick()
  assert.equal(s.client.sent.some((c) => c.payload.aps.event === 'start'), false, 'not yet')
  await s.clock.advance(120_000)
  s.client.sent.length = 0
  await s.planner.tick()
  const [start, end] = s.client.sent.filter((c) => ['start', 'end'].includes(c.payload.aps.event))
  assert.equal(start.payload.aps.event, 'start')
  assert.equal(start.payload.aps['attributes-type'], 'BaseActivityAttributes')
  assert.equal(start.token, s.tokens.start)
  assert.equal(end.payload.aps.event, 'end')
  assert.equal(end.token, s.tokens.base)
})

test('base: a failed renewal start leaves the old bubble alone', async () => {
  const s = setup({ prefs: { alwaysOn: true }, respond: (a) => (a.payload.aps.event === 'start' ? { ok: false, status: 503, reason: 'ServiceUnavailable' } : {}) })
  activity(s, 'base', 'old', Math.floor(s.clock.now() / 1000))
  await s.clock.advance(BASE_RENEW_AFTER_MS + 1000)
  await s.planner.tick()
  assert.equal(s.client.sent.some((c) => c.payload.aps.event === 'end'), false)
  assert.ok(s.registry.get(HANDLE).activities.old)
})

test('base: lost by the system it is restarted by push; dismissed by the owner it is NOT, until a launch', async () => {
  const lost = setup({ prefs: { alwaysOn: true } })
  activity(lost, 'base', 'b1', Math.floor(lost.clock.now() / 1000))
  lost.registry.unregister(HANDLE, { activityId: 'b1', byUser: false })
  lost.client.sent.length = 0
  await lost.planner.tick()
  assert.equal(lost.client.sent[0].payload.aps.event, 'start')
  assert.equal(lost.client.sent[0].payload.aps.attributes.title, 'Hermes Bot')
  assert.ok(lost.client.sent[0].payload.aps.attributes.startedAt > 0)

  const dismissed = setup({ prefs: { alwaysOn: true } })
  activity(dismissed, 'base', 'b1', Math.floor(dismissed.clock.now() / 1000))
  dismissed.registry.unregister(HANDLE, { activityId: 'b1', byUser: true })
  dismissed.client.sent.length = 0
  await dismissed.clock.advance(3 * 3600_000)
  await dismissed.planner.tick()
  assert.equal(dismissed.client.sent.length, 0, 'the owner ended it: do not fight')
  dismissed.registry.register(HANDLE, { launch: true })
  assert.equal(dismissed.registry.get(HANDLE).baseDismissedByUser, false)
})

test('base: a 410 on the base token marks it lost, and a restart is backed off to once per 10 minutes', async () => {
  const s = setup({ prefs: { alwaysOn: true }, respond: (a) => (a.payload.aps.event === 'update' ? { ok: false, status: 410, reason: 'Unregistered', drop: true } : { ok: false, status: 503 }) })
  activity(s, 'base', 'b1', Math.floor(s.clock.now() / 1000))
  s.planner.setGateways({ online: 1, total: 1 })
  await s.clock.advance(BASE_MIN_GAP_MS)
  assert.equal(s.registry.get(HANDLE).activities.b1, undefined)
  assert.ok(s.registry.get(HANDLE).baseLostAt)
  s.client.sent.length = 0
  await s.planner.tick()
  await s.planner.tick()
  assert.equal(s.client.sent.filter((c) => c.payload.aps.event === 'start').length, 1)
})

test('base: nothing is sent for a device that did not opt in', async () => {
  const s = setup({ prefs: { alwaysOn: false, approvals: false, notifications: false } })
  activity(s, 'base', 'b1', Math.floor(s.clock.now() / 1000))
  s.planner.setGateways({ online: 1, total: 1 })
  await s.planner.handle(opened())
  await s.clock.advance(BASE_MIN_GAP_MS * 3)
  await s.planner.tick()
  assert.equal(s.client.sent.length, 0)
})

// ------------------------------------------------------------------ call morph

test('call morph: a call on another device morphs this bubble and it returns to idle afterwards', async () => {
  const s = setup({ prefs: { alwaysOn: true } })
  activity(s, 'base', 'b1', Math.floor(s.clock.now() / 1000))
  await s.planner.onRegistered(HANDLE, { activityKind: 'base' })
  await s.clock.advance(BASE_MIN_GAP_MS)
  s.client.sent.length = 0
  const call = (state, owner = 'macHandle01') => normalizeEvent({ type: 'call.state', callId: 'c1', botKey: 'oracle::hermesbot', state, ownerHandle: owner, startedAt: s.clock.now() }).event
  await s.planner.handle(call('active'))
  await s.clock.advance(5_000)
  const morph = s.client.sent.at(-1).payload.aps['content-state']
  assert.equal(morph.mode, 'call')
  assert.equal(morph.call.botName, 'Hermes Bot')
  assert.equal(morph.call.ownerHere, false)
  assert.equal(morph.lastEvent, 'Call with Hermes Bot started')
  await s.planner.handle(call('ended'))
  await s.clock.advance(BASE_MIN_GAP_MS)
  const back = s.client.sent.at(-1).payload.aps['content-state']
  assert.equal(back.mode, 'idle')
  assert.equal(back.lastEvent, 'Call with Hermes Bot ended')
})

test('call morph: the phone that owns the call drives its own bubble (no push to it during the call)', async () => {
  const s = setup({ prefs: { alwaysOn: true } })
  activity(s, 'base', 'b1', Math.floor(s.clock.now() / 1000))
  await s.planner.onRegistered(HANDLE, { activityKind: 'base' })
  await s.clock.advance(BASE_MIN_GAP_MS)
  s.client.sent.length = 0
  await s.planner.handle(normalizeEvent({ type: 'call.state', callId: 'c1', botKey: 'oracle::hermesbot', state: 'active', ownerHandle: HANDLE, startedAt: s.clock.now() }).event)
  s.planner.setGateways({ online: 0, total: 1 })
  await s.clock.advance(BASE_MIN_GAP_MS * 2)
  assert.equal(s.client.sent.length, 0)
})

test('call morph is off when the call bubble preference is off', async () => {
  const s = setup({ prefs: { alwaysOn: true, call: false } })
  activity(s, 'base', 'b1', Math.floor(s.clock.now() / 1000))
  await s.planner.onRegistered(HANDLE, { activityKind: 'base' })
  await s.clock.advance(BASE_MIN_GAP_MS)
  s.client.sent.length = 0
  await s.planner.handle(normalizeEvent({ type: 'call.state', callId: 'c1', botKey: 'oracle::hermesbot', state: 'active', ownerHandle: 'macHandle01', startedAt: s.clock.now() }).event)
  await s.clock.advance(BASE_MIN_GAP_MS)
  assert.ok(s.client.sent.every((c) => c.payload.aps['content-state'].mode === 'idle'))
})

// ------------------------------------------------------------------ test push

test('test push: a fixed alert and a base update, to that device only', async () => {
  const s = setup({ prefs: { alwaysOn: true } })
  activity(s, 'base', 'b1', Math.floor(s.clock.now() / 1000))
  const result = await s.planner.sendTest(HANDLE)
  assert.equal(result.alert.sent, true)
  assert.equal(result.activity.sent, true)
  const alert = s.client.sent.find((c) => c.pushType === 'alert')
  assert.deepEqual(alert.payload.aps.alert, { title: 'Hermes Bot', body: 'Test notification' })
  const act = s.client.sent.find((c) => c.pushType === 'liveactivity')
  assert.equal(act.payload.aps['content-state'].lastEvent, 'Test push')
})

// ------------------------------------------------------------------ the bot speaking on its own (Companion)

const proactive = (over = {}) => ({ type: 'message.proactive', messageId: 'a'.repeat(32), profile: 'hermesbot', text: 'Invoice 1042 is paid. Nothing else to do.', ...over })

test('proactive message: validated and bounded, never empty', () => {
  assert.equal(normalizeEvent(proactive({ messageId: '../x' })).reason, 'bad_message_id')
  assert.equal(normalizeEvent(proactive({ text: '   ' })).reason, 'empty_message')
  assert.equal(normalizeEvent(proactive({ profile: undefined })).reason, 'bad_bot')
  const long = normalizeEvent(proactive({ text: 'word '.repeat(200) })).event
  assert.ok(long.text.length <= 143 && long.text.endsWith('...'))
  assert.equal(normalizeEvent(proactive()).event.botKey, 'oracle::hermesbot')
})

test('proactive message: one alert titled with the bot, the start of the message as body, only when nobody is present', async () => {
  const away = setup()
  await away.planner.handle(normalizeEvent(proactive()).event)
  const alert = away.client.sent.find((c) => c.pushType === 'alert')
  assert.deepEqual(alert.payload.aps.alert, { title: 'Hermes Bot', body: 'Invoice 1042 is paid. Nothing else to do.' })
  assert.equal(alert.payload.aps['thread-id'], 'oracle::hermesbot')
  assert.equal(alert.payload.botKey, 'oracle::hermesbot', 'a tap opens that bot')
  assert.equal(alert.payload.kind, 'reply', 'iOS hides only this kind while the app is in front')
  assert.equal(alert.collapseId, `msg-${'a'.repeat(32)}`.slice(0, 60))
  assert.equal(alert.token, away.tokens.device)

  const present = setup({ presence: true })
  await present.planner.handle(normalizeEvent(proactive()).event)
  assert.equal(present.client.sent.filter((c) => c.pushType === 'alert').length, 0, 'an active desktop keeps it silent')

  const off = setup({ prefs: { notifications: false } })
  await off.planner.handle(normalizeEvent(proactive()).event)
  assert.equal(off.client.sent.filter((c) => c.pushType === 'alert').length, 0, 'the owner turned notifications off')
})

test('proactive message: a skipped alert logs why, a sent one logs no skip', async () => {
  const reasons = async (opts) => {
    const lines = []
    const s = setup({ ...opts, log: (l) => lines.push(l) })
    await s.planner.handle(normalizeEvent(proactive()).event)
    return lines.filter((l) => l.startsWith('apns message.alert skipped'))
  }
  assert.deepEqual(await reasons({ presence: true }), ['apns message.alert skipped reason=desktop_active'])
  assert.deepEqual(await reasons({ prefs: { notifications: false } }), ['apns message.alert skipped reason=notifications_off'])
  assert.deepEqual(await reasons({}), [])
})

// ------------------------------------------------------------------ hermes-bot-phone: a Bot's change for Neo's iPhone

const NEO = 'dev.supersaiyan.hermesneo'
const phone = (over = {}) => ({ type: 'phone.changes', changeId: 'ch_abcdefgh1234', kind: 'add_event', auto: false, profile: 'hermesbot',
  title: 'wants to add an event', summary: 'Add "Lunch", Wed 9 Dec, 12:30 to 13:30', deviceId: 'dev-0123456789', ...over })
// A throwaway device key: the phone's private half stays in the test, the public half is what Neo registers.
const PHONE_PRIVATE = Buffer.from(Array.from({ length: 32 }, (_, i) => i + 1))
const PHONE_KEY = publicKeyForTests(PHONE_PRIVATE)
const sharing = { topic: NEO, phoneDevice: 'dev-0123456789', phoneKey: PHONE_KEY }

test('phone change: validated and bounded', () => {
  assert.equal(normalizeEvent(phone({ changeId: 'x' })).reason, 'bad_change_id')
  assert.equal(normalizeEvent(phone({ kind: 'erase_phone' })).reason, 'bad_kind')
  assert.equal(normalizeEvent(phone({ summary: ' ' })).reason, 'empty_summary')
  assert.equal(normalizeEvent(phone({ profile: undefined })).reason, 'bad_bot')
  assert.equal(normalizeEvent(phone({ deviceId: '../x' })).event.deviceId, null)
  assert.equal(normalizeEvent(phone({ kind: 'run_shortcut', auto: true })).event.auto, false, 'a Shortcut run always asks')
  assert.ok(normalizeEvent(phone({ summary: 'word '.repeat(100) })).event.summary.length <= 163)
})

test('phone change: an alert with Neo\'s category to Neo only, even with chat notifications off or a desktop present', async () => {
  const s = setup({ prefs: { notifications: false }, presence: true, device: sharing, allowedTopics: [NEO] })
  await s.planner.handle(normalizeEvent(phone()).event)
  const alert = s.client.sent.find((c) => c.pushType === 'alert')
  assert.deepEqual(alert.payload.aps.alert, PHONE_CLEAR_ALERT.change)
  assert.equal(alert.payload.aps.category, 'neo.phone.change')
  assert.equal(alert.payload.aps['mutable-content'], 1, 'Neo\'s notification service opens the sealed words')
  assert.deepEqual(Object.keys(alert.payload.neoPhone), ['changeId', 'deviceId', 'sealed'])
  assert.equal(alert.payload.neoPhone.changeId, 'ch_abcdefgh1234')
  assert.deepEqual(openForTests(PHONE_PRIVATE, alert.payload.neoPhone.sealed), {
    changeId: 'ch_abcdefgh1234', kind: 'add_event', title: 'Hermes Bot wants to add an event', body: 'Add "Lunch", Wed 9 Dec, 12:30 to 13:30',
  })
  assert.equal(alert.topic, NEO)
  assert.equal(alert.collapseId, 'phone-ch_abcdefgh1234')

  await s.planner.handle(normalizeEvent(phone({ changeId: 'ch_run000000001', kind: 'run_shortcut' })).event)
  const run = s.client.sent.filter((c) => c.pushType === 'alert').at(-1)
  assert.equal(run.payload.aps.category, 'neo.phone.run')
  assert.deepEqual(run.payload.aps.alert, PHONE_CLEAR_ALERT.run)

  const other = setup()
  await other.planner.handle(normalizeEvent(phone()).event)
  assert.equal(other.client.sent.filter((c) => c.payload?.neoPhone).length, 0, 'the other app never gets a phone change')
})

test('phone change: an add the owner lets Bots make without asking is a silent background wake', async () => {
  const s = setup({ device: sharing, allowedTopics: [NEO] })
  await s.planner.handle(normalizeEvent(phone({ auto: true })).event)
  const wake = s.client.sent.find((c) => c.payload?.neoPhone)
  assert.equal(wake.pushType, 'background')
  assert.equal(wake.priority, 5)
  assert.deepEqual(wake.payload.aps, { 'content-available': 1 })
  assert.deepEqual(wake.payload.neoPhone, { changeId: 'ch_abcdefgh1234', deviceId: 'dev-0123456789' }, 'ids only')
  assert.equal(wake.token, s.tokens.device)
})

test('phone change: only the phone that shares under the change\'s device id gets it, never the owner\'s other phones', async () => {
  const lines = []
  const s = setup({ device: sharing, allowedTopics: [NEO], log: (line) => lines.push(line) })
  const ipad = hexToken()
  s.registry.register('ipad-handle', { deviceToken: ipad, topic: NEO, phoneDevice: 'dev-ipad-987654', prefs: { notifications: true } })
  const mac = hexToken()
  s.registry.register('mac-handle', { deviceToken: mac, topic: NEO, prefs: { notifications: true } })
  await s.planner.handle(normalizeEvent(phone()).event)
  const sent = s.client.sent.filter((c) => c.payload?.neoPhone)
  assert.deepEqual(sent.map((c) => c.token), [s.tokens.device], 'the summary reaches only the phone that owns the change')
  assert.equal(lines.filter((l) => l === 'apns phone.change skipped reason=other_phone').length, 2)

  lines.length = 0
  await s.planner.handle(normalizeEvent(phone({ changeId: 'ch_nodevice0001', deviceId: undefined })).event)
  assert.equal(s.client.sent.filter((c) => c.payload?.neoPhone?.changeId === 'ch_nodevice0001').length, 0, 'no device id: no push')
  assert.ok(lines.includes('apns phone.change skipped reason=no_phone_device'))

  // Sharing turned off on the phone while Requests stay on: the box forgets its id and sends it no more changes.
  s.registry.register(HANDLE, { phoneDevice: '' })
  assert.equal(s.registry.get(HANDLE).phoneDevice, undefined)
  await s.planner.handle(normalizeEvent(phone({ changeId: 'ch_afteroff0001' })).event)
  assert.equal(s.client.sent.filter((c) => c.payload?.neoPhone?.changeId === 'ch_afteroff0001').length, 0)
  assert.equal(s.registry.register(HANDLE, { phoneDevice: '../etc' }).reason, 'bad_phoneDevice')
})

test('phone change: the push never outlives the change on the box', async () => {
  const lines = []
  const s = setup({ device: sharing, allowedTopics: [NEO], log: (line) => lines.push(line) })
  const nowS = () => Math.floor(s.clock.now() / 1000)
  // A Shortcut run waits an hour on the box: its alert expires with it, not a day later.
  await s.planner.handle(normalizeEvent(phone({ kind: 'run_shortcut', changeId: 'ch_run000000002', expiresAt: nowS() + 3600 })).event)
  assert.equal(s.client.sent.find((c) => c.payload?.neoPhone?.changeId === 'ch_run000000002').expiration, nowS() + 3600)
  // A week-long change keeps the day-long alert.
  await s.planner.handle(normalizeEvent(phone({ changeId: 'ch_week00000001', expiresAt: nowS() + 7 * 86400 })).event)
  assert.equal(s.client.sent.find((c) => c.payload?.neoPhone?.changeId === 'ch_week00000001').expiration, nowS() + PHONE_TTL_S)
  // One the box no longer offers is not sent at all.
  await s.planner.handle(normalizeEvent(phone({ changeId: 'ch_gone00000001', expiresAt: nowS() - 1 })).event)
  assert.equal(s.client.sent.filter((c) => c.payload?.neoPhone?.changeId === 'ch_gone00000001').length, 0)
  assert.ok(lines.includes('apns phone.change skipped reason=expired'))
  assert.equal(normalizeEvent(phone({ expiresAt: 'soon' })).event.expiresAt, null)
})

test('phone change: APNs never carries the change\'s words, only kind-level text and ids', async () => {
  // Distinctive words in every field a Bot or the owner controls: none may reach Apple in the clear.
  const secret = { profile: 'zephyrine', botName: 'Zephyrine', title: 'wants to add an event Quokkafest', summary: 'Add "Quokkafest", Sat 12 Dec 19:45, list Tangerine, Shortcut Marmalade' }
  const leaked = (request) => ['Zephyrine', 'Quokkafest', 'Tangerine', 'Marmalade', '19:45'].filter((word) => JSON.stringify(request).includes(word))
  const s = setup({ prefs: { alwaysOn: true }, device: sharing, allowedTopics: [NEO] })
  activity(s, 'base', 'base-1', Math.floor(s.clock.now() / 1000))
  for (const over of [{}, { changeId: 'ch_runrunrun0001', kind: 'run_shortcut' }, { changeId: 'ch_autoauto0001', auto: true }]) {
    await s.planner.handle(normalizeEvent(phone({ ...secret, ...over })).event)
  }
  const sent = s.client.sent.filter((c) => c.payload?.neoPhone)
  assert.deepEqual(sent.map((c) => c.pushType), ['alert', 'alert', 'background'])
  for (const request of sent) {
    const { sealed, ...clear } = request.payload.neoPhone
    assert.deepEqual(leaked({ ...request, payload: { ...request.payload, neoPhone: clear } }), [], `${request.pushType} leaks in the clear`)
    if (sealed) assert.deepEqual(leaked(openForTests(PHONE_PRIVATE, sealed)).sort(), ['19:45', 'Marmalade', 'Quokkafest', 'Tangerine', 'Zephyrine'])
  }
  // The base bubble's last line goes through APNs too (a Live Activity update): kind-level text only.
  s.planner.setGateways({ online: 1, total: 1 })
  await s.clock.advance(BASE_MIN_GAP_MS + 1)
  const bases = s.client.sent.filter((c) => c.payload?.aps?.['content-state']?.lastEvent)
  assert.ok(bases.length > 0)
  assert.equal(bases.at(-1).payload.aps['content-state'].lastEvent, PHONE_CLEAR_ALERT.change.title.slice(0, 60))
  const everything = s.client.sent.map((c) => (c.payload?.neoPhone?.sealed ? { ...c, payload: { ...c.payload, neoPhone: { ...c.payload.neoPhone, sealed: null } } } : c))
  assert.deepEqual(leaked(everything), [])
})

test('phone change: a registration without a key gets the kind-level alert alone, never the words', async () => {
  const lines = []
  const s = setup({ device: { topic: NEO, phoneDevice: 'dev-0123456789' }, allowedTopics: [NEO], log: (line) => lines.push(line) })
  await s.planner.handle(normalizeEvent(phone()).event)
  const alert = s.client.sent.find((c) => c.payload?.neoPhone)
  assert.deepEqual(alert.payload.aps.alert, PHONE_CLEAR_ALERT.change)
  assert.deepEqual(alert.payload.neoPhone, { changeId: 'ch_abcdefgh1234', deviceId: 'dev-0123456789' })
  assert.ok(!JSON.stringify(alert).includes('Lunch'))
  assert.ok(lines.includes('apns phone.alert kind-only reason=no_phone_key'))
})

test('phone change: the key comes and goes with the sharing id, and a bad key is refused', () => {
  const s = setup({ device: sharing, allowedTopics: [NEO] })
  assert.equal(s.registry.get(HANDLE).phoneKey, PHONE_KEY)
  assert.equal(s.registry.register(HANDLE, { phoneKey: 'AAAA' }).reason, 'bad_phoneKey')
  assert.equal(s.registry.register(HANDLE, { phoneKey: Buffer.alloc(31).toString('base64') }).reason, 'bad_phoneKey')
  assert.equal(s.registry.get(HANDLE).phoneKey, PHONE_KEY, 'a refused call changes nothing')
  s.registry.register(HANDLE, { phoneDevice: 'dev-another-id1' })
  assert.equal(s.registry.get(HANDLE).phoneKey, undefined, 'another sharing id never keeps the old key')
  s.registry.register(HANDLE, { phoneDevice: 'dev-another-id1', phoneKey: PHONE_KEY })
  s.registry.register(HANDLE, { phoneDevice: '' })
  assert.equal(s.registry.get(HANDLE).phoneKey, undefined, 'sharing off forgets the key')
  s.registry.register(HANDLE, { phoneKey: PHONE_KEY })
  assert.equal(s.registry.get(HANDLE).phoneKey, undefined, 'no key without a sharing id')
})
