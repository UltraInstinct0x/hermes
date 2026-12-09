// The call registry: lifecycle, takeover with owner_epoch fencing, fan-out, owner loss, limits, the
// GPT-Live handover. Fakes only: connections, gateway, audio sockets, clock.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { buildHub, fakeConn, pcmFrame, settle, startFreeCall } from './helpers.mjs'

const CALL = 'oracle::hermesbot'

test('start: the starter owns epoch 1, the call goes starting -> active, the voice chat is opened once', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  assert.match(callId, /^[0-9a-f-]{36}$/)
  const started = a.last('call.started')
  assert.equal(started.owner_epoch, 1)
  assert.equal(started.call.state, 'active')
  assert.equal(started.call.owner_client_id, 'devA00001')
  assert.equal(started.call.voice_session_id, 'voice-stored')
  assert.equal(h.gateway.calls.filter((c) => c.method === 'session.resume' && c.params.profile === 'hermesvoice').length, 1)
  const states = a.of('call.state').map((f) => f.call.state)
  assert.deepEqual([states[0], states.at(-1)], ['starting', 'active'])
})

test('every connected client sees call.state (so it can show "call in progress") but only participants get text', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const idle = fakeConn('devI00001', { kind: 'pwa' })
  h.hub.attach(idle)
  const callId = await startFreeCall(h, a)
  assert.equal(idle.last('call.state').call.call_id, callId)
  assert.equal(idle.last('call.state').you.role, null)
  await h.hub.handleMessage(a, { type: 'call.say_text', id: 's1', call_id: callId, text: 'merhaba' })
  await settle()
  assert.ok(a.of('call.transcript').some((f) => f.text === 'merhaba' && f.speaker === 'person'))
  assert.equal(idle.of('call.transcript').length, 0)
})

test('a second start for the same bot is refused with the existing call id (the client joins instead)', async () => {
  const h = buildHub()
  const callId = await startFreeCall(h, fakeConn('devA00001'))
  const b = fakeConn('devB00001')
  h.hub.attach(b)
  await h.hub.handleMessage(b, { type: 'call.start', id: 'x', bot_key: CALL, engine: 'free' })
  const err = b.last('error')
  assert.equal(err.code, 'call_exists')
  assert.equal(err.call_id, callId)
})

test('start refuses: no voice agent for the bot, another gateway, a failing voice chat; the failed call is recorded', async () => {
  const h = buildHub({ voiceAgents: {} })
  const a = fakeConn('devA00001')
  h.hub.attach(a)
  await h.hub.handleMessage(a, { type: 'call.start', id: '1', bot_key: CALL, engine: 'free' })
  assert.equal(a.last('error').code, 'unavailable')
  await h.hub.handleMessage(a, { type: 'call.start', id: '2', bot_key: 'mac::hermesbot', engine: 'free' })
  assert.equal(a.of('error').length >= 1, true)

  const g = buildHub()
  g.gateway.failMethods.add('profiles.list')
  const b = fakeConn('devB00001')
  g.hub.attach(b)
  await g.hub.handleMessage(b, { type: 'call.start', id: '3', bot_key: CALL, engine: 'free' })
  await settle()
  assert.equal(b.last('error').code, 'unavailable')
  assert.equal(b.last('error').message, 'The call could not be started right now.', 'a calm sentence, never the raw reason')
  assert.equal(b.last('call.state').call.state, 'failed')
  assert.equal(g.hub.stats().calls, 0)
  assert.equal(g.store.loadCalls()[0].state, 'failed')
})

test('join: a listener gets the recent transcript and the call state, and may type into the call', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  await h.hub.handleMessage(a, { type: 'call.say_text', id: 's1', call_id: callId, text: 'ilk cümle' })
  await settle()
  const b = fakeConn('devB00001', { kind: 'pwa' })
  h.hub.attach(b)
  await h.hub.handleMessage(b, { type: 'call.join', id: 'j', call_id: callId })
  const joined = b.last('call.joined')
  assert.equal(joined.you.role, 'listener')
  assert.ok(joined.events.some((e) => e.type === 'call.transcript' && e.text === 'ilk cümle'))
  assert.equal(a.last('call.state').call.participants.length, 2)
  await h.hub.handleMessage(b, { type: 'call.say_text', id: 's2', call_id: callId, text: 'ikinci cümle' })
  await settle()
  assert.ok(a.of('call.transcript').some((f) => f.text === 'ikinci cümle'), 'the owner sees what the listener typed')
})

