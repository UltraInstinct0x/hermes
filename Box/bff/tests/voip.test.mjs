/**
 * S27 slice 1 (A2): the VoIP push and the ring path on a real BFF, with a FAKE APNs HTTP/2 server and a FAKE
 * call hub on loopback (plus one run against the real hub process with a fake brain). Off by default; VoIP
 * push type, topic `<bundle>.voip`, priority 10, expiration at the ring's end, collapse id = call id; register
 * and delete with a device credential; 410 and BadDeviceToken delete the token; status says only
 * `voip: true|false`; the hub call exists BEFORE any push and no push goes out without one; no token, secret,
 * opener or reason in a log line, an audit record or the payload.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'

import { createApnsClient, topicFor } from '../apns-client.mjs'
import { resolveApns } from '../apns-push.mjs'
import { TEST_RING_CONTEXT, TEST_RING_OPENER, VOIP_REGISTER_PATH, TEST_RING_PATH, resolveCallOwner, ringPayload } from '../call-owner.mjs'
import { request } from './helpers.mjs'
import { jsonHeaders, ownerHeaders, startBff } from './s07-harness.mjs'
import { KEY_ID, TEAM_ID, TOPIC, createFakeApns, hexToken, makeKeyFile } from './apns-harness.mjs'
import { createHubServer, loadConfig as loadHubConfig } from '../../call/box/call-hub/server.mjs'

const HUB_SECRET = 'h'.repeat(48)
const CALL_ID = '00000000-0000-4000-8000-0000000000aa'

/** A fake call hub: `answer(body, url)` decides `{ status, body }` for an authenticated request. */
function createFakeHub({ answer = () => ({ status: 200, body: { ok: true, call_id: CALL_ID, expires_at: Date.now() + 90_000 } }) } = {}) {
  const seen = []
  const server = http.createServer((req, res) => {
    const chunks = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', () => {
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8') || 'null')
      seen.push({ url: req.url, method: req.method, secret: req.headers['x-hermes-hub-secret'], body, at: process.hrtime.bigint() })
      const out = req.headers['x-hermes-hub-secret'] === HUB_SECRET ? answer(body, req.url) : { status: 403, body: { ok: false, code: 'unauthorized' } }
      res.writeHead(out.status, { 'content-type': 'application/json' })
      res.end(JSON.stringify(out.body))
    })
  })
  return {
    seen,
    async listen() {
      await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
      return server.address().port
    },
    close: () => new Promise((resolve) => server.close(() => resolve())),
  }
}

async function pairIos(port, label = 'My iPhone') {
  const create = await request(port, '/bff/pair/create', { method: 'POST', headers: ownerHeaders })
  const token = JSON.parse(create.text).url.split('#')[1]
  const redeem = await request(port, '/bff/pair/redeem', { method: 'POST', headers: jsonHeaders, body: JSON.stringify({ token, deviceLabel: label, client: 'ios' }) })
  const body = JSON.parse(redeem.text)
  return { handle: body.device.id, bearer: { authorization: `Bearer ${body.deviceToken}`, connection: 'close', ...jsonHeaders } }
}

/** A BFF with APNs (fake Apple), the call-owner switch and the hub route pointed at `hubPort`. */
async function startRingBff({ respond, hub, hubPort, callOwner = { enabled: true, defaultBotKey: 'oracle::hermesbot' }, apnsOn = true, topics, extra = {} } = {}) {
  const key = makeKeyFile()
  const fake = createFakeApns({ respond })
  const authority = await fake.listen()
  const fakeHub = hub ?? (hubPort === undefined ? createFakeHub() : null)
  const port = hubPort ?? (await fakeHub.listen())
  const started = await startBff({
    apns: apnsOn ? { enabled: true, keyFile: key.file, keyId: KEY_ID, teamId: TEAM_ID, topic: TOPIC, ...(topics ? { topics } : {}), environment: 'sandbox', intakeSecretFile: path.join(key.dir, 'intake-secret') } : { enabled: false },
    apnsAuthorityFor: () => authority,
    callHub: { enabled: true, host: '127.0.0.1', port, gatewayId: 'oracle', secret: HUB_SECRET, secretFile: '/nonexistent' },
    callOwner,
    ...extra,
  })
  return {
    ...started,
    fake,
    hub: fakeHub,
    key,
    async close() {
      await started.bff.close()
      await fake.close()
      await fakeHub?.close()
    },
  }
}

