// The call-start greeting (S19): the voice agent's own `greet()` (same pools, same resume rule as the
// desktop) spoken through the TTS pipeline to the owner as the first reply. Fakes only: real call brain and
// real voice agent over a fake gateway, fake audio sockets, fake clock. No audio, no network.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { createCallBrain } from '../call-brain.mjs'
import { describeStats } from '../call-stats.mjs'
import { loadConfig, loadGreetingPools, parseFlag } from '../server.mjs'
import { buildHub, fakeConn, fakeGateway, pcmFrame, settle, startFreeCall } from './helpers.mjs'

const POOLS = {
  greeting: { tr: ['merhaba'], en: ['hi there'] },
  'greeting-resume': { tr: ['kaldığımız yerden devam edelim'], en: ['let us pick up where we left off'] },
}

/** A gateway whose voice chat already holds a conversation (a call that CONTINUES an earlier one). */
function gatewayWithHistory(messages) {
  const gw = fakeGateway()
  const base = gw.request.bind(gw)
  gw.request = (method, params) => {
    if (method === 'session.resume' && params.profile === 'hermesvoice') return Promise.resolve({ session_id: 'rt-hermesvoice', stored_session_id: params.session_id, messages })
    return base(method, params)
  }
  return gw
}

const greetingSpeech = (h) => h.audio.sockets.filter((s) => s.kind === 'tts').flatMap((s) => s.sent.filter((m) => m.text).map((m) => m.text))
const heardGreeting = async (h) => {
  h.clock.advance(500)
  await settle()
}

test('a call greets the owner once it is active: a pool line, as the first reply, with tts.start/end and a bot transcript line', async () => {
  const h = buildHub({ greetingPools: POOLS })
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  assert.deepEqual(greetingSpeech(h), [], 'nothing is said before the short grace window')
  await heardGreeting(h)

  assert.deepEqual(greetingSpeech(h), ['merhaba'])
  const start = a.of('tts.start')
  assert.equal(start.length, 1)
  assert.equal(start[0].reply_id, 1, 'the greeting is the first reply of the call')
  assert.equal(start[0].text, 'merhaba')
  assert.equal(start[0].call_id, callId)
  assert.equal(a.binary.length, 1, 'PCM reached the owner')
  assert.equal(a.of('tts.end').at(-1).reply_id, 1)
  const row = a.of('call.transcript').find((f) => f.speaker === 'voice')
  assert.equal(row.text, 'merhaba')
  assert.equal(row.final, true)
  assert.ok(a.frames.findIndex((f) => f.type === 'call.transcript' && f.speaker === 'voice') >= 0)
})

test('the greeting is counted in the call stats (tts started, greeting played) and shows in the journal line', async () => {
  const h = buildHub({ greetingPools: POOLS })
  const a = fakeConn('devA00001')
  await startFreeCall(h, a)
  await heardGreeting(h)
  const live = h.hub.stats().live[0].stats
  assert.equal(live.tts.started, 1)
  assert.equal(live.tts.ended, 1)
  assert.equal(live.tts.chunks, 1)
  assert.deepEqual({ ...live.greeting, firstChunkAt: typeof live.greeting.firstChunkAt }, { played: 1, skipped: 0, failed: 0, firstChunkAt: 'number' })
  assert.match(describeStats(live), /tts started=1 ended=1 .*greeting played=1 skipped=0 failed=0/)
})

test('a call that continues an earlier conversation gets the resume greeting, in the language the person used', async () => {
  const h = buildHub({ greetingPools: POOLS, gateway: gatewayWithHistory([{ role: 'user', text: 'bana yardım eder misin' }, { role: 'assistant', text: 'tabii' }]) })
  const a = fakeConn('devA00001')
  await startFreeCall(h, a)
  await heardGreeting(h)
  assert.deepEqual(greetingSpeech(h), ['kaldığımız yerden devam edelim'])

  const en = buildHub({ greetingPools: POOLS, gateway: gatewayWithHistory([{ role: 'user', text: 'can you check the weather for me please' }, { role: 'assistant', text: 'sure' }]) })
  const b = fakeConn('devB00001')
  await startFreeCall(en, b)
  await heardGreeting(en)
  assert.deepEqual(greetingSpeech(en), ['let us pick up where we left off'])
})

test('only ONCE per call: not on rejoin, not on a second client, not on takeover', async () => {
  const h = buildHub({ greetingPools: POOLS })
  const a = fakeConn('devA00001')
  const b = fakeConn('devB00001')
  const callId = await startFreeCall(h, a)
  await heardGreeting(h)
  assert.equal(greetingSpeech(h).length, 1)

  // the owner's connection drops and comes back (a newer connection of the same client)
  const a2 = fakeConn('devA00001')
  h.hub.detach(a)
  h.hub.attach(a2)
  await h.hub.handleMessage(a2, { type: 'call.join', call_id: callId })
  // a second client joins, then takes the call over
  h.hub.attach(b)
  await h.hub.handleMessage(b, { type: 'call.join', call_id: callId })
  await h.hub.handleMessage(b, { type: 'call.take', id: 't', call_id: callId })
  await settle()
  h.clock.advance(5000)
  await settle()
  assert.equal(greetingSpeech(h).length, 1, 'still the one greeting')
  assert.equal(b.of('tts.start').length, 0, 'the new owner is not greeted')
  assert.equal(h.hub.stats().live[0].stats.greeting.played, 1)
})

