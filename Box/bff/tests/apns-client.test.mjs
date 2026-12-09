/**
 * S22: the APNs client against a FAKE HTTP/2 server (cleartext on loopback). The key is generated for the
 * test; the tokens are random hex. Checks: the ES256 provider token (shape and a valid signature), its cache,
 * the headers per push type, the topic suffix, 410 and BadDeviceToken marking a token dead, the expired
 * provider token retry, and that no log line carries a token or key bytes.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import crypto from 'node:crypto'
import fs from 'node:fs'

import { createApnsClient, loadSigningKey, topicFor, PROVIDER_TOKEN_TTL_MS } from '../apns-client.mjs'
import { KEY_ID, TEAM_ID, TOPIC, createFakeApns, createFakeClock, hexToken, makeKeyFile } from './apns-harness.mjs'

async function setup({ respond, now } = {}) {
  const key = makeKeyFile()
  const fake = createFakeApns({ respond })
  const authority = await fake.listen()
  const logs = []
  const client = createApnsClient({
    keyFile: key.file,
    keyId: KEY_ID,
    teamId: TEAM_ID,
    topic: TOPIC,
    authorityFor: () => authority,
    now,
    log: (line) => logs.push(String(line)),
  })
  return { key, fake, client, logs, async close() { client.close(); await fake.close() } }
}

const activityPayload = { aps: { timestamp: 1, event: 'update', 'content-state': { mode: 'idle' } } }

test('the provider token is ES256 with kid and iss, and verifies against the public key', async () => {
  const s = await setup()
  try {
    const token = hexToken()
    const result = await s.client.send({ token, pushType: 'liveactivity', payload: activityPayload, priority: 5 })
    assert.equal(result.ok, true)
    const auth = s.fake.seen[0].headers.authorization
    assert.match(auth, /^bearer [\w-]+\.[\w-]+\.[\w-]+$/)
    const [h, c, sig] = auth.slice('bearer '.length).split('.')
    assert.deepEqual(JSON.parse(Buffer.from(h, 'base64url')), { alg: 'ES256', kid: KEY_ID })
    const claims = JSON.parse(Buffer.from(c, 'base64url'))
    assert.equal(claims.iss, TEAM_ID)
    assert.ok(Math.abs(claims.iat - Date.now() / 1000) < 10)
    assert.equal(Buffer.from(sig, 'base64url').length, 64, 'raw r||s, not DER')
    assert.equal(crypto.verify('sha256', Buffer.from(`${h}.${c}`), { key: s.key.publicKey, dsaEncoding: 'ieee-p1363' }, Buffer.from(sig, 'base64url')), true)
  } finally {
    await s.close()
  }
})

test('the provider token is cached for about 50 minutes, then re-signed', async () => {
  const clock = createFakeClock()
  const s = await setup({ now: clock.now })
  try {
    const send = () => s.client.send({ token: hexToken(), pushType: 'liveactivity', payload: activityPayload })
    await send()
    await clock.advance(PROVIDER_TOKEN_TTL_MS - 60_000)
    await send()
    await clock.advance(120_000)
    await send()
    const [a, b, c] = s.fake.seen.map((r) => r.headers.authorization)
    assert.equal(a, b)
    assert.notEqual(b, c)
  } finally {
    await s.close()
  }
})

test('headers per push type: topic suffix for activities, plain topic for alert and background', async () => {
  const s = await setup()
  try {
    const token = hexToken()
    await s.client.send({ token, pushType: 'liveactivity', payload: activityPayload, priority: 5, expiration: 1234, collapseId: 'base-1' })
    await s.client.send({ token, pushType: 'alert', payload: { aps: { alert: { title: 'a', body: 'b' } } } })
    await s.client.send({ token, pushType: 'background', payload: { aps: { 'content-available': 1 } } })
    const [la, alert, bg] = s.fake.seen.map((r) => r.headers)
    assert.equal(la['apns-push-type'], 'liveactivity')
    assert.equal(la['apns-topic'], `${TOPIC}.push-type.liveactivity`)
    assert.equal(la['apns-priority'], '5')
    assert.equal(la['apns-expiration'], '1234')
    assert.equal(la['apns-collapse-id'], 'base-1')
    assert.equal(alert['apns-push-type'], 'alert')
    assert.equal(alert['apns-topic'], TOPIC)
    assert.equal(alert['apns-priority'], '10')
    assert.equal(bg['apns-push-type'], 'background')
    assert.equal(bg['apns-priority'], '5', 'background pushes must be priority 5')
    assert.equal(topicFor(TOPIC, 'alert'), TOPIC)
  } finally {
    await s.close()
  }
})

test('410 and BadDeviceToken mark the token dead; other failures do not', async () => {
  const s = await setup({ respond: ({ token }) => (token.startsWith('aa') ? { status: 410, reason: 'Unregistered' } : token.startsWith('bb') ? { status: 400, reason: 'BadDeviceToken' } : token.startsWith('cc') ? { status: 429, reason: 'TooManyRequests' } : token.startsWith('dd') ? { status: 400, reason: 'PayloadEmpty' } : {}) })
  try {
    const send = (prefix) => s.client.send({ token: prefix + hexToken(31).slice(0, 62), pushType: 'alert', payload: { aps: {} } })
    assert.deepEqual((({ ok, status, drop }) => ({ ok, status, drop }))(await send('aa')), { ok: false, status: 410, drop: true })
    assert.equal((await send('bb')).drop, true)
    assert.equal((await send('cc')).drop, false)
    assert.equal((await send('dd')).drop, false)
    assert.equal((await send('ee')).ok, true)
  } finally {
    await s.close()
  }
})

test('an ExpiredProviderToken answer re-signs once and retries', async () => {
  let calls = 0
  const s = await setup({ respond: () => (++calls === 1 ? { status: 403, reason: 'ExpiredProviderToken' } : {}) })
  try {
    const result = await s.client.send({ token: hexToken(), pushType: 'alert', payload: { aps: {} } })
    assert.equal(result.ok, true)
    assert.equal(s.fake.seen.length, 2)
  } finally {
    await s.close()
  }
})

test('a malformed token or an oversized payload never leaves the process', async () => {
  const s = await setup()
  try {
    assert.equal((await s.client.send({ token: 'not-hex', pushType: 'alert', payload: { aps: {} } })).drop, true)
    const big = await s.client.send({ token: hexToken(), pushType: 'alert', payload: { aps: { alert: 'x'.repeat(5000) } } })
    assert.equal(big.reason, 'PayloadTooLarge')
    assert.equal((await s.client.send({ token: hexToken(), pushType: 'weird', payload: {} })).reason, 'BadPushType')
    assert.equal(s.fake.seen.length, 0)
  } finally {
    await s.close()
  }
})

test('no log line carries a device token, the provider token or key material', async () => {
  const s = await setup({ respond: () => ({ status: 410, reason: 'Unregistered' }) })
  try {
    const token = hexToken()
    await s.client.send({ token, pushType: 'liveactivity', payload: activityPayload })
    const jwt = s.fake.seen[0].headers.authorization.slice(7)
    const pem = fs.readFileSync(s.key.file, 'utf8')
    const body = pem.split('\n').filter((l) => !l.startsWith('-----'))[0]
    const all = s.logs.join('\n')
    assert.ok(all.length > 0)
    assert.ok(!all.includes(token))
    assert.ok(!all.includes(jwt))
    assert.ok(!all.includes(body))
  } finally {
    await s.close()
  }
})

test('a missing or wrong key file disables sending with a calm result and a log line without the path contents', async () => {
  const logs = []
  const client = createApnsClient({ keyFile: '/nonexistent/key.p8', keyId: KEY_ID, teamId: TEAM_ID, topic: TOPIC, log: (l) => logs.push(l) })
  const result = await client.send({ token: hexToken(), pushType: 'alert', payload: { aps: {} } })
  assert.deepEqual([result.ok, result.reason, client.hasKey], [false, 'NoProviderKey', false])
  assert.ok(logs.some((l) => /not loaded/.test(l)))
  const bad = makeKeyFile()
  fs.writeFileSync(bad.file, 'not a key')
  assert.throws(() => loadSigningKey(bad.file), /not an EC private key/)
})