const post = (port, p, headers, body) => request(port, p, { method: 'POST', headers, body: JSON.stringify(body ?? {}) })
const del = (port, p, headers) => request(port, p, { method: 'DELETE', headers })
const status = async (s, device) => JSON.parse((await request(s.port, '/bff/push/apns/status', { headers: device.bearer })).text)
const waitFor = async (check) => {
  for (let i = 0; i < 400 && !check(); i += 1) await new Promise((resolve) => setTimeout(resolve, 10))
}

test('off by default: without BFF_CALL_OWNER (or without APNs) every route is 404, status has no voip field, nothing is written', async () => {
  for (const variant of [{ callOwner: { enabled: false } }, { apnsOn: false }]) {
    const s = await startRingBff(variant)
    try {
      const device = await pairIos(s.port)
      assert.equal((await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token: hexToken() })).status, 404)
      assert.equal((await del(s.port, VOIP_REGISTER_PATH, device.bearer)).status, 404)
      assert.equal((await post(s.port, TEST_RING_PATH, device.bearer, {})).status, 404)
      if (variant.apnsOn !== false) assert.equal('voip' in (await status(s, device)), false)
      assert.equal(fs.existsSync(path.join(s.stateDir, 'apns.json')), false)
      assert.equal(s.hub.seen.length, 0)
      assert.equal(s.fake.seen.length, 0)
    } finally {
      await s.close()
    }
  }
})

test('resolveCallOwner: on only with an explicit on value; the default bot follows the hub gateway; a bad bot key is calm', () => {
  const logs = []
  assert.equal(resolveCallOwner({}).enabled, false)
  assert.equal(resolveCallOwner({ BFF_CALL_OWNER: 'off' }).enabled, false)
  assert.deepEqual(resolveCallOwner({ BFF_CALL_OWNER: 'on' }, { hubGatewayId: 'oracle' }), { enabled: true, defaultBotKey: 'oracle::hermesbot' })
  assert.equal(resolveCallOwner({ BFF_CALL_OWNER: 'TRUE', BFF_CALL_OWNER_BOT: 'mac::goku' }).defaultBotKey, 'mac::goku')
  assert.equal(resolveCallOwner({ BFF_CALL_OWNER: '1', BFF_CALL_OWNER_BOT: 'no key' }, { log: (l) => logs.push(l), hubGatewayId: 'g1' }).defaultBotKey, 'g1::hermesbot')
  assert.equal(logs.length, 1)
})

test('the APNs client sends voip with topic <bundle>.voip, priority 10, the expiration and the collapse id; 5 KB payloads pass', async () => {
  const key = makeKeyFile()
  const fake = createFakeApns()
  const authority = await fake.listen()
  const client = createApnsClient({ keyFile: key.file, keyId: KEY_ID, teamId: TEAM_ID, topic: TOPIC, authorityFor: () => authority })
  try {
    const payload = ringPayload({ callId: CALL_ID, botKey: 'oracle::hermesbot', urgency: 'urgent', expiresAtMs: 1_800_000_000_500 })
    const result = await client.send({ token: hexToken(), pushType: 'voip', payload, expiration: 1_800_000_001, collapseId: CALL_ID })
    assert.equal(result.ok, true)
    const h = fake.seen[0].headers
    assert.deepEqual([h['apns-push-type'], h['apns-topic'], h['apns-priority'], h['apns-expiration'], h['apns-collapse-id']], ['voip', `${TOPIC}.voip`, '10', '1800000001', CALL_ID])
    assert.equal(topicFor('dev.supersaiyan.hermesbot', 'voip'), 'dev.supersaiyan.hermesbot.voip')
    assert.equal((await client.send({ token: hexToken(), pushType: 'voip', payload: { pad: 'x'.repeat(4500) } })).ok, true, 'VoIP allows up to 5 KB')
    assert.equal((await client.send({ token: hexToken(), pushType: 'voip', payload: { pad: 'x'.repeat(5200) } })).reason, 'PayloadTooLarge')
    assert.equal((await client.send({ token: hexToken(), pushType: 'alert', payload: { pad: 'x'.repeat(4500) } })).reason, 'PayloadTooLarge', 'alerts keep 4 KB')
  } finally {
    client.close()
    await fake.close()
  }
})

