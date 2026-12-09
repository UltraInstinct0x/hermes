/**
 * S22: the APNs routes and the loopback intake on a real BFF with a FAKE APNs HTTP/2 server. Disabled by
 * default, device-credential auth, registration, status without tokens, the test push, the intake secret, and
 * that nothing sensitive reaches a log line or an audit record.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'

import { resolveApns, INTAKE_PATH, INTAKE_SECRET_HEADER } from '../apns-push.mjs'
import { request } from './helpers.mjs'
import { jsonHeaders, ownerHeaders, startBff } from './s07-harness.mjs'
import { KEY_ID, TEAM_ID, TOPIC, createFakeApns, hexToken, makeKeyFile } from './apns-harness.mjs'

async function pairIos(port) {
  const create = await request(port, '/bff/pair/create', { method: 'POST', headers: ownerHeaders })
  const token = JSON.parse(create.text).url.split('#')[1]
  const redeem = await request(port, '/bff/pair/redeem', { method: 'POST', headers: jsonHeaders, body: JSON.stringify({ token, deviceLabel: 'My iPhone', client: 'ios' }) })
  const body = JSON.parse(redeem.text)
  return { handle: body.device.id, bearer: { authorization: `Bearer ${body.deviceToken}`, connection: 'close', ...jsonHeaders } }
}

async function startWithApns({ respond, topic = TOPIC, topics, exactIdLockScreenAnswers, neoOnlyRequests } = {}) {
  const key = makeKeyFile()
  const fake = createFakeApns({ respond })
  const authority = await fake.listen()
  const secretFile = path.join(key.dir, 'intake-secret')
  const started = await startBff({
    apns: { enabled: true, keyFile: key.file, keyId: KEY_ID, teamId: TEAM_ID, topic, ...(topics ? { topics } : {}), environment: 'sandbox', intakeSecretFile: secretFile, exactIdLockScreenAnswers, neoOnlyRequests },
    apnsAuthorityFor: () => authority,
  })
  const secret = fs.readFileSync(secretFile, 'utf8').trim()
  return { ...started, fake, key, secret, async close() { await started.bff.close(); await fake.close() } }
}

const post = (port, p, headers, body) => request(port, p, { method: 'POST', headers, body: JSON.stringify(body) })
const intake = (s, body, headers = {}) => post(s.port, INTAKE_PATH, { ...jsonHeaders, [INTAKE_SECRET_HEADER]: s.secret, ...headers }, body)

test('disabled by default: every APNs route and the intake are 404, health says disabled, nothing is written', async () => {
  const { bff, port, stateDir } = await startBff()
  try {
    const device = await pairIos(port)
    for (const [method, p] of [['GET', '/bff/push/apns/status'], ['POST', '/bff/push/apns/register'], ['DELETE', '/bff/push/apns/register'], ['POST', '/bff/push/apns/test']]) {
      assert.equal((await request(port, p, { method, headers: { ...device.bearer, connection: 'close' }, body: method === 'GET' ? undefined : '{}' })).status, 404, `${method} ${p}`)
    }
    assert.equal((await post(port, INTAKE_PATH, jsonHeaders, { type: 'call.state' })).status, 404)
    assert.equal(JSON.parse((await request(port, '/bff/health')).text).apns, 'disabled')
    assert.equal(fs.existsSync(path.join(stateDir, 'apns.json')), false)
    assert.equal(fs.existsSync(path.join(stateDir, 'push-intake-secret')), false)
  } finally {
    await bff.close()
  }
})

test('resolveApns: all four settings or nothing; bad ids and a bad environment are calm', () => {
  const logs = []
  const log = (l) => logs.push(l)
  assert.equal(resolveApns({}, { log }).enabled, false)
  assert.equal(resolveApns({ BFF_APNS_KEY_FILE: '/k.p8' }, { log }).enabled, false)
  assert.equal(resolveApns({ BFF_APNS_KEY_FILE: '/k.p8', BFF_APNS_KEY_ID: 'short', BFF_APNS_TEAM_ID: TEAM_ID, BFF_APNS_TOPIC: TOPIC }, { log }).enabled, false)
  const env = { BFF_APNS_KEY_FILE: '/k.p8', BFF_APNS_KEY_ID: KEY_ID, BFF_APNS_TEAM_ID: TEAM_ID, BFF_APNS_TOPIC: TOPIC, BFF_APNS_ENV: 'sandbox' }
  assert.equal(resolveApns(env, { log, stateDir: '/s' }).neoOnlyRequests, false)
  assert.equal(resolveApns({ ...env, BFF_APNS_REQUESTS_NEO_ONLY: '1' }, { log, stateDir: '/s' }).neoOnlyRequests, true)
  const ok = resolveApns(env, { log, stateDir: '/s' })
  assert.deepEqual([ok.enabled, ok.environment, ok.intakeSecretFile], [true, 'sandbox', '/s/push-intake-secret'])
  assert.equal(ok.exactIdLockScreenAnswers, false)
  assert.equal(resolveApns({ ...env, BFF_APNS_EXACT_ID_LOCK_SCREEN_ANSWERS: '1' }).exactIdLockScreenAnswers, true)
  assert.equal(resolveApns({ BFF_APNS_KEY_FILE: '/k.p8', BFF_APNS_KEY_ID: KEY_ID, BFF_APNS_TEAM_ID: TEAM_ID, BFF_APNS_TOPIC: TOPIC, BFF_APNS_ENV: 'x' }, { log }).environment, 'production')
  assert.ok(logs.length >= 3)
})

test('auth: no credential is 403, the desktop identity alone cannot register (no device to attach tokens to)', async () => {
  const s = await startWithApns()
  try {
    assert.equal((await request(s.port, '/bff/push/apns/status')).status, 403)
    assert.equal((await request(s.port, '/bff/push/apns/status', { headers: ownerHeaders })).status, 403)
    assert.equal((await post(s.port, '/bff/push/apns/register', { ...ownerHeaders, ...jsonHeaders }, { deviceToken: hexToken() })).status, 403)
  } finally {
    await s.close()
  }
})

test('register, status (booleans only), unregister; the file is 0600 and no token reaches logs or audit', async () => {
  const s = await startWithApns()
  try {
    const device = await pairIos(s.port)
    const tokens = { device: hexToken(), start: hexToken(), activity: hexToken() }
    const reg = await post(s.port, '/bff/push/apns/register', device.bearer, { deviceToken: tokens.device, pushToStartToken: tokens.start, environment: 'sandbox', prefs: { approvals: true, notifications: true, alwaysOn: false, call: true } })
    assert.equal(reg.status, 200)
    await post(s.port, '/bff/push/apns/register', device.bearer, { activity: { id: 'act-1', kind: 'base', token: tokens.activity } })
    const status = JSON.parse((await request(s.port, '/bff/push/apns/status', { headers: device.bearer })).text)
    assert.deepEqual(status.registered, { deviceToken: true, pushToStart: true, pushToStartKinds: ['base', 'requests'], base: true, requests: false })
    assert.equal(status.environment, 'sandbox')
    assert.equal(status.prefs.approvals, true)
    for (const t of Object.values(tokens)) assert.ok(!JSON.stringify(status).includes(t))
    assert.equal(fs.statSync(path.join(s.stateDir, 'apns.json')).mode & 0o777, 0o600)
    assert.equal(fs.statSync(path.join(s.key.dir, 'intake-secret')).mode & 0o777, 0o600)

    const bad = await post(s.port, '/bff/push/apns/register', device.bearer, { deviceToken: 'nothex' })
    assert.equal(bad.status, 400)
    const del = await request(s.port, '/bff/push/apns/register', { method: 'DELETE', headers: { ...device.bearer, 'content-length': '36' }, body: JSON.stringify({ activityId: 'act-1', byUser: true }) })
    assert.equal(del.status, 200, del.text)
    assert.equal(JSON.parse(del.text).removed, 1)
    const after = JSON.parse((await request(s.port, '/bff/push/apns/status', { headers: device.bearer })).text)
    assert.equal(after.registered.base, false)
    assert.equal(after.baseDismissedByUser, true)

    const everything = [...s.logs, fs.readFileSync(path.join(s.stateDir, 'audit.log'), 'utf8')].join('\n')
    for (const t of Object.values(tokens)) assert.ok(!everything.includes(t), 'a token leaked into a log or the audit')
    assert.ok(!everything.includes(s.secret))
  } finally {
    await s.close()
  }
})

test('register keeps the phone sharing id Neo sends (phoneDevice) and its key (phoneKey), and "" clears both', async () => {
  const s = await startWithApns()
  try {
    const device = await pairIos(s.port)
    const stored = () => Object.values(JSON.parse(fs.readFileSync(path.join(s.stateDir, 'apns.json'), 'utf8')).devices ?? {})
    const reg = await post(s.port, '/bff/push/apns/register', device.bearer, { deviceToken: hexToken(), phoneDevice: 'ph-0123456789abcdef01234567' })
    assert.equal(reg.status, 200, reg.text)
    assert.deepEqual(stored().map((r) => r.phoneDevice), ['ph-0123456789abcdef01234567'])
    assert.equal((await post(s.port, '/bff/push/apns/register', device.bearer, { phoneDevice: '../x' })).status, 400)
    // The key its changes are sealed to: stored with the id, never answered by status, gone with the id.
    const phoneKey = Buffer.alloc(32, 9).toString('base64')
    assert.equal((await post(s.port, '/bff/push/apns/register', device.bearer, { phoneDevice: 'ph-0123456789abcdef01234567', phoneKey })).status, 200)
    assert.deepEqual(stored().map((r) => r.phoneKey), [phoneKey])
    assert.equal((await post(s.port, '/bff/push/apns/register', device.bearer, { phoneKey: 'not-a-key' })).status, 400)
    const status = (await request(s.port, '/bff/push/apns/status', { headers: device.bearer })).text
    assert.ok(!status.includes(phoneKey), 'status never returns the key')
    assert.equal((await post(s.port, '/bff/push/apns/register', device.bearer, { phoneDevice: '' })).status, 200)
    assert.deepEqual(stored().map((r) => r.phoneDevice), [undefined])
    assert.deepEqual(stored().map((r) => r.phoneKey), [undefined])
  } finally {
    await s.close()
  }
})

test('revoking a device removes its tokens', async () => {
  const s = await startWithApns()
  try {
    const device = await pairIos(s.port)
    await post(s.port, '/bff/push/apns/register', device.bearer, { deviceToken: hexToken() })
    assert.ok(s.bff.apns.registry.get(device.handle))
    await request(s.port, `/bff/devices/${device.handle}`, { method: 'DELETE', headers: ownerHeaders })
    assert.equal(s.bff.apns.registry.get(device.handle), null)
  } finally {
    await s.close()
  }
})

test('test push: the fake Apple receives a fixed alert and a base activity start, and a seventh try in a minute is rate limited', async () => {
  const s = await startWithApns()
  try {
    const device = await pairIos(s.port)
    await post(s.port, '/bff/push/apns/register', device.bearer, { deviceToken: hexToken(), pushToStartToken: hexToken(), environment: 'sandbox' })
    const res = await post(s.port, '/bff/push/apns/test', device.bearer, {})
    const body = JSON.parse(res.text)
    assert.equal(res.status, 200)
    assert.equal(body.alert.sent, true)
    assert.equal(body.activity.via, 'start')
    const types = s.fake.seen.map((r) => r.headers['apns-push-type']).sort()
    assert.deepEqual(types, ['alert', 'liveactivity'])
    const alert = s.fake.seen.find((r) => r.headers['apns-push-type'] === 'alert')
    assert.deepEqual(alert.body.aps.alert, { title: 'Hermes Bot', body: 'Test notification' })
    assert.equal(alert.headers['apns-topic'], TOPIC)
    for (let i = 0; i < 5; i += 1) await post(s.port, '/bff/push/apns/test', device.bearer, {})
    assert.equal((await post(s.port, '/bff/push/apns/test', device.bearer, {})).status, 429)
  } finally {
    await s.close()
  }
})

test('a second app (Hermes Neo) registers with its allowlisted topic: its alert and Live Activity go to that topic; an unlisted topic is 400 and changes nothing', async () => {
  const NEO = 'dev.example.hermesneo'
  const s = await startWithApns({ topics: [TOPIC, NEO] })
  try {
    const neo = await pairIos(s.port)
    const reg = await post(s.port, '/bff/push/apns/register', neo.bearer, { deviceToken: hexToken(), pushToStartToken: hexToken(), environment: 'sandbox', topic: NEO })
    assert.equal(reg.status, 200, reg.text)
    await post(s.port, '/bff/push/apns/test', neo.bearer, {})
    const topics = Object.fromEntries(s.fake.seen.map((r) => [r.headers['apns-push-type'], r.headers['apns-topic']]))
    assert.deepEqual(topics, { alert: NEO, liveactivity: `${NEO}.push-type.liveactivity` })

    const other = await pairIos(s.port)
    assert.equal((await post(s.port, '/bff/push/apns/register', other.bearer, { deviceToken: hexToken(), topic: 'dev.example.unknown' })).status, 400)
    assert.equal(s.bff.apns.registry.get(other.handle), null, 'nothing stored for a refused topic')
  } finally {
    await s.close()
  }
})

test('Neo request opt-in sends fallback alerts and Live Activities, without enabling chat alerts or changing legacy alerts', async () => {
  const topic = 'dev.supersaiyan.hermesneo'
  const s = await startWithApns({ topics: [TOPIC, topic] })
  try {
    const prefs = { approvals: true, notifications: false }
    const neo = await pairIos(s.port)
    const activity = await pairIos(s.port)
    const legacy = await pairIos(s.port)
    const optedOut = await pairIos(s.port)
    for (const [device, config] of [
      [neo, { topic, prefs }],
      [activity, { topic, prefs, pushToStartTokens: { requests: hexToken() } }],
      [legacy, { prefs: { approvals: false, notifications: true } }],
      [optedOut, { topic, prefs: { approvals: false, notifications: false } }],
    ]) {
      const result = await post(s.port, '/bff/push/apns/register', device.bearer, { deviceToken: hexToken(), ...config })
      assert.equal(result.status, 200, result.text)
    }
    const requestId = 'srq-123456789abc'
    const choices = ['US', 'EU']
    assert.equal((await intake(s, { type: 'request.opened', requestId, kind: 'clarify', profile: 'hermesbot', prompt: 'Which region?', choices, questionId: 'q1' })).status, 200)
    assert.equal(s.fake.seen.length, 3)
    const alert = s.fake.seen.find((r) => r.headers['apns-topic'] === topic)
    assert.equal(alert.body.aps.category, 'hermes.request.question')
    assert.equal(alert.body.requestId, requestId)
    assert.equal(alert.body.botKey, 'oracle::hermesbot')
    const start = s.fake.seen.find((r) => r.headers['apns-topic'] === `${topic}.push-type.liveactivity`)
    assert.equal(start.body.aps.event, 'start')
    assert.deepEqual(start.body.aps['content-state'].choices, choices)
    assert.equal(start.body.aps['content-state'].questionId, 'q1')
    assert.equal(start.body.aps['content-state'].requestId, requestId)
    const legacyAlert = s.fake.seen.find((r) => r.headers['apns-topic'] === TOPIC)
    assert.equal(legacyAlert.body.requestId, requestId)

    assert.equal((await intake(s, { type: 'message.proactive', messageId: 'reply-1', profile: 'hermesbot', text: 'Done.' })).status, 200)
    assert.deepEqual(s.fake.seen.slice(3).map((r) => [r.headers['apns-topic'], r.body.kind]), [[TOPIC, 'reply']])
  } finally {
    await s.close()
  }
})

for (const exactIdLockScreenAnswers of [undefined, true]) {
  test(`Neo request metadata and in-app fallback with box flag ${exactIdLockScreenAnswers ? 'on' : 'off'}`, async () => {
    const topic = 'dev.supersaiyan.hermesneo'
    const s = await startWithApns({ topics: [TOPIC, topic], exactIdLockScreenAnswers })
    try {
      const prefs = { approvals: true, notifications: false }
      let activityDevice
      for (const activity of [false, true]) {
        const device = await pairIos(s.port)
        if (activity) activityDevice = device
        const result = await post(s.port, '/bff/push/apns/register', device.bearer, {
          topic, prefs, deviceToken: hexToken(), ...(activity ? { pushToStartTokens: { requests: hexToken() } } : {}),
        })
        assert.equal(result.status, 200, result.text)
      }
      const common = { type: 'request.opened', profile: 'hermesbot', sessionId: 'session-1', executionGeneration: 0 }
      for (const [i, event] of [
        { kind: 'clarify', choices: ['US', 'EU'], questionId: 'q1', prompt: 'Which region?' },
        { kind: 'approval', approvalKind: 'restricted', command: 'a flagged command', choices: ['once', 'deny'] },
        { kind: 'approval', approvalKind: 'command', command: 'x'.repeat(4094), choices: ['once', 'deny'] },
        { kind: 'approval', approvalKind: 'command', command: 'printf "a\\nb"', choices: ['once', 'deny'] },
      ].entries()) {
        const requestId = `native-${i}`
        const count = s.fake.seen.length
        assert.equal((await intake(s, { ...common, ...event, requestId })).status, 200)
        const [alert, activity] = ['alert', 'liveactivity'].map((type) => s.fake.seen.slice(count).find((r) => r.headers['apns-push-type'] === type)?.body)
        assert.equal(activity.aps.event, 'start')
        const states = [alert, activity.aps['content-state']]
        for (const state of states) {
          assert.equal(state.requestId, requestId)
          const answerable = exactIdLockScreenAnswers && (i === 0 || i === 3)
          assert.equal(state.sessionId, answerable ? common.sessionId : undefined)
          assert.equal(state.executionGeneration, answerable ? 0 : undefined)
          assert.equal(state.approvalKind, exactIdLockScreenAnswers && i > 0 ? (i === 3 ? 'command' : 'restricted') : undefined)
          assert.equal(state.command, exactIdLockScreenAnswers && i === 3 ? event.command : undefined)
          if (exactIdLockScreenAnswers) assert.equal(state.needsApp, !answerable)
        }
        assert.equal(alert.aps.category, !exactIdLockScreenAnswers || i === 0 || i === 3
          ? `hermes.request.${i === 0 ? 'question' : 'approval'}` : undefined)
        if (exactIdLockScreenAnswers && i === 3) assert.equal(alert.aps.alert.body, event.command)
        const registration = await post(s.port, '/bff/push/apns/register', activityDevice.bearer, {
          activity: { id: `req-${i}`, kind: 'requests', token: hexToken() },
        })
        assert.equal(registration.status, 200, registration.text)
        assert.equal((await intake(s, { type: 'request.resolved', requestId, outcome: 'answered' })).status, 200)
        const end = s.fake.seen.at(-1).body.aps
        assert.equal(end.event, 'end')
        assert.equal(end['content-state'].sessionId, undefined)
        assert.equal(end['content-state'].command, undefined)
      }
    } finally {
      await s.close()
    }
  })
}

test('intake: needs the shared secret, refuses a proxied request, rejects junk, then drives the push', async () => {
  const s = await startWithApns()
  try {
    const device = await pairIos(s.port)
    await post(s.port, '/bff/push/apns/register', device.bearer, { deviceToken: hexToken(), pushToStartToken: hexToken(), environment: 'sandbox', prefs: { approvals: true, notifications: true } })
    const event = { type: 'request.opened', requestId: 'req1', kind: 'approval', profile: 'hermesbot', prompt: 'ls -la' }
    assert.equal((await post(s.port, INTAKE_PATH, jsonHeaders, event)).status, 403, 'no secret')
    assert.equal((await post(s.port, INTAKE_PATH, { ...jsonHeaders, [INTAKE_SECRET_HEADER]: 'x'.repeat(64) }, event)).status, 403, 'wrong secret')
    assert.equal((await intake(s, event, { 'tailscale-user-login': 'owner@example.com' })).status, 403, 'came through tailscale serve')
    assert.equal((await request(s.port, INTAKE_PATH, { headers: { [INTAKE_SECRET_HEADER]: s.secret } })).status, 405)
    assert.equal((await intake(s, { type: 'nope' })).status, 400)
    assert.equal(s.fake.seen.length, 0)

    assert.equal((await intake(s, event)).status, 200)
    assert.equal(s.fake.seen.length, 1)
    const start = s.fake.seen[0]
    assert.equal(start.headers['apns-push-type'], 'liveactivity')
    assert.equal(start.body.aps.event, 'start')
    assert.equal(start.body.aps['content-state'].detail, 'ls -la')
    assert.ok(!s.logs.join('\n').includes(s.secret))
  } finally {
    await s.close()
  }
})

test('S25: a phone in front drives its own bubble; its presence away hands the running summary back to the box', async () => {
  const s = await startWithApns()
  try {
    const device = await pairIos(s.port)
    await post(s.port, '/bff/push/apns/register', device.bearer, { deviceToken: hexToken(), environment: 'sandbox', prefs: { alwaysOn: true, approvals: true, notifications: true, call: true } })
    assert.equal((await post(s.port, '/bff/presence', device.bearer, { surface: 'phone', active: true })).status, 200)
    await post(s.port, '/bff/push/apns/register', device.bearer, { activity: { id: 'base-1', kind: 'base', token: hexToken() } })
    const startedAt = Math.floor(Date.now() / 1000) - 120
    const running = { type: 'running.state', source: 'hermesbot:4242', profile: 'hermesbot', rows: [{ kind: 'turn', startedAt, tool: 'terminal' }] }
    assert.equal((await intake(s, running)).status, 200)
    await new Promise((resolve) => setTimeout(resolve, 50))
    assert.equal(s.fake.seen.length, 0, 'the app in front updates its bubble itself')
    assert.equal((await post(s.port, '/bff/presence', device.bearer, { surface: 'phone', active: false })).status, 200)
    // the hand-over push signs a token and opens HTTP/2 to the fake Apple: allow a loaded test machine time
    for (let i = 0; i < 400 && s.fake.seen.length === 0; i += 1) await new Promise((resolve) => setTimeout(resolve, 25))
    const update = s.fake.seen.at(-1)
    assert.equal(update.body.aps.event, 'update')
    assert.deepEqual(update.body.aps['content-state'].running, [{ botKey: 'oracle::hermesbot', botName: 'Hermes Bot', kind: 'turn', startedAt, line: 'Using terminal' }])
  } finally {
    await s.close()
  }
})

test('the home reads which bots run from the same running.state rows (keys only), and an empty snapshot clears it', async () => {
  const s = await startWithApns()
  try {
    const device = await pairIos(s.port)
    const read = async () => {
      const res = await request(s.port, '/bff/running', { method: 'GET', headers: device.bearer })
      assert.equal(res.status, 200)
      return JSON.parse(res.text).bots
    }
    assert.deepEqual(await read(), [])
    const startedAt = Math.floor(Date.now() / 1000)
    assert.equal((await intake(s, { type: 'running.state', source: 'hermesbot:4242', profile: 'hermesbot', rows: [{ kind: 'turn', startedAt, tool: 'terminal' }] })).status, 200)
    assert.deepEqual(await read(), ['oracle::hermesbot'])
    const detail = JSON.parse((await request(s.port, '/bff/running', { method: 'GET', headers: device.bearer })).text).rows
    assert.deepEqual(detail, [{ bot: 'oracle::hermesbot', startedAt, tool: 'terminal', delegations: 0, phase: 'thinking', since: startedAt }])
    // the one state model rides the same answer
    const body = JSON.parse((await request(s.port, '/bff/running', { method: 'GET', headers: device.bearer })).text)
    assert.deepEqual(body.states, { 'oracle::hermesbot': { state: 'thinking', since: startedAt } })
    assert.deepEqual(body.speaking, [])
    await intake(s, { type: 'running.state', source: 'hermesbot:4242', profile: 'hermesbot', rows: [{ kind: 'turn', startedAt, phase: 'speaking', since: startedAt + 1 }] })
    const live = JSON.parse((await request(s.port, '/bff/running', { method: 'GET', headers: device.bearer })).text)
    assert.deepEqual(live.states, { 'oracle::hermesbot': { state: 'speaking', since: startedAt + 1 } })
    assert.deepEqual(live.speaking, ['oracle::hermesbot'], 'the route serves the speaking set (it was empty before: apns never exposed it)')
    // long poll: an unchanged state waits; a change answers at once
    const held = Date.now()
    const same = JSON.parse((await request(s.port, `/bff/running?known=${live.version}&wait=0.4`, { method: 'GET', headers: device.bearer })).text)
    assert.ok(Date.now() - held >= 350, 'unchanged: held for the wait')
    assert.equal(same.version, live.version)
    const pending = request(s.port, `/bff/running?known=${live.version}&wait=10`, { method: 'GET', headers: device.bearer })
    await new Promise((r) => setTimeout(r, 150))
    const flipAt = Date.now()
    await intake(s, { type: 'running.state', source: 'hermesbot:4242', profile: 'hermesbot', rows: [] })
    const changed = JSON.parse((await pending).text)
    assert.ok(Date.now() - flipAt < 1000, 'answered as soon as the state changed')
    assert.deepEqual(changed.states, {})
    assert.equal((await intake(s, { type: 'running.state', source: 'hermesbot:4242', profile: 'hermesbot', rows: [] })).status, 200)
    assert.deepEqual(await read(), [])
  } finally {
    await s.close()
  }
})

test('neo-only requests: an approval card reaches the Neo app and no other registered app', async () => {
  const topic = 'dev.supersaiyan.hermesneo'
  const s = await startWithApns({ topics: [TOPIC, topic], exactIdLockScreenAnswers: true, neoOnlyRequests: true })
  try {
    const prefs = { approvals: true, notifications: true }
    const other = await pairIos(s.port)
    const otherToken = hexToken()
    const otherStart = hexToken()
    const otherRegistration = await post(s.port, '/bff/push/apns/register', other.bearer,
      { prefs, deviceToken: otherToken, pushToStartTokens: { requests: otherStart } })
    assert.equal(otherRegistration.status, 200, otherRegistration.text)
    const neo = await pairIos(s.port)
    const neoToken = hexToken()
    const neoStart = hexToken()
    const neoRegistration = await post(s.port, '/bff/push/apns/register', neo.bearer,
      { topic, prefs, deviceToken: neoToken, pushToStartTokens: { requests: neoStart } })
    assert.equal(neoRegistration.status, 200, neoRegistration.text)

    const opened = await intake(s, { type: 'request.opened', requestId: 'neo-only-1', kind: 'approval', approvalKind: 'command', command: 'rm -rf /tmp/x', choices: ['once', 'deny'], profile: 'hermesbot', prompt: 'Run it?' })
    assert.equal(opened.status, 200, opened.text)
    const tokens = s.fake.seen.map((sent) => sent.token)
    assert.ok(tokens.includes(neoStart) || tokens.includes(neoToken), 'the Neo app gets the card')
    assert.ok(!tokens.includes(otherToken), 'the other app gets no notice')
    assert.ok(!tokens.includes(otherStart), 'the other app gets no activity')
    assert.ok(s.fake.seen.every((sent) => sent.headers['apns-topic'].startsWith(topic)), 'every push leaves on the Neo topic')
  } finally {
    await s.close()
  }
})

test('neo-only requests: registrations without a topic use the configured Neo topic for alerts and activities', async () => {
  const topic = 'dev.supersaiyan.hermesneo'
  const s = await startWithApns({ topic, topics: [topic, TOPIC], exactIdLockScreenAnswers: true, neoOnlyRequests: true })
  try {
    const alertToken = hexToken()
    const startToken = hexToken()
    const prefs = { approvals: true, notifications: false }
    for (const registration of [
      { deviceToken: alertToken, prefs },
      { pushToStartTokens: { requests: startToken }, prefs },
      { topic: TOPIC, deviceToken: hexToken(), pushToStartTokens: { requests: hexToken() }, prefs: { ...prefs, notifications: true } },
    ]) {
      const device = await pairIos(s.port)
      const result = await post(s.port, '/bff/push/apns/register', device.bearer, registration)
      assert.equal(result.status, 200, result.text)
    }

    const opened = await intake(s, {
      type: 'request.opened', requestId: 'neo-default', kind: 'approval', approvalKind: 'command',
      command: 'printf hello', choices: ['once', 'deny'], profile: 'hermesbot', sessionId: 'session-1', executionGeneration: 0,
    })
    assert.equal(opened.status, 200, opened.text)
    assert.equal(s.fake.seen.length, 2)
    const alert = s.fake.seen.find((sent) => sent.token === alertToken)
    assert.equal(alert.headers['apns-topic'], topic)
    assert.equal(alert.body.aps.category, 'hermes.request.approval')
    assert.equal(alert.body.needsApp, false)
    const start = s.fake.seen.find((sent) => sent.token === startToken)
    assert.equal(start.headers['apns-topic'], `${topic}.push-type.liveactivity`)
    assert.equal(start.body.aps.event, 'start')
    assert.equal(start.body.aps['content-state'].needsApp, false)
  } finally {
    await s.close()
  }
})
