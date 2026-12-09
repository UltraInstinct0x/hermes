// 2026-10-14: the voice agent hung up through end_call and the call closed before its goodbye had finished playing. A hang-up by the bot
// (graceful) waits for its own last words: synthesis first, then what the phone still has to play. The owner's End button stays immediate.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { buildHub, fakeConn, settle, startFreeCall } from './helpers.mjs'

const VOICE = 'rt-hermesvoice'
const ev = (type, session_id, payload = {}) => ({ type, session_id, payload })

async function speakingCall(h) {
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  await h.hub.handleMessage(a, { type: 'text.final', call_id: callId, epoch: 1, text: 'görüşürüz' })
  await settle()
  h.hub.handleGatewayEvent(ev('message.start', VOICE))
  h.hub.handleGatewayEvent(ev('message.delta', VOICE, { text: 'Görüşürüz, kendine iyi bak.' }))
  await settle()
  return { a, callId }
}

test('a bot hang-up right after it spoke is deferred, then the call ends with reason ended_by_bot', async () => {
  const h = buildHub()
  const { a, callId } = await speakingCall(h)
  const result = h.hub.endBotCall({ botKey: 'oracle::hermesbot', graceful: true })
  assert.deepEqual(result, { ok: true, call_id: callId, ending: 'after_speech' })
  assert.equal(a.of('call.ended').length, 0, 'not yet: the goodbye may still be playing')
  h.clock.advance(3000)
  assert.equal(a.last('call.ended').reason, 'ended_by_bot')
})

test('the wait is bounded: a stuck synthesis does not keep the call open forever', async () => {
  const h = buildHub()
  const { a, callId } = await speakingCall(h)
  h.hub._ctx(callId).playing = 1 // synthesis that never reports its end
  h.hub.endBotCall({ botKey: 'oracle::hermesbot', graceful: true })
  h.clock.advance(15_000)
  assert.equal(a.last('call.ended').reason, 'ended_by_bot')
})

test('a bot that is not speaking hangs up at once, and the plain (non graceful) end is always immediate', async () => {
  const quiet = buildHub()
  const a = fakeConn('devA00001')
  await startFreeCall(quiet, a)
  quiet.clock.advance(60_000)
  assert.equal(quiet.hub.endBotCall({ botKey: 'oracle::hermesbot', graceful: true }).ending, undefined)
  assert.equal(a.last('call.ended').reason, 'ended_by_bot')

  const h = buildHub()
  const { a: b } = await speakingCall(h)
  h.hub.endBotCall({ botKey: 'oracle::hermesbot' })
  assert.equal(b.last('call.ended').reason, 'ended_by_bot', 'no grace unless asked')
})