test('ringPayload: ids and display facts only, expires_at in seconds, the bot name made from the key (the primary bot is Hermes Bot)', () => {
  assert.deepEqual(ringPayload({ callId: CALL_ID, botKey: 'oracle::hermesbot', urgency: 'checkin', expiresAtMs: 1_800_000_000_001 }), {
    hermes: { v: 1, kind: 'ring', call_id: CALL_ID, bot_key: 'oracle::hermesbot', bot_name: 'Hermes Bot', urgency: 'checkin', expires_at: 1_800_000_001 },
  })
})

test('auth and register: no credential or the desktop identity alone is 403; bad tokens 400; register, status voip:true, delete, status voip:false; 0600', async () => {
  const s = await startRingBff()
  try {
    assert.equal((await post(s.port, VOIP_REGISTER_PATH, jsonHeaders, { token: hexToken() })).status, 403)
    assert.equal((await post(s.port, VOIP_REGISTER_PATH, { ...ownerHeaders, ...jsonHeaders }, { token: hexToken() })).status, 403)
    assert.equal((await post(s.port, TEST_RING_PATH, { ...ownerHeaders, ...jsonHeaders }, {})).status, 403)
    const device = await pairIos(s.port)
    assert.equal((await status(s, device)).voip, false)
    assert.equal((await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token: 'nothex' })).status, 400)
    assert.equal((await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token: hexToken(), environment: 'staging' })).status, 400)
    assert.equal((await post(s.port, VOIP_REGISTER_PATH, device.bearer, {})).status, 400)

    const token = hexToken()
    assert.equal((await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token, environment: 'production' })).status, 200)
    const st = await status(s, device)
    assert.equal(st.voip, true)
    assert.ok(!JSON.stringify(st).includes(token), 'status never returns the token')
    assert.equal(s.bff.apns.registry.voipOf(device.handle).environment, 'production')
    assert.equal(fs.statSync(path.join(s.stateDir, 'apns.json')).mode & 0o777, 0o600)

    const removed = await del(s.port, VOIP_REGISTER_PATH, device.bearer)
    assert.deepEqual([removed.status, JSON.parse(removed.text).removed], [200, 1])
    assert.equal((await status(s, device)).voip, false)
    assert.equal(fs.readFileSync(path.join(s.stateDir, 'apns.json'), 'utf8').includes(token), false)
    const everything = [...s.logs, fs.readFileSync(path.join(s.stateDir, 'audit.log'), 'utf8')].join('\n')
    assert.ok(!everything.includes(token), 'the token leaked into a log or the audit')
  } finally {
    await s.close()
  }
})

test('the register window: a 61st registration inside a minute is 429', async () => {
  const s = await startRingBff()
  try {
    const device = await pairIos(s.port)
    for (let i = 0; i < 60; i += 1) assert.equal((await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token: hexToken() })).status, 200)
    assert.equal((await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token: hexToken() })).status, 429)
  } finally {
    await s.close()
  }
})