test('join with since: only the events the client missed come back', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  await h.hub.handleMessage(a, { type: 'call.say_text', call_id: callId, text: 'bir' })
  await settle()
  const seq = a.of('call.transcript').at(-1).seq
  await h.hub.handleMessage(a, { type: 'call.say_text', call_id: callId, text: 'iki' })
  await settle()
  const b = fakeConn('devB00001')
  h.hub.attach(b)
  await h.hub.handleMessage(b, { type: 'call.join', call_id: callId, since: seq })
  const texts = b.last('call.joined').events.filter((e) => e.type === 'call.transcript').map((e) => e.text)
  assert.deepEqual(texts, ['iki'])
})

test('takeover: epoch goes up, the old owner is fenced out at once, the new owner drives', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const b = fakeConn('devB00001', { kind: 'pwa' })
  const callId = await startFreeCall(h, a)
  h.hub.attach(b)
  await h.hub.handleMessage(b, { type: 'call.take', id: 't', call_id: callId })
  const taken = b.last('call.taken')
  assert.equal(taken.owner_epoch, 2)
  assert.equal(taken.changed, true)
  assert.equal(a.last('call.state').you.role, 'listener')
  assert.equal(b.last('call.state').you.role, 'owner')
  assert.equal(a.last('call.handover').mode, 'switch')
  assert.equal(a.last('tts.stop').call_id, callId, 'the old owner is told to stop playing')

  // the old owner still streams under epoch 1: dropped, and told why
  h.hub.handleBinary(a, pcmFrame(1))
  assert.equal(a.last('error').code, 'not_owner')
  assert.equal(h.audio.sockets.length, 0, 'no STT socket was opened for fenced audio')
  // the new owner under a stale epoch is dropped too
  h.hub.handleBinary(b, pcmFrame(1))
  assert.equal(b.last('error').code, 'stale_epoch')
  assert.equal(b.last('error').owner_epoch, 2)
  assert.equal(h.audio.sockets.length, 0)
  // the new owner under the right epoch reaches the STT
  h.hub.handleBinary(b, pcmFrame(2))
  await settle()
  assert.equal(h.audio.sockets.filter((s) => s.kind === 'stt').length, 1)
})

test('taking a call you already own is a no-op with the same epoch', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  await h.hub.handleMessage(a, { type: 'call.take', id: 't', call_id: callId })
  assert.deepEqual([a.last('call.taken').owner_epoch, a.last('call.taken').changed], [1, false])
})

test('take on a call still starting is refused as not_ready', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  h.hub.attach(a)
  const start = h.hub.handleMessage(a, { type: 'call.start', id: 's', bot_key: CALL, engine: 'free' })
  const b = fakeConn('devB00001')
  h.hub.attach(b)
  const callId = a.last('call.state').call.call_id
  await h.hub.handleMessage(b, { type: 'call.take', id: 't', call_id: callId })
  assert.equal(b.last('error').code, 'not_ready')
  await start
})

