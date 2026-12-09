import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { createApnsClient } from '../apns-client.mjs'
import { resolveApns } from '../apns-push.mjs'
import { createSealedPushRelay, directLocal, resolveSealedPushRelay } from '../sealed-push-relay.mjs'
import { request } from './helpers.mjs'
import { jsonHeaders, ownerHeaders, startBff } from './s07-harness.mjs'
import { KEY_ID, TEAM_ID, TOPIC, createFakeApns, makeKeyFile } from './apns-harness.mjs'

const NEO = 'dev.example.hermesneo'
const TOKEN = 'ab'.repeat(32)
const SEALED = { v: 1, epk: Buffer.alloc(32).toString('base64'), box: Buffer.alloc(40).toString('base64') }
const ALERT = { token: TOKEN, environment: 'development', topic: NEO, push_type: 'alert', priority: 10,
  expiration: 1_800_000_000, collapse_id: 'req-1', payload: { hermes: SEALED,
    aps: { alert: { title: 'Hermes needs your OK', body: 'Open Hermes to see it.' }, 'mutable-content': 1,
      category: 'APPROVAL', 'interruption-level': 'time-sensitive', sound: 'default' } } }
const WITHDRAW = { ...ALERT, environment: 'production', push_type: 'background', priority: 5,
  payload: { aps: { 'content-available': 1 }, hermes: SEALED } }
const LIVE = { ...ALERT, topic: NEO + '.push-type.liveactivity', push_type: 'liveactivity',
  payload: { aps: { timestamp: 1, event: 'update', 'content-state': { phase: 'needsYou', sealed: SEALED } } } }
const BADGE = { ...ALERT, priority: 5, payload: { aps: { badge: 3 } } }
const INSTALL = '/v1/installations'
const PUSH = '/v1/push'
const post = (port, route, body, headers = {}) => request(port, route, {
  method: 'POST', body: JSON.stringify(body), headers: { ...jsonHeaders, ...headers },
})
const register = async (port) => {
  const response = await post(port, INSTALL, { client: 'hermes-app-push/1.0', name: 'Test' })
  assert.equal(response.status, 201)
  return JSON.parse(response.text)
}
const headersFor = ({ installation_id, secret }) => ({
  'x-hermes-installation': installation_id, authorization: 'Bearer ' + secret,
})
const clear = (p) => fs.rmSync(p, { force: true, recursive: true })

test('the literal loopback Host may omit the default HTTP port only', () => {
  const check = (localPort, host) => directLocal({ headers: { host }, socket: { remoteAddress: '127.0.0.1', localPort } })
  assert.equal(check(80, '127.0.0.1'), true)
  assert.equal(check(80, '127.0.0.1:80'), true)
  assert.equal(check(8793, '127.0.0.1'), false)
  assert.equal(check(80, 'localhost'), false)
})

test('relay lifecycle: opt-in, dedicated direct loopback listener and fork APNs wire format', async (t) => {
  assert.equal(resolveSealedPushRelay({}), null)
  assert.equal(resolveSealedPushRelay({ BFF_SEALED_PUSH_PORT: '65536' }), null)
  assert.deepEqual(resolveSealedPushRelay({ BFF_SEALED_PUSH_PORT: '8793' }), { port: 8793 })
  const off = await startBff({ sealedPush: { port: 0 } })
  t.after(async () => { await off.bff.close(); clear(off.home) })
  assert.equal(off.bff.sealedPushRelay, undefined)
  const { file, dir } = makeKeyFile()
  const fake = createFakeApns({ respond: ({ token }) => token === TOKEN ? { apnsId: 'fake-id' } : { status: 410, reason: 'Unregistered' } })
  const authority = await fake.listen()
  const routed = []
  const authorityFor = (env) => { routed.push(env); return authority }
  const apns = resolveApns({ BFF_APNS_KEY_FILE: file, BFF_APNS_KEY_ID: KEY_ID, BFF_APNS_TEAM_ID: TEAM_ID,
    BFF_APNS_TOPIC: TOPIC, BFF_APNS_TOPICS: [NEO, LIVE.topic, NEO + '.voip'].join(','),
    BFF_APNS_INTAKE_SECRET_FILE: path.join(dir, 'intake') })
  const on = await startBff({ sealedPush: { port: 0 }, apnsAuthorityFor: authorityFor, apns })
  const legacy = createApnsClient({ keyFile: file, keyId: KEY_ID, teamId: TEAM_ID, topic: TOPIC, authorityFor })
  t.after(async () => {
    legacy.close()
    await on.bff.close()
    await fake.close()
    clear(dir)
    clear(on.home)
  })
  const { address, port } = on.bff.sealedPushRelay.address
  assert.equal(address, '127.0.0.1')
  assert.notEqual(port, on.port)
  assert.equal((await request(port, '/health')).status, 200)
  assert.notEqual((await post(on.port, INSTALL, {}, ownerHeaders)).status, 201)
  for (const headers of [ownerHeaders, { host: 'example.com' }, { origin: 'http://127.0.0.1' }, { 'x-forwarded-for': '127.0.0.1' }])
    assert.equal((await post(port, INSTALL, {}, headers)).status, 403)
  assert.equal(fs.existsSync(path.join(on.stateDir, 'sealed-push-installations.json')), false)
  const headers = headersFor(await register(port))
  for (const push of [ALERT, WITHDRAW, BADGE]) {
    const result = await post(port, PUSH, push, headers)
    assert.equal(result.status, 200)
    assert.deepEqual(JSON.parse(result.text), { status: 200, apns_id: 'fake-id' })
  }
  const refused = await post(port, PUSH, { ...ALERT, token: 'cd'.repeat(160) }, headers)
  assert.equal(refused.status, 200)
  assert.deepEqual(JSON.parse(refused.text), { status: 410, reason: 'Unregistered' })
  for (const topic of ['dev.other.app', LIVE.topic, NEO + '.voip'])
    assert.equal((await post(port, PUSH, { ...ALERT, topic }, headers)).status, 400)
  for (const pushType of ['alert', 'liveactivity', 'voip']) await legacy.send({ token: TOKEN, pushType, payload: {} })
  assert.deepEqual(routed, ['sandbox', 'production', 'sandbox', 'sandbox', 'production', 'production', 'production'])
  assert.deepEqual(fake.seen.map((r) => r.headers['apns-topic']),
    [NEO, NEO, NEO, NEO, TOPIC, TOPIC + '.push-type.liveactivity', TOPIC + '.voip'])
  assert.equal(fake.seen[0].headers['apns-expiration'], '1800000000')
  assert.equal(fake.seen[0].headers['apns-collapse-id'], 'req-1')
  assert.deepEqual(fake.seen.slice(0, 3).map((r) => r.body), [ALERT, WITHDRAW, BADGE].map((r) => r.payload))
})

