// S28: the hub says WHEN the first TTS chunk left (greeting and replies) and explains every empty STT final
// with counts and times only. Fakes only; no text of what was said is ever in these lines.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { EMPTY_FINAL_LIST_MAX } from '../call-stats.mjs'
import { buildHub, fakeConn, pcmFrame, settle, startFreeCall } from './helpers.mjs'

const POOLS = { greeting: { tr: ['merhaba'], en: ['hi there'] }, 'greeting-resume': { tr: ['devam'], en: ['go on'] } }

test('the greeting logs one first-chunk line and stamps greeting.firstChunkAt and tts.firstChunkAt', async () => {
  const h = buildHub({ greetingPools: POOLS })
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  h.clock.advance(500)
  await settle()
  const lines = h.logs.filter((l) => l.startsWith('tts first chunk'))
  assert.equal(lines.length, 1)
  assert.match(lines[0], new RegExp(`call=${callId} kind=greeting reply=1 after_ms=\\d+ since_queued_ms=\\d+ at=\\d+`))
  const live = h.hub.stats().live[0].stats
  assert.equal(live.greeting.firstChunkAt, h.clock.now())
  assert.equal(live.tts.firstChunkAt, h.clock.now())
  assert.ok(!lines[0].includes('merhaba'), 'no spoken text in the line')
})

test('an empty final logs its audio length, frame count and times; the stats keep the durations (capped at 20)', async () => {
  const h = buildHub()
  h.audio.transcript = '   '
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  for (let round = 0; round < EMPTY_FINAL_LIST_MAX + 3; round += 1) {
    for (let i = 0; i < 5; i += 1) h.hub.handleBinary(a, pcmFrame(1, 1600)) // 5 frames x 100 ms of 16 kHz
    await h.hub.handleMessage(a, { type: 'audio.eos', call_id: callId, epoch: 1 })
    await settle()
    h.clock.advance(1000) // the uplink budget refills
  }
  const lines = h.logs.filter((l) => l.startsWith('stt empty final'))
  assert.equal(lines.length, EMPTY_FINAL_LIST_MAX + 3, 'one line per empty final')
  assert.match(lines[0], new RegExp(`call=${callId} utt=1 audio_ms=500 frames=5 first_frame_at=\\d+ eos_at=\\d+ final_at=\\d+`))
  assert.match(lines[1], /utt=2 /)
  const live = h.hub.stats().live[0].stats
  assert.equal(live.stt.emptyFinals, EMPTY_FINAL_LIST_MAX + 3)
  assert.equal(live.stt.emptyFinalMs.length, EMPTY_FINAL_LIST_MAX)
  assert.deepEqual(live.stt.emptyFinalMs.slice(0, 2), [500, 500])
})

test('a non-empty final is not logged as empty and does not touch the empty list', async () => {
  const h = buildHub()
  h.audio.transcript = 'merhaba'
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  h.hub.handleBinary(a, pcmFrame(1))
  await h.hub.handleMessage(a, { type: 'audio.eos', call_id: callId, epoch: 1 })
  await settle()
  assert.equal(h.logs.filter((l) => l.startsWith('stt empty final')).length, 0)
  assert.deepEqual(h.hub.stats().live[0].stats.stt.emptyFinalMs, [])
})