test('the owner losing its socket keeps the call for the grace period, same epoch, then releases it', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const b = fakeConn('devB00001')
  const callId = await startFreeCall(h, a)
  h.hub.attach(b)
  await h.hub.handleMessage(b, { type: 'call.join', call_id: callId })

  // reconnect inside the grace period: the owner role and the epoch survive
  h.hub.detach(a)
  assert.equal(b.last('call.state').call.participants.find((p) => p.client_id === 'devA00001').connected, false)
  h.clock.advance(10_000)
  const a2 = fakeConn('devA00001')
  h.hub.attach(a2)
  assert.deepEqual(a2.last('hello.ok').yours, [{ call_id: callId, role: 'owner', owner_epoch: 1 }])
  await h.hub.handleMessage(a2, { type: 'call.join', call_id: callId })
  assert.equal(a2.last('call.joined').resumed, true)
  h.clock.advance(60_000)
  assert.equal(h.hub._ctx(callId).call.owner_client_id, 'devA00001', 'no release after a successful resume')

  // gone for longer than the grace period: released, epoch fenced, the call lives on with no owner
  h.hub.detach(a2)
  h.clock.advance(15_001)
  const call = h.hub._ctx(callId).call
  assert.equal(call.owner_client_id, null)
  assert.equal(call.owner_epoch, 2)
  assert.equal(call.state, 'active')
  // nobody picks it up: the call ends itself
  h.clock.advance(5 * 60_000 + 1)
  assert.equal(h.hub._ctx(callId), undefined)
  assert.equal(b.last('call.ended').reason, 'idle_timeout')
})

test('a newer connection of the same client replaces the older and inherits the call without a gap', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  const a2 = fakeConn('devA00001')
  h.hub.attach(a2)
  assert.deepEqual(a.closed, { code: 4009, reason: 'replaced' })
  h.hub.detach(a) // the old socket finally closes: must not drop the call membership
  assert.equal(h.hub._ctx(callId).call.owner_client_id, 'devA00001')
  assert.equal(h.hub._ctx(callId).call.participants.get('devA00001').connected, true)
  h.hub.handleBinary(a2, pcmFrame(1))
  await settle()
  assert.equal(h.audio.sockets.filter((s) => s.kind === 'stt').length, 1)
})

test('a listener that disconnects leaves at once; leave and end work for any participant', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const b = fakeConn('devB00001')
  const callId = await startFreeCall(h, a)
  h.hub.attach(b)
  await h.hub.handleMessage(b, { type: 'call.join', call_id: callId })
  h.hub.detach(b)
  assert.equal(a.last('call.state').call.participants.length, 1)
  const c = fakeConn('devC00001')
  h.hub.attach(c)
  await h.hub.handleMessage(c, { type: 'call.join', call_id: callId })
  await h.hub.handleMessage(c, { type: 'call.end', id: 'e', call_id: callId })
  assert.equal(a.last('call.ended').reason, 'ended_by_client')
  assert.equal(h.hub.stats().calls, 0)
  assert.equal(h.store.loadCalls()[0].state, 'ended')
})

test('a stranger (not a participant) cannot end or type into a call', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  const s = fakeConn('devS00001')
  h.hub.attach(s)
  await h.hub.handleMessage(s, { type: 'call.end', id: 'e', call_id: callId })
  await h.hub.handleMessage(s, { type: 'call.say_text', id: 't', call_id: callId, text: 'hi' })
  assert.deepEqual(s.of('error').map((e) => e.code), ['not_found', 'not_found'])
  assert.equal(h.hub.stats().calls, 1)
})

test('limits: calls, participants and connections are bounded', async () => {
  const h = buildHub({ hubOptions: { limits: { maxCalls: 1, maxParticipants: 2, maxConnections: 3 } }, voiceAgents: { [CALL]: 'hermesvoice', 'oracle::other': 'othervoice' } })
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  const b = fakeConn('devB00001')
  h.hub.attach(b)
  await h.hub.handleMessage(b, { type: 'call.start', id: 'x', bot_key: 'oracle::other', engine: 'free' })
  assert.equal(b.last('error').code, 'limit_reached', 'one call at a time in this configuration')
  await h.hub.handleMessage(b, { type: 'call.join', call_id: callId })
  const c = fakeConn('devC00001')
  h.hub.attach(c)
  await h.hub.handleMessage(c, { type: 'call.join', call_id: callId })
  assert.equal(c.last('error').code, 'limit_reached', 'a third participant does not fit')
  const d = fakeConn('devD00001')
  assert.deepEqual(h.hub.attach(d), { ok: false, code: 'limit_reached' })
})

