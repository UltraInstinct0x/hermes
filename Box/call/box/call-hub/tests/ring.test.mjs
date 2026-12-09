// S27 slice 1 (A4): the hub rings the owner. A ring is a server-held free call with no owner and
// `origin: "ring"`; nobody answering ends it `no_answer`, `ring.decline` ends it `declined`, the first take
// gets epoch 1 and hears the opener once, the reason rides in the voice agent's next context block, and
// neither text ever reaches the journal. Fakes only: real call brain over a fake gateway, fake audio
// sockets, fake clock; the HTTP route runs on loopback with no gateway link.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { createCallBrain } from '../call-brain.mjs'
import { RING_DEFAULT_MS, ringIdentity } from '../hub.mjs'
import { parseClientMessage } from '../protocol.mjs'
import { END_PATH, RING_PATH, authenticateInternal, createHubServer, loadConfig, parseRingRequest } from '../server.mjs'
import { buildHub, fakeAudioNetwork, fakeConn, fakeGateway, settle, startFreeCall, tmpDir } from './helpers.mjs'

const BOT = 'oracle::hermesbot'
const OPENER = 'Goku, acil bir şey var: sunucu diski dolmak üzere.'
const REASON = 'Sunucu diski yüzde 98 dolu, temizlik için onay lazım.'

const spoken = (h) => h.audio.sockets.filter((s) => s.kind === 'tts').flatMap((s) => s.sent.filter((m) => m.text).map((m) => m.text))

async function ringAndAnswer(h, conn, ringArgs = {}) {
  const rang = await h.hub.ring({ botKey: BOT, opener: OPENER, reasonContext: REASON, ...ringArgs })
  await settle()
  h.hub.attach(conn)
  await h.hub.handleMessage(conn, { type: 'call.join', id: 'j', call_id: rang.call_id })
  await h.hub.handleMessage(conn, { type: 'call.take', id: 't', call_id: rang.call_id })
  await settle()
  return rang
}

test('a ring is an ownerless free call with origin "ring", active and visible to every client, ending at the ring timeout', async () => {
  const h = buildHub()
  const watcher = fakeConn('devW00001')
  h.hub.attach(watcher)
  const rang = await h.hub.ring({ botKey: BOT, opener: OPENER, reasonContext: REASON })
  await settle()
  assert.equal(rang.ok, true)
  assert.match(rang.call_id, /^[0-9a-f-]{36}$/)
  assert.equal(rang.expires_at, h.clock.now() + RING_DEFAULT_MS, 'the default ring waits 90 s')

  const live = h.hub.summaries()
  assert.equal(live.length, 1)
  assert.deepEqual([live[0].origin, live[0].engine, live[0].state, live[0].owner_client_id, live[0].owner_epoch], ['ring', 'free', 'active', null, 0])
  assert.equal(watcher.last('call.state').call.origin, 'ring', 'call.state tells every client it is a ring')
  const late = fakeConn('devL00001')
  h.hub.attach(late)
  assert.equal(late.last('hello.ok').calls[0].origin, 'ring', 'a phone woken by the push sees the ring in hello.ok')
  assert.equal(h.gateway.calls.some((c) => c.method === 'session.resume' && c.params.profile === 'hermesvoice'), true, 'the voice chat is opened before anybody answers')
  assert.equal(h.hub.stats().rings.created, 1)
})

test('nobody answers: the ring ends no_answer after its wait, is counted, and frees the bot', async () => {
  const h = buildHub()
  const rang = await h.hub.ring({ botKey: BOT, opener: OPENER, ringMs: 30_000 })
  await settle()
  assert.equal(rang.expires_at, h.clock.now() + 30_000)
  h.clock.advance(29_999)
  assert.equal(h.hub.summaries().length, 1)
  h.clock.advance(1)
  await settle()
  assert.equal(h.hub.summaries().length, 0)
  assert.equal(h.store.loadCalls().find((c) => c.call_id === rang.call_id).ended_reason, 'no_answer')
  assert.equal(h.hub.stats().rings.no_answer, 1)
  assert.ok(h.logs.includes(`ring ended call=${rang.call_id} outcome=no_answer`))
  assert.equal(h.hub.stats().recent.at(-1).reason, 'no_answer')
  const again = await h.hub.ring({ botKey: BOT, opener: OPENER })
  assert.equal(again.ok, true, 'the bot is free to ring again')
})