test('a takeover inside the grace window means nobody is greeted (the owner it was meant for is gone)', async () => {
  const h = buildHub({ greetingPools: POOLS })
  const a = fakeConn('devA00001')
  const b = fakeConn('devB00001')
  const callId = await startFreeCall(h, a)
  h.hub.attach(b)
  await h.hub.handleMessage(b, { type: 'call.join', call_id: callId })
  await h.hub.handleMessage(b, { type: 'call.take', id: 't', call_id: callId })
  await heardGreeting(h)
  assert.deepEqual(greetingSpeech(h), [])
  assert.equal(h.hub.stats().live[0].stats.greeting.skipped, 1)
})

test('a person who already spoke in the first 500 ms is not talked over', async () => {
  const h = buildHub({ greetingPools: POOLS })
  const a = fakeConn('devA00001')
  await startFreeCall(h, a)
  h.clock.advance(300)
  h.hub.handleBinary(a, pcmFrame(1))
  await heardGreeting(h)
  assert.deepEqual(greetingSpeech(h), [])
  assert.equal(a.of('tts.start').length, 0)
  assert.deepEqual(h.hub.stats().live[0].stats.greeting, { played: 0, skipped: 1, failed: 0, firstChunkAt: null })
})

test('typed text inside the window also counts as the person speaking first', async () => {
  const h = buildHub({ greetingPools: POOLS })
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  h.clock.advance(100)
  await h.hub.handleMessage(a, { type: 'text.final', call_id: callId, epoch: 1, text: 'selam' })
  await heardGreeting(h)
  assert.deepEqual(greetingSpeech(h), [])
})

test('an empty greeting pool says nothing and costs nothing', async () => {
  const h = buildHub({ greetingPools: {} })
  const a = fakeConn('devA00001')
  await startFreeCall(h, a)
  await heardGreeting(h)
  assert.equal(h.audio.sockets.filter((s) => s.kind === 'tts').length, 0)
  assert.deepEqual(h.hub.stats().live[0].stats.greeting, { played: 0, skipped: 1, failed: 0, firstChunkAt: null })
  assert.equal(h.hub.stats().live[0].stats.tts.started, 0)
})

test('greetings switched off (hub option) means silence', async () => {
  const h = buildHub({ greetingPools: POOLS, hubOptions: { greeting: false } })
  const a = fakeConn('devA00001')
  await startFreeCall(h, a)
  await heardGreeting(h)
  assert.equal(h.audio.sockets.filter((s) => s.kind === 'tts').length, 0)
})

test('barge-in during the greeting stops it through the ordinary barge-in path', async () => {
  const h = buildHub({ greetingPools: POOLS })
  // the TTS socket starts speaking and never finishes: the greeting is still playing when the person talks
  h.audio.onClientMessage = ({ kind, sock, msg }) => {
    if (kind === 'tts' && msg?.text) sock.serverSend({ type: 'start', sample_rate: 24000 })
  }
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  await heardGreeting(h)
  assert.equal(a.of('tts.start').length, 1)
  assert.equal(a.of('tts.end').length, 0, 'still playing')

  await h.hub.handleMessage(a, { type: 'audio.barge_in', call_id: callId, epoch: 1 })
  await settle()
  assert.equal(a.of('tts.stop').length, 1)
  assert.equal(h.audio.sockets.find((s) => s.kind === 'tts').closed, true, 'the speech socket was closed')
  assert.equal(h.hub.stats().live[0].stats.turns.bargeIns, 1)
})

test('a TTS failure on the greeting never fails the call; it is counted and journaled once', async () => {
  const h = buildHub({ greetingPools: POOLS })
  h.audio.failConnect = true
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  await heardGreeting(h)
  const stats = h.hub.stats().live[0]
  assert.equal(stats.state, 'active')
  assert.equal(stats.stats.tts.failed, 1)
  assert.equal(a.last('tts.end').failed, true)
  assert.equal(h.logs.filter((l) => l.startsWith(`tts failed call=${callId}`)).length, 1)
})

test('a greet that throws never fails the call: one journal line, the call continues and still hears the person', async () => {
  const gateway = fakeGateway()
  const h = buildHub({
    gateway,
    greetingPools: POOLS,
    brainFactory: ({ botKey, voiceProfile, ledger, sinks, identity }) => {
      const brain = createCallBrain({ botKey, voiceProfile, gateway, ledger, sinks, identity })
      return { ...brain, greet: () => Promise.reject(new Error('boom')) }
    },
  })
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  await heardGreeting(h)
  assert.equal(h.hub.stats().live[0].state, 'active')
  assert.deepEqual(h.hub.stats().live[0].stats.greeting, { played: 0, skipped: 0, failed: 1, firstChunkAt: null })
  assert.equal(h.logs.filter((l) => l.startsWith(`greeting failed call=${callId}`)).length, 1)
  await h.hub.handleMessage(a, { type: 'text.final', call_id: callId, epoch: 1, text: 'selam' })
  await settle()
  assert.equal(gateway.voicePrompts().length, 1, 'the call still works')
})

test('greeting config: on by default, HERMES_BOT_HUB_GREETING=off|0|false|no turns it off', () => {
  assert.equal(loadConfig({}).greeting, true)
  for (const v of ['off', 'OFF', '0', 'false', 'no', ' no ']) assert.equal(loadConfig({ HERMES_BOT_HUB_GREETING: v }).greeting, false, v)
  for (const v of ['on', '1', 'true', 'yes', '', 'garbage']) assert.equal(loadConfig({ HERMES_BOT_HUB_GREETING: v }).greeting, true, v)
  assert.equal(parseFlag(undefined, false), false)
})

test('the shipped pools load for the hub, and a missing pool file is empty pools, not a crash', () => {
  const pools = loadGreetingPools()
  assert.ok(pools.greeting.tr.length > 0 && pools['greeting-resume'].tr.length > 0)
  const none = loadGreetingPools('/nonexistent/pools.json')
  assert.deepEqual(none.greeting, { tr: [], en: [] })
})