test('relay lifecycle: persisted hashes authenticate after restart; rate limits isolate installations', async (t) => {
  const stateDir = fs.mkdtempSync(path.join(os.tmpdir(), 'bff-relay-'))
  let relay
  t.after(async () => { await relay?.close(); clear(stateDir) })
  let timestamp = 0
  let delivered = 0
  const start = async () => {
    relay = createSealedPushRelay({ topics: [NEO], stateDir, now: () => timestamp,
      send: async () => { delivered++; return { status: 200 } } })
    return (await relay.listen(0)).port
  }
  let port = await start()
  const first = await register(port)
  const second = await register(port)
  const file = path.join(stateDir, 'sealed-push-installations.json')
  const persisted = fs.readFileSync(file, 'utf8')
  assert.equal(fs.statSync(file).mode & 0o777, 0o600)
  assert.equal(JSON.parse(persisted)[first.installation_id], createHash('sha256').update(first.secret).digest('hex'))
  assert.equal(persisted.includes(first.secret), false)
  for (let i = 2; i < 20; i++) await register(port)
  assert.equal((await post(port, INSTALL, {})).status, 429)
  await relay.close()
  port = await start()
  assert.equal((await post(port, PUSH, ALERT)).status, 401)
  assert.equal((await post(port, PUSH, ALERT, headersFor({ ...first, secret: second.secret }))).status, 401)
  const send = (install) => post(port, PUSH, ALERT, headersFor(install))
  for (let i = 0; i < 120; i++) assert.equal((await send(first)).status, 200)
  const limited = await send(first)
  assert.equal(limited.status, 429)
  assert.equal(limited.headers['retry-after'], '60')
  assert.equal((await send(second)).status, 200)
  timestamp += 60_000
  assert.equal((await send(first)).status, 200)
  assert.equal(delivered, 122)
  // Spread one installation's remaining daily budget across separate minute windows.
  for (let left = 5000 - 121; left > 0; left -= 120) {
    timestamp += 60_000
    const batch = await Promise.all(Array.from({ length: Math.min(left, 120) }, () => send(first)))
    assert.ok(batch.every(({ status }) => status === 200))
  }
  const dailyLimited = await send(first)
  assert.equal(dailyLimited.status, 429)
  assert.deepEqual(JSON.parse(dailyLimited.text), { error: 'rate limit (day)' })
  assert.equal((await send(second)).status, 200)
  timestamp = 86_400_000
  assert.equal((await send(first)).status, 200)
  await relay.close()
  fs.writeFileSync(file, JSON.stringify({ [second.installation_id]: JSON.parse(persisted)[second.installation_id] }))
  port = await start()
  assert.equal((await send(first)).status, 401)
  assert.equal((await send(second)).status, 200)
})

test('fork payloads: malformed types, private fields and oversize bodies never reach APNs', async (t) => {
  const stateDir = fs.mkdtempSync(path.join(os.tmpdir(), 'bff-relay-'))
  let sent = 0
  const relay = createSealedPushRelay({ topics: [NEO], stateDir, send: async () => { sent++; return { status: 0 } } })
  t.after(async () => { await relay.close(); clear(stateDir) })
  const { port } = await relay.listen(0)
  const headers = headersFor(await register(port))
  const bad = [
    { ...ALERT, topic: TOPIC }, { ...ALERT, push_type: 'voip' },
    LIVE, { ...ALERT, topic: LIVE.topic },
    { ...ALERT, payload: { ...ALERT.payload, note: 'plaintext' } },
    { ...ALERT, payload: { ...ALERT.payload, aps: { ...ALERT.payload.aps, alert: { title: 'Unexpected subject', body: 'Open Hermes to see it.' } } } },
    { ...ALERT, payload: { ...ALERT.payload, hermes: { ...SEALED, box: Buffer.alloc(3500).toString('base64') } } },
    { ...ALERT, payload: { ...ALERT.payload, hermes: { ...SEALED, box: 'a'.repeat(9000) } } },
    { ...ALERT, collapse_id: 'x\nunexpected' }, { ...BADGE, priority: 10 }, { ...WITHDRAW, priority: 10 },
  ]
  for (const push of bad) assert.equal((await post(port, PUSH, push, headers)).status, 400)
  assert.equal(sent, 0)
  assert.equal((await post(port, PUSH, ALERT, headers)).status, 502)
  assert.equal(sent, 1)
})