test('revoking a device deletes its VoIP token', async () => {
  const s = await startRingBff()
  try {
    const device = await pairIos(s.port)
    await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token: hexToken() })
    assert.ok(s.bff.apns.registry.voipOf(device.handle))
    await request(s.port, `/bff/devices/${device.handle}`, { method: 'DELETE', headers: ownerHeaders })
    assert.equal(s.bff.apns.registry.voipOf(device.handle), null)
  } finally {
    await s.close()
  }
})

test('test ring: the hub call is created FIRST, then one VoIP push to this device carrying its call id, no reason text, expiring with the ring', async () => {
  const expiresAt = Date.now() + 90_000
  const hub = createFakeHub({ answer: () => ({ status: 200, body: { ok: true, call_id: CALL_ID, expires_at: expiresAt } }) })
  const s = await startRingBff({ hub })
  try {
    const device = await pairIos(s.port)
    const other = await pairIos(s.port, 'iPad')
    const token = hexToken()
    await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token, environment: 'sandbox' })
    await post(s.port, VOIP_REGISTER_PATH, other.bearer, { token: hexToken() })
    const res = await post(s.port, TEST_RING_PATH, device.bearer, {})
    assert.equal(res.status, 200, res.text)
    assert.deepEqual(JSON.parse(res.text), { ok: true, outcome: 'ringing', call_id: CALL_ID, expires_at: expiresAt, sent: 1 })

    assert.equal(hub.seen.length, 1)
    assert.deepEqual(hub.seen[0].body, { bot_key: 'oracle::hermesbot', opener: TEST_RING_OPENER, reason_context: TEST_RING_CONTEXT })
    assert.equal(hub.seen[0].secret, HUB_SECRET)
    assert.equal(s.fake.seen.length, 1, 'only the device that asked rings')
    const push = s.fake.seen[0]
    assert.equal(push.token, token)
    assert.deepEqual([push.headers['apns-push-type'], push.headers['apns-topic'], push.headers['apns-priority']], ['voip', `${TOPIC}.voip`, '10'])
    assert.equal(push.headers['apns-expiration'], String(Math.ceil(expiresAt / 1000)))
    assert.equal(push.headers['apns-collapse-id'], CALL_ID)
    assert.deepEqual(push.body, ringPayload({ callId: CALL_ID, botKey: 'oracle::hermesbot', urgency: 'checkin', expiresAtMs: expiresAt }))
    const wire = JSON.stringify(push.body)
    assert.ok(!wire.includes(TEST_RING_OPENER) && !wire.includes(TEST_RING_CONTEXT), 'no reason or opener in the push')

    const audit = fs.readFileSync(path.join(s.stateDir, 'audit.log'), 'utf8')
    const line = audit.split('\n').filter(Boolean).map((l) => JSON.parse(l)).find((r) => r.event === 'call_owner.test_ring')
    assert.deepEqual(line.detail, { call6: CALL_ID.slice(0, 6), outcome: 'ringing', sent: 1 })
    const everything = [...s.logs, audit].join('\n')
    for (const secret of [token, HUB_SECRET, TEST_RING_OPENER, TEST_RING_CONTEXT]) assert.ok(!everything.includes(secret), 'leaked into a log or the audit')
  } finally {
    await s.close()
  }
})

test('test ring ends the same bot’s existing call and retries until the hub accepts a fresh ring', async () => {
  let attempts = 0
  const hub = createFakeHub({ answer: (_body, url) => {
    if (url === '/call/internal/end') return { status: 200, body: { ok: true, call_id: CALL_ID } }
    if (++attempts <= 2) return { status: 409, body: { ok: false, code: 'call_exists' } }
    return { status: 200, body: { ok: true, call_id: CALL_ID, expires_at: Date.now() + 90_000 } }
  } })
  const s = await startRingBff({ hub })
  try {
    const device = await pairIos(s.port)
    const token = hexToken()
    await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token })
    const res = await post(s.port, TEST_RING_PATH, device.bearer, {})
    assert.equal(res.status, 200, res.text)
    assert.equal(JSON.parse(res.text).outcome, 'ringing')
    assert.deepEqual(hub.seen.map(({ url }) => url), [
      '/call/internal/ring', '/call/internal/end', '/call/internal/ring', '/call/internal/ring',
    ])
    assert.deepEqual(hub.seen[1].body, { bot_key: 'oracle::hermesbot' })
    assert.deepEqual(hub.seen[2].body, hub.seen[0].body)
    assert.deepEqual(hub.seen[3].body, hub.seen[0].body)
    assert.deepEqual(s.fake.seen.map((push) => push.token), [token])
  } finally {
    await s.close()
  }
})