test('a phone joining (listening) does not stop the ring timer or arm the idle timer instead', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const rang = await h.hub.ring({ botKey: BOT, opener: OPENER })
  await settle()
  h.hub.attach(a)
  await h.hub.handleMessage(a, { type: 'call.join', id: 'j', call_id: rang.call_id })
  h.clock.advance(RING_DEFAULT_MS)
  await settle()
  assert.equal(h.store.loadCalls().find((c) => c.call_id === rang.call_id).ended_reason, 'no_answer')
})

test('decline: ring.decline ends it declined; declining a ring that was answered or is gone is not_found', async () => {
  assert.equal(parseClientMessage(JSON.stringify({ type: 'ring.decline', call_id: '00000000-0000-4000-8000-000000000001' })).ok, true)
  assert.equal(parseClientMessage(JSON.stringify({ type: 'ring.decline' })).ok, false)
  const h = buildHub()
  const a = fakeConn('devA00001')
  h.hub.attach(a)
  const rang = await h.hub.ring({ botKey: BOT, opener: OPENER })
  await settle()
  await h.hub.handleMessage(a, { type: 'ring.decline', id: 'd', call_id: rang.call_id })
  assert.deepEqual(a.last('ring.declined'), { type: 'ring.declined', id: 'd', call_id: rang.call_id })
  assert.equal(h.store.loadCalls().find((c) => c.call_id === rang.call_id).ended_reason, 'declined')
  assert.equal(h.hub.stats().rings.declined, 1)
  await h.hub.handleMessage(a, { type: 'ring.decline', id: 'd2', call_id: rang.call_id })
  assert.equal(a.last('error').code, 'not_found')

  const b = fakeConn('devB00001')
  const answered = await ringAndAnswer(h, b)
  a.clear()
  await h.hub.handleMessage(a, { type: 'ring.decline', id: 'd3', call_id: answered.call_id })
  assert.equal(a.last('error').code, 'not_found', 'an answered ring is an ordinary call: decline does not end it')
  assert.equal(h.hub.summaries()[0].state, 'active')
})

test('call_exists: the owner already talks with the bot, so the ring is refused (no call, nothing to push)', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  await startFreeCall(h, a)
  const rang = await h.hub.ring({ botKey: BOT, opener: OPENER })
  assert.deepEqual(rang, { ok: false, code: 'call_exists' })
  assert.equal(h.hub.summaries().length, 1)
  assert.equal(h.hub.stats().rings.busy, 1)
  // a ring already ringing blocks a second ring too
  const h2 = buildHub()
  await h2.hub.ring({ botKey: BOT, opener: OPENER })
  assert.equal((await h2.hub.ring({ botKey: BOT, opener: OPENER })).code, 'call_exists')
})

test('a bot without a voice agent, another gateway, or a voice chat that cannot open: unavailable, counted failed, no call left', async () => {
  const h = buildHub()
  assert.equal((await h.hub.ring({ botKey: 'oracle::nobody', opener: OPENER })).code, 'unavailable')
  assert.equal((await h.hub.ring({ botKey: 'mac::hermesbot', opener: OPENER })).code, 'unavailable')
  const gw = fakeGateway()
  gw.failMethods.add('profiles.list')
  gw.failMethods.add('session.create')
  gw.failMethods.add('session.resume')
  const broken = buildHub({ gateway: gw })
  assert.equal((await broken.hub.ring({ botKey: BOT, opener: OPENER })).code, 'unavailable')
  assert.equal(broken.hub.summaries().length, 0)
  assert.equal(h.hub.stats().rings.failed + broken.hub.stats().rings.failed, 3)
})

