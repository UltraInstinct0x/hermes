// The wire protocol and the pure call model: validation, closed error vocabulary, state machine, fencing.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  addParticipant,
  callSummary,
  checkEpoch,
  createCall,
  isFinal,
  removeParticipant,
  setOwner,
  transition,
} from '../call-machine.mjs'
import { ERRORS, decodeDown, decodeUp, encodeDown, encodeUp, errorFrame, parseClientMessage } from '../protocol.mjs'

const ID = '00000000-0000-4000-8000-000000000001'

test('parseClientMessage accepts every documented verb and refuses junk without echoing it', () => {
  const good = [
    { type: 'hello', proto: 1 },
    { type: 'call.list' },
    { type: 'call.start', bot_key: 'oracle::hermesbot', engine: 'free' },
    { type: 'call.start', bot_key: 'oracle::hermesbot' },
    { type: 'call.join', call_id: ID, since: 4 },
    { type: 'call.take', call_id: ID },
    { type: 'call.end', call_id: ID },
    { type: 'call.say_text', call_id: ID, text: 'hi' },
    { type: 'audio.eos', call_id: ID, epoch: 2 },
    { type: 'audio.barge_in', call_id: ID, epoch: 2 },
    { type: 'text.final', call_id: ID, epoch: 2, text: 'merhaba', said: 'merhaba' },
    { type: 'live.started', call_id: ID, epoch: 3 },
    { type: 'ping', id: 'p1' },
  ]
  for (const msg of good) assert.equal(parseClientMessage(JSON.stringify(msg)).ok, true, JSON.stringify(msg))
  const bad = [
    'not json',
    '[]',
    '{"type":"nope"}',
    '{"type":"hello","proto":2}',
    JSON.stringify({ type: 'call.start', bot_key: 'nokey' }),
    JSON.stringify({ type: 'call.start', bot_key: 'a::b', engine: 'paid' }),
    JSON.stringify({ type: 'call.join', call_id: '../../etc/passwd' }),
    JSON.stringify({ type: 'call.say_text', call_id: ID, text: '   ' }),
    JSON.stringify({ type: 'call.say_text', call_id: ID, text: 'x'.repeat(4001) }),
    JSON.stringify({ type: 'audio.eos', call_id: ID, epoch: -1 }),
    JSON.stringify({ type: 'audio.eos', call_id: ID, epoch: 1.5 }),
  ]
  for (const text of bad) {
    const res = parseClientMessage(text)
    assert.equal(res.ok, false, text)
    assert.ok(['bad_request', 'too_large'].includes(res.code))
  }
  assert.equal(parseClientMessage('x'.repeat(70 * 1024)).code, 'too_large')
})

test('every error is a code with one calm sentence; unknown codes become internal; detail never leaks', () => {
  for (const [code, message] of Object.entries(ERRORS)) assert.deepEqual(errorFrame(code), { type: 'error', code, message })
  assert.equal(errorFrame('weird').code, 'internal')
  const frame = errorFrame('unavailable', { id: 7, callId: ID, detail: 'ECONNREFUSED 127.0.0.1:19119 token=sk-secret' })
  assert.equal(JSON.stringify(frame).includes('ECONNREFUSED'), false)
  assert.equal(JSON.stringify(frame).includes('secret'), false)
  assert.equal(frame.id, 7)
  assert.equal(frame.call_id, ID)
  for (const m of Object.values(ERRORS)) assert.equal(/—|–/.test(m), false, 'no dashes in copy')
})