test('no hub call, no push: call_exists is busy, a hub failure or a dead hub is failed, and nothing reaches Apple', async () => {
  let answer = { status: 409, body: { ok: false, code: 'call_exists' } }
  const hub = createFakeHub({ answer: () => answer })
  const s = await startRingBff({ hub })
  try {
    const device = await pairIos(s.port)
    await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token: hexToken() })
    assert.deepEqual(JSON.parse((await post(s.port, TEST_RING_PATH, device.bearer, {})).text), { ok: false, outcome: 'busy' })
    assert.equal(hub.seen.filter(({ url }) => url === '/call/internal/ring').length, 7)
    assert.equal(hub.seen.filter(({ url }) => url === '/call/internal/end').length, 1)
    answer = { status: 503, body: { ok: false, code: 'unavailable' } }
    assert.deepEqual(JSON.parse((await post(s.port, TEST_RING_PATH, device.bearer, {})).text), { ok: false, outcome: 'failed' })
    answer = { status: 200, body: { ok: true } }
    assert.equal(JSON.parse((await post(s.port, TEST_RING_PATH, device.bearer, {})).text).outcome, 'failed', 'a malformed hub answer is not a ring')
    await hub.close()
    assert.equal(JSON.parse((await post(s.port, TEST_RING_PATH, device.bearer, {})).text).outcome, 'failed')
    assert.equal(s.fake.seen.length, 0)
    assert.equal(hub.seen.filter(({ url }) => url === '/call/internal/end').length, 1)
  } finally {
    await s.close()
  }
})

test('test ring guards: no VoIP token is 400 with no hub call; a seventh try in an hour is 429; no hub route is 404', async () => {
  const s = await startRingBff()
  try {
    const device = await pairIos(s.port)
    assert.equal((await post(s.port, TEST_RING_PATH, device.bearer, {})).status, 400)
    assert.equal(s.hub.seen.length, 0, 'nothing rings without a phone to ring')
    await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token: hexToken() })
    for (let i = 0; i < 5; i += 1) assert.equal((await post(s.port, TEST_RING_PATH, device.bearer, {})).status, 200)
    assert.equal((await post(s.port, TEST_RING_PATH, device.bearer, {})).status, 429)
    assert.equal((await request(s.port, TEST_RING_PATH, { headers: device.bearer })).status, 405)
  } finally {
    await s.close()
  }
  const key = makeKeyFile()
  const noHub = await startBff({
    apns: { enabled: true, keyFile: key.file, keyId: KEY_ID, teamId: TEAM_ID, topic: TOPIC, environment: 'sandbox', intakeSecretFile: path.join(key.dir, 'intake-secret') },
    callOwner: { enabled: true, defaultBotKey: 'oracle::hermesbot' },
  })
  try {
    const device = await pairIos(noHub.port)
    assert.equal((await post(noHub.port, VOIP_REGISTER_PATH, device.bearer, { token: hexToken() })).status, 200, 'registration works without the hub')
    assert.equal((await post(noHub.port, TEST_RING_PATH, device.bearer, {})).status, 404)
  } finally {
    await noHub.bff.close()
  }
})