test('the first take answers: epoch 1, the ring timer stops, the opener is spoken once as the first reply', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const rang = await ringAndAnswer(h, a)
  assert.equal(a.last('call.taken').owner_epoch, 1)
  assert.equal(h.hub.stats().rings.answered, 1)
  assert.ok(h.logs.includes(`ring answered call=${rang.call_id} epoch=1`))
  assert.deepEqual(spoken(h), [], 'a short grace window first, like every greeting')
  h.clock.advance(500)
  await settle()
  assert.deepEqual(spoken(h), [OPENER])
  assert.equal(a.of('tts.start').length, 1)
  assert.equal(a.of('tts.start')[0].reply_id, 1)
  assert.equal(a.of('call.transcript').find((f) => f.speaker === 'voice').text, OPENER)

  h.clock.advance(RING_DEFAULT_MS * 2)
  await settle()
  assert.equal(h.hub.summaries()[0].state, 'active', 'an answered ring never ends no_answer')

  // another device takes the call over: still the one opener
  const b = fakeConn('devB00001')
  h.hub.attach(b)
  await h.hub.handleMessage(b, { type: 'call.take', id: 't2', call_id: rang.call_id })
  h.clock.advance(5000)
  await settle()
  assert.deepEqual(spoken(h), [OPENER])
  assert.equal(b.last('call.taken').owner_epoch, 2)
  assert.equal(h.hub.stats().live[0].stats.greeting.played, 1)
})

test('the opener is spoken even when the pool greeting is switched off, and a pool line never replaces it', async () => {
  const off = buildHub({ hubOptions: { greeting: false } })
  await ringAndAnswer(off, fakeConn('devA00001'))
  off.clock.advance(500)
  await settle()
  assert.deepEqual(spoken(off), [OPENER])

  const pools = buildHub({ greetingPools: { greeting: { tr: ['merhaba'], en: ['hi'] }, 'greeting-resume': { tr: ['devam'], en: ['again'] } } })
  await ringAndAnswer(pools, fakeConn('devA00001'))
  pools.clock.advance(500)
  await settle()
  assert.deepEqual(spoken(pools), [OPENER])
})

test('the reason rides in the voice agent\'s next context block, once', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const rang = await ringAndAnswer(h, a)
  await h.hub.handleMessage(a, { type: 'text.final', call_id: rang.call_id, epoch: 1, text: 'neden aradın' })
  await settle()
  await h.hub.handleMessage(a, { type: 'text.final', call_id: rang.call_id, epoch: 1, text: 'tamam' })
  await settle()
  const prompts = h.gateway.voicePrompts().map((c) => c.params.text)
  assert.equal(prompts.length, 2)
  assert.ok(prompts[0].includes(ringIdentity(REASON)), 'the first turn carries why the bot called')
  assert.ok(prompts[0].includes('neden aradın'))
  assert.ok(!prompts[1].includes(REASON), 'only once')
})

test('neither the opener nor the reason ever reaches the journal; the health counters carry numbers only', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  await ringAndAnswer(h, a)
  h.clock.advance(500)
  await settle()
  await h.hub.ring({ botKey: BOT, opener: OPENER, reasonContext: REASON }) // refused: call_exists
  const journal = h.logs.join('\n')
  assert.ok(!journal.includes(OPENER))
  assert.ok(!journal.includes(REASON))
  const health = JSON.stringify(h.hub.stats())
  assert.ok(!health.includes(OPENER) && !health.includes(REASON))
  assert.deepEqual(h.hub.stats().rings, { created: 1, answered: 1, no_answer: 0, declined: 0, busy: 1, failed: 0 })
})