test('binary frames: uplink carries the epoch, downlink the reply id, malformed ones decode to null', () => {
  const pcm = Buffer.from([1, 0, 2, 0, 3, 0])
  const up = encodeUp(0x01020304, pcm)
  assert.equal(up[0], 0x01)
  assert.deepEqual(decodeUp(up), { epoch: 0x01020304, pcm })
  assert.deepEqual(decodeDown(encodeDown(9, pcm)), { replyId: 9, pcm })
  assert.equal(decodeUp(Buffer.from([0x01, 0, 0, 0])), null, 'too short')
  assert.equal(decodeUp(Buffer.from([0x02, 0, 0, 0, 1, 0, 0])), null, 'wrong tag')
  assert.equal(decodeUp(Buffer.from([0x01, 0, 0, 0, 1, 9])), null, 'odd PCM length')
  assert.equal(decodeUp(Buffer.alloc(70 * 1024)), null)
})

test('state machine: legal paths only, final states are final', () => {
  const call = createCall({ callId: ID, botKey: 'o::b', engine: 'free', voiceProfile: 'v', now: 1 })
  assert.equal(call.state, 'starting')
  assert.throws(() => transition(call, 'handover'), /illegal/)
  transition(call, 'active', null, 2)
  transition(call, 'handover', null, 3)
  transition(call, 'active', null, 4)
  transition(call, 'ended', 'ended_by_client', 5)
  assert.equal(isFinal(call), true)
  assert.deepEqual([call.ended_at, call.ended_reason], [5, 'ended_by_client'])
  for (const to of ['active', 'ended', 'failed', 'starting']) assert.throws(() => transition(call, to), /illegal/)
  const failed = createCall({ callId: ID, botKey: 'o::b', engine: 'free', voiceProfile: 'v', now: 1 })
  transition(failed, 'failed', 'open_failed', 2)
  assert.throws(() => transition(failed, 'active'), /illegal/)
})

test('owner_epoch: +1 on every change of owner, fences everyone else, never decreases', () => {
  const call = createCall({ callId: ID, botKey: 'o::b', engine: 'free', voiceProfile: 'v', now: 1 })
  const a = { clientId: 'A', kind: 'ios', label: 'a' }
  const b = { clientId: 'B', kind: 'pwa', label: 'b' }
  addParticipant(call, a, 1)
  addParticipant(call, b, 1)
  assert.deepEqual(setOwner(call, 'A'), { epoch: 1, previous: null, changed: true })
  assert.equal(checkEpoch(call, 'A', 1), 'ok')
  assert.equal(checkEpoch(call, 'B', 1), 'not_owner')
  assert.deepEqual(setOwner(call, 'A'), { epoch: 1, previous: 'A', changed: false })
  assert.deepEqual(setOwner(call, 'B'), { epoch: 2, previous: 'A', changed: true })
  assert.equal(checkEpoch(call, 'A', 1), 'not_owner')
  assert.equal(checkEpoch(call, 'B', 1), 'stale_epoch')
  assert.equal(checkEpoch(call, 'B', 2), 'ok')
  assert.equal(call.participants.get('A').role, 'listener')
  assert.equal(call.participants.get('A').audio_out, false)
  removeParticipant(call, 'B')
  assert.equal(call.owner_client_id, null)
  assert.equal(call.owner_epoch, 3, 'releasing the owner is a change too')
  assert.equal(checkEpoch(call, 'B', 3), 'not_owner')
  assert.throws(() => setOwner(call, 'ghost'), /not a participant/)
})

test('the summary every client may see has no text of what was said and no secrets', () => {
  const call = createCall({ callId: ID, botKey: 'o::b', engine: 'free', voiceProfile: 'v', now: 1 })
  addParticipant(call, { clientId: 'A', kind: 'ios', label: 'Owner phone' }, 1)
  setOwner(call, 'A')
  const summary = callSummary(call)
  assert.deepEqual(Object.keys(summary).sort(), [
    'bot_key', 'call_id', 'ended_at', 'ended_reason', 'engine', 'last_activity_at', 'owner_client_id', 'owner_epoch', 'participants', 'seq', 'started_at', 'state', 'bot_session_id', 'voice_session_id',
  ].sort())
  assert.equal(JSON.stringify(summary).includes('voice_profile'), false)
})