test('uplink audio is rate limited: a flood is cut and the client is told once per second', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  await startFreeCall(h, a)
  let accepted = 0
  for (let i = 0; i < 400; i += 1) h.hub.handleBinary(a, pcmFrame(1, 1600)) // 100 ms frames, 40 s of audio in one instant
  await settle()
  const stt = h.audio.sockets.find((s) => s.kind === 'stt')
  accepted = stt.sent.filter((m) => Buffer.isBuffer(m)).length
  assert.ok(accepted < 400 && accepted > 0, `some frames passed, the flood did not (passed ${accepted})`)
  assert.equal(a.of('error').filter((e) => e.code === 'rate_limited').length, 1)
})

test('malformed audio frames are rejected, not forwarded', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  await startFreeCall(h, a)
  h.hub.handleBinary(a, Buffer.from([0x01, 0, 0, 0, 1, 7])) // odd PCM length
  h.hub.handleBinary(a, Buffer.from([0x09, 0, 0, 0, 1, 0, 0]))
  assert.equal(a.last('error').code, 'bad_request')
  assert.equal(h.audio.sockets.length, 0)
})

test('the gateway link dropping ends every call honestly', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  await startFreeCall(h, a)
  h.hub.gatewayLost()
  assert.equal(a.last('call.ended').reason, 'gateway_lost')
  assert.equal(h.hub.stats().calls, 0)
})

test('a call that runs past its maximum duration ends', async () => {
  const h = buildHub({ hubOptions: { maxCallMs: 60_000 } })
  const a = fakeConn('devA00001')
  await startFreeCall(h, a)
  h.clock.advance(60_001)
  assert.equal(a.last('call.ended').reason, 'max_duration')
})

test('a slow consumer (socket buffer over the cap) is dropped, not buffered without bound', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  await startFreeCall(h, a)
  a.bufferedAmount = 10 * 1024 * 1024
  await h.hub.handleMessage(a, { type: 'ping', id: 'p' })
  assert.equal(a.closed.code, 1013)
})

// --------------------------------------------------------------- GPT-Live: owner-bound, handed over by restart

test('live engine: a registry entry only; takeover is end-and-restart with history, confirmed by live.started', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001', { kind: 'desktop' })
  const b = fakeConn('devB00001')
  h.hub.attach(a)
  await h.hub.handleMessage(a, { type: 'call.start', id: 's', bot_key: CALL, engine: 'live' })
  const callId = a.last('call.started').call_id
  assert.equal(a.last('call.started').call.state, 'active')
  assert.equal(h.gateway.calls.length, 0, 'a live call never touches the gateway through the hub')

  await h.hub.handleMessage(a, { type: 'live.transcript', call_id: callId, epoch: 1, speaker: 'person', row_id: 'r1', text: 'selam', final: true })
  await h.hub.handleMessage(a, { type: 'live.transcript', call_id: callId, epoch: 1, speaker: 'voice', row_id: 'r2', text: 'merhaba', final: true })
  await h.hub.handleMessage(a, { type: 'live.transcript', call_id: callId, epoch: 1, speaker: 'voice', row_id: 'r3', text: 'yarım', final: false })

  h.hub.attach(b)
  await h.hub.handleMessage(b, { type: 'call.take', id: 't', call_id: callId })
  const handover = b.last('call.handover')
  assert.equal(handover.mode, 'restart')
  assert.equal(handover.owner_epoch, 2)
  assert.deepEqual(handover.history, [
    { role: 'user', text: 'selam' },
    { role: 'assistant', text: 'merhaba' },
  ])
  assert.equal(b.last('call.state').call.state, 'handover')
  // the old owner may not report any more
  await h.hub.handleMessage(a, { type: 'live.transcript', call_id: callId, epoch: 1, speaker: 'person', row_id: 'r4', text: 'late', final: true })
  assert.equal(a.last('error').code, 'not_owner')
  await h.hub.handleMessage(b, { type: 'live.started', call_id: callId, epoch: 2 })
  assert.equal(b.last('call.state').call.state, 'active')
})

test('live handover that is never confirmed ends the call', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001', { kind: 'desktop' })
  const b = fakeConn('devB00001')
  h.hub.attach(a)
  await h.hub.handleMessage(a, { type: 'call.start', id: 's', bot_key: CALL, engine: 'live' })
  const callId = a.last('call.started').call_id
  h.hub.attach(b)
  await h.hub.handleMessage(b, { type: 'call.take', id: 't', call_id: callId })
  h.clock.advance(30_001)
  assert.equal(b.last('call.ended').reason, 'handover_timeout')
})