test('parseRingRequest: bounded, printable, no dashes, ring_ms inside 10 to 90 s', () => {
  const ok = parseRingRequest({ bot_key: BOT, opener: OPENER, reason_context: REASON })
  assert.deepEqual(ok, { ok: true, ring: { botKey: BOT, opener: OPENER, reasonContext: REASON, briefingContext: null, ringMs: RING_DEFAULT_MS } })
  assert.equal(parseRingRequest({ bot_key: BOT, opener: OPENER }).ring.reasonContext, null)
  for (const bad of [
    null,
    [],
    { opener: OPENER },
    { bot_key: 'nokey', opener: OPENER },
    { bot_key: BOT },
    { bot_key: BOT, opener: '   ' },
    { bot_key: BOT, opener: 'x'.repeat(201) },
    { bot_key: BOT, opener: 'line\u0007bell' },
    { bot_key: BOT, opener: 'Goku — uyan' },
    { bot_key: BOT, opener: OPENER, reason_context: 'y'.repeat(301) },
    { bot_key: BOT, opener: OPENER, briefing_context: 'b'.repeat(1201) },
    { bot_key: BOT, opener: OPENER, briefing_context: 'hava güzel — haber var' },
    { bot_key: BOT, opener: OPENER, briefing_context: '   ' },
    { bot_key: BOT, opener: OPENER, ring_ms: 5000 },
    { bot_key: BOT, opener: OPENER, ring_ms: 91_000 },
    { bot_key: BOT, opener: OPENER, ring_ms: '45000' },
  ]) {
    assert.equal(parseRingRequest(bad).ok, false, JSON.stringify(bad))
  }
})

test('a briefing rides with the ring: kept up to 1200 characters, and it reaches the voice agent identity after the reason', () => {
  const briefing = 'Cumartesi, Ankara yağmurlu, on beş görev gecikmiş.'
  const parsed = parseRingRequest({ bot_key: BOT, opener: OPENER, reason_context: REASON, briefing_context: briefing })
  assert.equal(parsed.ok, true)
  assert.equal(parsed.ring.briefingContext, briefing)
  assert.equal(parseRingRequest({ bot_key: BOT, opener: OPENER, briefing_context: 'b'.repeat(1200) }).ok, true)
  const identity = ringIdentity(REASON, briefing)
  assert.ok(identity.includes(`Why you called: ${REASON}`), 'the reason stays')
  assert.ok(identity.endsWith(briefing), 'the briefing closes the identity line')
  assert.ok(identity.includes('never word for word'), 'the voice is told to say it in its own words')
  assert.equal(ringIdentity(REASON), ringIdentity(REASON, ''), 'no briefing, the old identity unchanged')
  assert.equal(ringIdentity(undefined, briefing).startsWith('You called the owner yourself'), true)
})

test('authenticateInternal: loopback, not proxied, and the hub secret', () => {
  const secret = 's'.repeat(48)
  const req = (headers, remoteAddress = '127.0.0.1') => ({ headers, socket: { remoteAddress } })
  assert.equal(authenticateInternal(req({ 'x-hermes-hub-secret': secret }), { secret }), true)
  assert.equal(authenticateInternal(req({ 'x-hermes-hub-secret': secret }, '100.64.0.2'), { secret }), false)
  assert.equal(authenticateInternal(req({ 'x-hermes-hub-secret': 'nope' }), { secret }), false)
  assert.equal(authenticateInternal(req({ 'x-hermes-hub-secret': secret, 'x-forwarded-for': '1.2.3.4' }), { secret }), false)
  assert.equal(authenticateInternal(req({}), { secret: '' }), false)
})