test('410 and BadDeviceToken delete the VoIP token; another failure keeps it', async () => {
  let reply = { status: 410, reason: 'Unregistered' }
  const s = await startRingBff({ respond: () => reply })
  try {
    const device = await pairIos(s.port)
    await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token: hexToken() })
    const res = JSON.parse((await post(s.port, TEST_RING_PATH, device.bearer, {})).text)
    assert.deepEqual([res.outcome, res.sent], ['ringing', 0], 'the hub call exists even though Apple refused')
    assert.equal(s.bff.apns.registry.voipOf(device.handle), null)
    assert.equal((await status(s, device)).voip, false)

    reply = { status: 400, reason: 'BadDeviceToken' }
    await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token: hexToken() })
    await post(s.port, TEST_RING_PATH, device.bearer, {})
    assert.equal(s.bff.apns.registry.voipOf(device.handle), null)

    reply = { status: 429, reason: 'TooManyRequests' }
    await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token: hexToken() })
    await post(s.port, TEST_RING_PATH, device.bearer, {})
    assert.ok(s.bff.apns.registry.voipOf(device.handle))
  } finally {
    await s.close()
  }
})

// --- a second app of the same team (Hermes Neo) registers with its own bundle id as `topic` ---

const SECOND_APP = 'dev.example.hermesneo'

test('resolveApns: BFF_APNS_TOPIC is always allowed and first; BFF_APNS_TOPICS adds bundle ids; a bad value is ignored with an error', () => {
  const logs = []
  const base = { BFF_APNS_KEY_FILE: '/k.p8', BFF_APNS_KEY_ID: KEY_ID, BFF_APNS_TEAM_ID: TEAM_ID, BFF_APNS_TOPIC: TOPIC }
  assert.deepEqual(resolveApns(base, { stateDir: '/tmp' }).topics, [TOPIC])
  const cfg = resolveApns({ ...base, BFF_APNS_TOPICS: ` ${SECOND_APP}, ${TOPIC},bad topic!` }, { stateDir: '/tmp', log: (m) => logs.push(m) })
  assert.deepEqual(cfg.topics, [TOPIC, SECOND_APP])
  assert.equal(cfg.topic, TOPIC, 'the default stays the default')
  assert.ok(logs.some((m) => /BFF_APNS_TOPICS/.test(m)))
})

test('a second app registers with its allowlisted topic: the token keeps it and its ring goes to <topic>.voip; the default app still gets the default topic', async () => {
  const s = await startRingBff({ topics: [TOPIC, SECOND_APP] })
  try {
    const neo = await pairIos(s.port, 'Neo')
    const reg = await post(s.port, VOIP_REGISTER_PATH, neo.bearer, { token: hexToken(), environment: 'sandbox', topic: SECOND_APP })
    assert.equal(reg.status, 200, reg.text)
    assert.equal(s.bff.apns.registry.voipOf(neo.handle).topic, SECOND_APP, 'the record keeps the topic it was sent')
    await post(s.port, TEST_RING_PATH, neo.bearer, {})
    assert.equal(s.fake.seen.at(-1).headers['apns-topic'], `${SECOND_APP}.voip`)

    const old = await pairIos(s.port, 'Old app')
    await post(s.port, VOIP_REGISTER_PATH, old.bearer, { token: hexToken() })
    assert.equal(s.bff.apns.registry.voipOf(old.handle).topic, undefined, 'no topic sent, none stored')
    await post(s.port, TEST_RING_PATH, old.bearer, {})
    assert.equal(s.fake.seen.at(-1).headers['apns-topic'], `${TOPIC}.voip`)
  } finally {
    await s.close()
  }
})