test('live.started outside a handover is refused', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  h.hub.attach(a)
  await h.hub.handleMessage(a, { type: 'call.start', id: 's', bot_key: CALL, engine: 'live' })
  await h.hub.handleMessage(a, { type: 'live.started', call_id: a.last('call.started').call_id, epoch: 1 })
  assert.equal(a.last('error').code, 'not_ready')
})

test('the same device coming back after the grace gets its ownerless call back at once, with a fresh epoch', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  h.hub.detach(a)
  h.clock.advance(15_001) // grace over: ownerless, epoch 2
  assert.equal(h.hub._ctx(callId).call.owner_client_id, null)
  const greetingBefore = JSON.stringify(h.hub.stats().live[0].stats.greeting)
  const a2 = fakeConn('devA00001')
  h.hub.attach(a2)
  const call = h.hub._ctx(callId).call
  assert.equal(call.owner_client_id, 'devA00001')
  assert.equal(call.owner_epoch, 3)
  h.clock.advance(5_000)
  assert.equal(JSON.stringify(h.hub.stats().live[0].stats.greeting), greetingBefore, 'a reclaim never greets again')
  assert.deepEqual(a2.last('hello.ok').yours, [{ call_id: callId, role: 'owner', owner_epoch: 3 }])
  assert.equal(h.hub.stats().live[0].stats.owner.reclaimed, 1)
  assert.equal(h.hub.stats().live[0].stats.owner.lost, 1)
  h.clock.advance(10 * 60_000)
  assert.ok(h.hub._ctx(callId), 'owned again: no idle end')
  h.hub.handleBinary(a2, pcmFrame(3))
  await settle()
  assert.equal(h.audio.sockets.filter((s) => s.kind === 'stt').length, 1, 'the reclaimed epoch carries audio')
})

test('a device that is not the lost owner does not reclaim, and a call another device took is never stolen back', async () => {
  const h = buildHub()
  const a = fakeConn('devA00001')
  const callId = await startFreeCall(h, a)
  h.hub.detach(a)
  h.clock.advance(15_001)
  const other = fakeConn('devB00001')
  h.hub.attach(other)
  assert.equal(h.hub._ctx(callId).call.owner_client_id, null, 'another device only gets the call by asking')
  await h.hub.handleMessage(other, { type: 'call.take', id: 't', call_id: callId })
  const a2 = fakeConn('devA00001')
  h.hub.attach(a2)
  assert.equal(h.hub._ctx(callId).call.owner_client_id, 'devB00001', 'the lost owner does not steal it back')
  assert.deepEqual(a2.last('hello.ok').yours, [])
})

test('an ownerless call with nobody attached ends after a minute, one with a listener attached after five', async () => {
  const alone = buildHub()
  const a = fakeConn('devA00001')
  const aloneId = await startFreeCall(alone, a)
  alone.hub.detach(a)
  alone.clock.advance(15_001)
  alone.clock.advance(59_000)
  assert.ok(alone.hub._ctx(aloneId), 'not yet')
  alone.clock.advance(2_000)
  assert.equal(alone.hub._ctx(aloneId), undefined)
  assert.ok(alone.store.readEvents(aloneId, { since: 0 }).some((e) => e.type === 'call.ended' && e.reason === 'ownerless_timeout'))

  const watched = buildHub()
  const w = fakeConn('devA00001')
  const b = fakeConn('devB00001')
  const watchedId = await startFreeCall(watched, w)
  watched.hub.attach(b)
  await watched.hub.handleMessage(b, { type: 'call.join', call_id: watchedId })
  watched.hub.detach(w)
  watched.clock.advance(15_001 + 4 * 60_000)
  assert.ok(watched.hub._ctx(watchedId), 'a listener may pick it up: the long wait')
  watched.clock.advance(61_000)
  assert.equal(watched.hub._ctx(watchedId), undefined)
})