async function startServer() {
  const secret = 'b'.repeat(48)
  const gateway = fakeGateway()
  const audio = fakeAudioNetwork()
  const logs = []
  const config = { ...loadConfig({ HERMES_HOME: tmpDir('hub-ring-home-'), HERMES_BOT_VOICE_AGENTS: '' }), port: 0, gatewayId: 'oracle', voiceAgents: { [BOT]: 'hermesvoice' }, greeting: false }
  const app = createHubServer({
    config,
    secret,
    log: (l) => logs.push(String(l)),
    connectAudio: audio.connect,
    brainFactory: ({ botKey, voiceProfile, ledger, sinks, identity, opener }) => createCallBrain({ botKey, voiceProfile, gateway, ledger, sinks, identity, opener, log: {} }),
  })
  const addr = await app.listen(0)
  const post = async (body, headers = { 'x-hermes-hub-secret': secret }, method = 'POST') => {
    const res = await fetch(`http://127.0.0.1:${addr.port}${RING_PATH}`, { method, headers: { 'content-type': 'application/json', ...headers }, body: method === 'GET' ? undefined : typeof body === 'string' ? body : JSON.stringify(body) })
    return { status: res.status, body: await res.json() }
  }
  return { app, port: addr.port, post, logs, secret }
}

test('POST /call/internal/ring over loopback: secret required, junk refused, 200 with the call id, 409 when a call exists, counters in /call/health', async () => {
  const s = await startServer()
  try {
    assert.equal((await s.post({ bot_key: BOT, opener: OPENER }, {})).status, 403, 'no secret')
    assert.equal((await s.post({ bot_key: BOT, opener: OPENER }, { 'x-hermes-hub-secret': 'c'.repeat(48) })).status, 403, 'wrong secret')
    assert.equal((await s.post(null, { 'x-hermes-hub-secret': s.secret }, 'GET')).status, 405)
    assert.equal((await s.post('{not json')).status, 400)
    assert.equal((await s.post({ bot_key: BOT })).status, 400)
    assert.equal((await s.post({ bot_key: BOT, opener: 'x'.repeat(9000) })).status, 413)
    assert.equal(s.app.hub.summaries().length, 0, 'nothing was created by a refused request')

    const ok = await s.post({ bot_key: BOT, opener: OPENER, reason_context: REASON, ring_ms: 20_000 })
    assert.equal(ok.status, 200)
    assert.equal(ok.body.ok, true)
    assert.match(ok.body.call_id, /^[0-9a-f-]{36}$/)
    assert.ok(Math.abs(ok.body.expires_at - (Date.now() + 20_000)) < 2000)
    assert.deepEqual(Object.keys(ok.body).sort(), ['call_id', 'expires_at', 'ok'])

    const busy = await s.post({ bot_key: BOT, opener: OPENER })
    assert.deepEqual([busy.status, busy.body], [409, { ok: false, code: 'call_exists' }])
    const other = await s.post({ bot_key: 'oracle::nobody', opener: OPENER })
    assert.deepEqual([other.status, other.body.code], [503, 'unavailable'])

    const health = await (await fetch(`http://127.0.0.1:${s.port}/call/health`)).json()
    assert.deepEqual(health.rings, { created: 1, answered: 0, no_answer: 0, declined: 0, busy: 1, failed: 1 })
    assert.equal(health.live[0].call_id, ok.body.call_id)
    const everything = [...s.logs, JSON.stringify(health)].join('\n')
    assert.ok(!everything.includes(OPENER) && !everything.includes(REASON))
    assert.ok(!everything.includes(s.secret))
  } finally {
    await s.app.close()
  }
})