test('Hermes Neo end to end: pair by gateway login, register its VoIP token with its topic, Test ring goes to <topic>.voip', async () => {
  const gatewayLoginFetch = async (_url, init) => ({ status: init.headers['X-Hermes-Session-Token'] === 'gw-login-ok-0123456789' ? 200 : 401 })
  const s = await startRingBff({ topics: [TOPIC, SECOND_APP], extra: { gatewayLoginFetch } })
  try {
    const paired = await post(s.port, '/bff/pair/gateway', { ...jsonHeaders, 'x-hermes-session-token': 'gw-login-ok-0123456789' }, { deviceLabel: 'HermesNeo', client: 'ios' })
    assert.equal(paired.status, 200, paired.text)
    const bearer = { authorization: `Bearer ${JSON.parse(paired.text).deviceToken}`, connection: 'close', ...jsonHeaders }
    assert.equal((await post(s.port, VOIP_REGISTER_PATH, bearer, { token: hexToken(), environment: 'sandbox', topic: SECOND_APP })).status, 200)
    const ring = await post(s.port, TEST_RING_PATH, bearer, {})
    assert.equal(ring.status, 200, ring.text)
    assert.equal(s.fake.seen.at(-1).headers['apns-topic'], `${SECOND_APP}.voip`)
  } finally {
    await s.close()
  }
})

test('a topic outside the allowlist is 400 and stores nothing (a ring under the wrong topic would make Apple drop the token)', async () => {
  const s = await startRingBff()
  try {
    const device = await pairIos(s.port)
    const res = await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token: hexToken(), topic: SECOND_APP })
    assert.equal(res.status, 400)
    assert.equal(s.bff.apns.registry.voipOf(device.handle), null)
    assert.deepEqual(s.bff.apns.registry.registerVoip(device.handle, { token: hexToken(), topic: SECOND_APP }), { ok: false, reason: 'topic_not_allowed' })
  } finally {
    await s.close()
  }
})

test('end to end with the real hub process: the BFF rings, the hub holds an ownerless ring call, and the push names it', async () => {
  const config = { ...loadHubConfig({ HERMES_HOME: fs.mkdtempSync(path.join(os.tmpdir(), 'hub-e2e-')), HERMES_BOT_VOICE_AGENTS: '' }), port: 0, gatewayId: 'oracle', voiceAgents: { 'oracle::hermesbot': 'hermesvoice' }, greeting: false }
  const opened = []
  const hubApp = createHubServer({
    config,
    secret: HUB_SECRET,
    log: () => {},
    connectAudio: () => Promise.reject(new Error('no audio in this test')),
    brainFactory: ({ opener, identity }) => {
      opened.push({ opener, identity })
      return { open: async () => ({ ok: true }), end() {}, greet: async () => false, handleEvent: () => false, onClarifyRequest: () => false, gatewayLost() {}, setBusy() {} }
    },
  })
  const addr = await hubApp.listen(0)
  const s = await startRingBff({ hubPort: addr.port })
  try {
    const device = await pairIos(s.port)
    await post(s.port, VOIP_REGISTER_PATH, device.bearer, { token: hexToken() })
    const res = JSON.parse((await post(s.port, TEST_RING_PATH, device.bearer, {})).text)
    assert.equal(res.outcome, 'ringing')
    const live = hubApp.hub.summaries()
    assert.equal(live.length, 1)
    assert.deepEqual([live[0].call_id, live[0].origin, live[0].owner_client_id, live[0].state], [res.call_id, 'ring', null, 'active'])
    assert.deepEqual(opened, [{ opener: TEST_RING_OPENER, identity: `You called the owner yourself; this call was not started by them. Why you called: ${TEST_RING_CONTEXT}` }])
    await waitFor(() => s.fake.seen.length > 0)
    assert.equal(s.fake.seen[0].body.hermes.call_id, res.call_id)

    const again = JSON.parse((await post(s.port, TEST_RING_PATH, device.bearer, {})).text)
    assert.equal(again.outcome, 'ringing', 'the owner can replace the unanswered ring')
    assert.notEqual(again.call_id, res.call_id)
    assert.deepEqual(hubApp.hub.summaries().map((call) => call.call_id), [again.call_id])
    assert.deepEqual(s.fake.seen.map((push) => push.body.hermes.call_id), [res.call_id, again.call_id])
  } finally {
    await s.close()
    await hubApp.close()
  }
})
