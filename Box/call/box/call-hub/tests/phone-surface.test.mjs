// The voice agent on a phone call: it knows it is on a phone (no panels), desktop-only tools get an
// immediate error, a delegation gets ONE filler, and the owner can end the call by voice. Fakes only.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { FILLER_GAP_MS, PHONE_SURFACE_ERROR, PHONE_SURFACE_NOTE } from '../call-brain.mjs'
import { buildHub, fakeConn, settle, startFreeCall } from './helpers.mjs'

const VOICE = 'rt-hermesvoice'
const ev = (type, session_id, payload = {}, seq) => ({ type, session_id, payload, ...(seq === undefined ? {} : { seq }) })
const POOLS = { working: { tr: ['hemen hallediyorum'], en: ['on it'] }, thinking: { tr: ['bir saniye'], en: ['one second'] } }
const spoken = (h) => h.audio.sockets.filter((s) => s.kind === 'tts').flatMap((s) => s.sent.filter((m) => m.text).map((m) => m.text))
const say = async (h, a, callId, text) => {
  await h.hub.handleMessage(a, { type: 'text.final', call_id: callId, epoch: 1, text })
  await settle()
}
const delegate = (h, seq, kind = 'working') => h.hub.handleGatewayEvent(ev('voice.delegate', VOICE, { prompt: 'Raporu hazırla', delivery: 'summarize', kind, lang: 'tr' }, seq))

test('the first voice message carries the phone surface note before anything else', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  await say(h, a, callId, 'merhaba')
  const first = h.gateway.voicePrompts()[0].params.text
  assert.ok(first.includes(PHONE_SURFACE_NOTE), first)
  assert.match(PHONE_SURFACE_NOTE, /on the owner's phone/)
  assert.match(PHONE_SURFACE_NOTE, /show_on_screen/)
  assert.match(PHONE_SURFACE_NOTE, /end_call/, 'the voice agent is told it can hang up itself')
  assert.match(PHONE_SURFACE_NOTE, /tool_search/, 'and that the tool is found with tool_search, as it is not in the direct list')
  assert.match(PHONE_SURFACE_NOTE, /goodbye AND call end_call in that same turn/, 'a goodbye alone left the call open (2026-10-14)')
  assert.ok(PHONE_SURFACE_NOTE.length < 760, `the identity cap is 900: ${PHONE_SURFACE_NOTE.length}`)
  assert.match(PHONE_SURFACE_NOTE, /never claim to open or close panels/)
})

test('desktop-only requests of the voice session are answered at once with an error that points to show_on_screen', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  await startFreeCall(h, a)
  for (const method of ['app.action', 'preview.read', 'preview.act', 'tour', 'terminal.read', 'window.read']) {
    const answers = []
    const consumed = h.hub.handleGatewayRequest({ id: `r-${method}`, method, params: { session_id: VOICE }, respond: (r) => answers.push(r), fail: () => assert.fail('answers, never fails') })
    assert.equal(consumed, true, method)
    assert.equal(answers.length, 1, method)
    const result = JSON.parse(answers[0].value)
    assert.equal(result.success, false)
    assert.equal(result.ok, false)
    assert.equal(result.error, PHONE_SURFACE_ERROR)
    assert.match(result.error, /phone, which has no panels or browser/)
    assert.match(result.error, /show_on_screen/)
  }
  // not this call's session, and methods that are not desktop-only, are left alone
  assert.equal(h.hub.handleGatewayRequest({ id: 'x1', method: 'app.action', params: { session_id: 'other' }, respond: () => assert.fail('not ours') }), false)
  assert.equal(h.hub.handleGatewayRequest({ id: 'x2', method: 'secret', params: { session_id: VOICE }, respond: () => assert.fail('not ours') }), false)
})

test('a delegation speaks one filler of its kind, once, and the pools drive it', async () => {
  const h = buildHub({ greetingPools: POOLS })
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  await say(h, a, callId, 'raporu hazırla')
  delegate(h, 1)
  await settle()
  assert.deepEqual(spoken(h), ['hemen hallediyorum'])
  assert.ok(a.of('tts.start').some((f) => f.text === 'hemen hallediyorum'))
})

test('no filler when the voice agent already spoke in that turn', async () => {
  const h = buildHub({ greetingPools: POOLS })
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  await say(h, a, callId, 'raporu hazırla')
  h.hub.handleGatewayEvent(ev('message.start', VOICE))
  h.hub.handleGatewayEvent(ev('message.delta', VOICE, { text: 'Tamam, hazırlıyorum.' }))
  await settle()
  delegate(h, 1)
  await settle()
  assert.ok(!spoken(h).includes('hemen hallediyorum'), JSON.stringify(spoken(h)))
})

test('never two fillers within 8 seconds; a later one is allowed', async () => {
  const h = buildHub({ greetingPools: POOLS })
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  await say(h, a, callId, 'bir')
  delegate(h, 1)
  await settle()
  await say(h, a, callId, 'iki')
  delegate(h, 2)
  await settle()
  assert.equal(spoken(h).filter((t) => t === 'hemen hallediyorum').length, 1)
  h.clock.advance(FILLER_GAP_MS + 1)
  await say(h, a, callId, 'üç')
  delegate(h, 3)
  await settle()
  assert.equal(spoken(h).filter((t) => t === 'hemen hallediyorum').length, 2)
})

test('no filler when the pool for the kind is empty', async () => {
  const h = buildHub({ greetingPools: { greeting: { tr: ['merhaba'] } } })
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  await say(h, a, callId, 'raporu hazırla')
  delegate(h, 1)
  await settle()
  assert.deepEqual(spoken(h), [])
})

test('/call/internal/end path: endBotCall ends a call the phone itself started', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  assert.deepEqual(h.hub.endBotCall({ botKey: 'oracle::hermesbot' }), { ok: true, call_id: callId })
  assert.equal(a.last('call.ended').call_id, callId)
  assert.equal(a.last('call.ended').reason, 'ended_by_bot')
})