// S27: the bot hangs up (`hub.endBotCall`, `POST /call/internal/end`).
test('endBotCall ends a ringing call by bot key or call id with reason ended_by_bot, and frees the bot', async () => {
  const h = buildHub()
  const watcher = fakeConn('devW00001')
  h.hub.attach(watcher)
  const rang = await h.hub.ring({ botKey: BOT, opener: OPENER })
  await settle()
  assert.deepEqual(h.hub.endBotCall({ botKey: 'oracle::nobody' }), { ok: false, code: 'not_found' })
  assert.deepEqual(h.hub.endBotCall({ botKey: 'oracle::other', callId: rang.call_id }), { ok: false, code: 'not_found' }, 'a call id of another bot is not ended')
  assert.equal(h.hub.summaries().length, 1)
  assert.deepEqual(h.hub.endBotCall({ botKey: BOT }), { ok: true, call_id: rang.call_id })
  await settle()
  assert.equal(h.hub.stats().recent.at(-1).reason, 'ended_by_bot')
  assert.equal(watcher.last('call.state').call.state, 'ended')
  assert.equal(h.hub.summaries().length, 0)
  assert.deepEqual(h.hub.endBotCall({ botKey: BOT }), { ok: false, code: 'not_found' }, 'idempotent: nothing left to end')
  const again = await h.hub.ring({ botKey: BOT, opener: OPENER })
  assert.equal(again.ok, true, 'the bot can ring again')
  assert.deepEqual(h.hub.endBotCall({ callId: again.call_id }), { ok: true, call_id: again.call_id })
})

test('endBotCall takes the reasons answered_elsewhere and declined, and nothing else', async () => {
  const h = buildHub()
  const first = await h.hub.ring({ botKey: BOT, opener: OPENER })
  assert.equal(h.hub.endBotCall({ callId: first.call_id, reason: 'answered_elsewhere' }).ok, true)
  assert.equal(h.hub.stats().recent.at(-1).reason, 'answered_elsewhere')
  const second = await h.hub.ring({ botKey: BOT, opener: OPENER })
  h.hub.endBotCall({ callId: second.call_id, reason: 'made_up' })
  assert.equal(h.hub.stats().recent.at(-1).reason, 'ended_by_bot')
})

test('endBotCall ends an answered call', async () => {
  const h = buildHub()
  const conn = fakeConn('devA00001')
  const rang = await ringAndAnswer(h, conn)
  assert.equal(h.hub.endBotCall({ botKey: BOT }).ok, true)
  await settle()
  assert.equal(conn.last('call.ended').reason, 'ended_by_bot')
  assert.equal(h.hub.summaries().length, 0)
  assert.ok(rang.call_id)
})

test('POST /call/internal/end over loopback: secret required, junk refused, 200 when ended, 404 when no call', async () => {
  const s = await startServer()
  const end = async (body, headers = { 'x-hermes-hub-secret': s.secret }, method = 'POST') => {
    const res = await fetch(`http://127.0.0.1:${s.port}${END_PATH}`, { method, headers: { 'content-type': 'application/json', ...headers }, body: method === 'GET' ? undefined : typeof body === 'string' ? body : JSON.stringify(body) })
    return { status: res.status, body: await res.json() }
  }
  try {
    assert.equal((await end({ bot_key: BOT }, {})).status, 403, 'no secret')
    assert.equal((await end({ bot_key: BOT }, { 'x-hermes-hub-secret': 'c'.repeat(48) })).status, 403, 'wrong secret')
    assert.equal((await end(null, { 'x-hermes-hub-secret': s.secret }, 'GET')).status, 405)
    assert.equal((await end('{not json')).status, 400)
    assert.equal((await end({})).status, 400)
    assert.equal((await end({ bot_key: 'no key' })).status, 400)
    assert.deepEqual([(await end({ bot_key: BOT })).status, (await end({ bot_key: BOT })).body.code], [404, 'not_found'])
    const ok = await s.post({ bot_key: BOT, opener: OPENER })
    assert.equal(ok.status, 200)
    const ended = await end({ bot_key: BOT })
    assert.deepEqual([ended.status, ended.body], [200, { ok: true, call_id: ok.body.call_id }])
    assert.equal(s.app.hub.summaries().length, 0)
    assert.ok(!s.logs.join('\n').includes(OPENER))
  } finally {
    await s.app.close()
  }
})
