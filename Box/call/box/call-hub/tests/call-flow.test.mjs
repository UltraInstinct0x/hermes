// The call end to end with the REAL voice agent (electron/voice-agent.mjs, shared, not forked) over a fake
// gateway and fake audio sockets: mic PCM -> STT -> voice agent -> voice.delegate -> bot chat (exactly
// once) -> bot reply -> speech -> PCM down to the owner. No network, no real audio.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { decodeDown, encodeUp } from '../protocol.mjs'
import { buildHub, fakeConn, pcmFrame, settle, startFreeCall } from './helpers.mjs'

const VOICE = 'rt-hermesvoice'
const BOT = 'rt-hermesbot'
const ev = (type, session_id, payload = {}, seq) => ({ type, session_id, payload, ...(seq === undefined ? {} : { seq }) })

async function callWithTwoClients(h) {
  const a = fakeConn('devA00001', { kind: 'desktop' })
  const b = fakeConn('devB00001', { kind: 'ios' })
  const callId = await startFreeCall(h, a)
  h.hub.attach(b)
  await h.hub.handleMessage(b, { type: 'call.join', call_id: callId })
  a.clear()
  b.clear()
  return { a, b, callId }
}

test('mic audio becomes an utterance for the voice agent; eos first, the final text is what the agent hears', async () => {
  const h = buildHub()
  h.audio.transcript = 'bugün hava nasıl'
  const { a, b, callId } = await callWithTwoClients(h)
  for (let i = 0; i < 5; i += 1) h.hub.handleBinary(a, pcmFrame(1))
  await settle()
  const stt = h.audio.sockets.find((s) => s.kind === 'stt')
  assert.deepEqual(stt.sent[0], { sample_rate: 16000 }, 'header first, as the gateway expects')
  assert.equal(stt.sent.filter(Buffer.isBuffer).length, 5)
  stt.serverSend({ type: 'partial', text: 'bugün' })
  assert.equal(a.last('call.transcript').text, 'bugün')
  assert.equal(a.last('call.transcript').final, false)
  assert.equal(b.last('call.transcript').row_id, 'partial', 'listeners follow the partial too')

  await h.hub.handleMessage(a, { type: 'audio.eos', call_id: callId, epoch: 1 })
  await settle()
  assert.deepEqual(stt.sent.at(-1), { eos: true })
  const heard = h.gateway.voicePrompts()
  assert.equal(heard.length, 1)
  assert.match(heard[0].params.text, /bugün hava nasıl$/)
  for (const c of [a, b]) assert.ok(c.of('call.transcript').some((f) => f.speaker === 'person' && f.final && f.text === 'bugün hava nasıl'))
})

test('the voice agent speaks: whole sentences go to the TTS and PCM reaches the OWNER only', async () => {
  const h = buildHub()
  const { a, b, callId } = await callWithTwoClients(h)
  await h.hub.handleMessage(a, { type: 'text.final', call_id: callId, epoch: 1, text: 'selam' })
  await settle()
  h.hub.handleGatewayEvent(ev('message.start', VOICE))
  h.hub.handleGatewayEvent(ev('message.delta', VOICE, { text: 'Merhaba, nasılsın.' }))
  h.hub.handleGatewayEvent(ev('message.delta', VOICE, { text: ' Bir yarım cüm' }))
  await settle()
  const tts = h.audio.sockets.filter((s) => s.kind === 'tts')
  assert.equal(tts.length, 1, 'only the finished sentence is spoken; the half sentence waits')
  assert.deepEqual(tts[0].sent, [{ text: 'Merhaba, nasılsın.', done: true }])
  assert.equal(a.last('tts.start').sample_rate, 24000)
  assert.equal(a.binary.length, 1)
  assert.deepEqual(decodeDown(a.binary[0]).pcm, Buffer.from([1, 0, 2, 0]))
  assert.equal(a.last('tts.end').call_id, callId)
  assert.equal(b.binary.length, 0, 'a listener gets text, not audio')
  assert.ok(b.of('call.transcript').some((f) => f.speaker === 'voice' && /Merhaba/.test(f.text)))

  h.hub.handleGatewayEvent(ev('message.delta', VOICE, { text: 'ası bitti.' }))
  h.hub.handleGatewayEvent(ev('message.complete', VOICE, { text: '' }))
  await settle()
  assert.equal(h.audio.sockets.filter((s) => s.kind === 'tts').length, 2)
  assert.equal(h.audio.sockets.filter((s) => s.kind === 'tts')[1].sent[0].text, (' Bir yarım cüm' + 'ası bitti.').trim())
})

test('a delegation reaches the bot chat EXACTLY ONCE even with two clients attached and a replayed event', async () => {
  const h = buildHub()
  const { a, b, callId } = await callWithTwoClients(h)
  await h.hub.handleMessage(a, { type: 'text.final', call_id: callId, epoch: 1, text: 'raporu hazırla' })
  await settle()
  const delegate = (seq) => ev('voice.delegate', VOICE, { prompt: 'Raporu hazırla', delivery: 'summarize', kind: 'working', lang: 'tr' }, seq)
  assert.equal(h.hub.handleGatewayEvent(delegate(41)), true)
  await settle()
  assert.equal(h.gateway.submits().length, 1)
  assert.match(h.gateway.submits()[0].params.text, /^Raporu hazırla\n\n\[Voice call is live\./)

  // the gateway replays the same event after a reconnect, and a second participant joins: still one
  h.hub.handleGatewayEvent(delegate(41))
  const c = fakeConn('devC00001')
  h.hub.attach(c)
  await h.hub.handleMessage(c, { type: 'call.join', call_id: callId })
  h.hub.handleGatewayEvent(delegate(41))
  await settle()
  assert.equal(h.gateway.submits().length, 1, 'no double submit')
  assert.ok(h.logs.some((l) => /duplicate voice\.delegate dropped/.test(l)))

  // a different event (new seq) is a new delegation
  await h.hub.handleMessage(a, { type: 'text.final', call_id: callId, epoch: 1, text: 'bir de özet' })
  await settle()
  h.hub.handleGatewayEvent(delegate(57))
  await settle()
  assert.equal(h.gateway.submits().length, 2)
  // every participant saw the delegation row, the claim itself stays server-side
  for (const client of [a, b]) assert.ok(client.of('call.delegation').length >= 1)
  assert.equal(a.of('call.delegation.claimed').length, 0)
})

test('without a seq, an identical delegation inside the window is one, and the same ask later is a new one', async () => {
  const h = buildHub()
  const { a, callId } = await callWithTwoClients(h)
  await h.hub.handleMessage(a, { type: 'text.final', call_id: callId, epoch: 1, text: 'x' })
  await settle()
  const d = () => ev('voice.delegate', VOICE, { prompt: 'Aynı iş', delivery: 'summarize' })
  h.hub.handleGatewayEvent(d())
  h.hub.handleGatewayEvent(d())
  await settle()
  assert.equal(h.gateway.submits().length, 1)
  h.clock.advance(6000)
  await h.hub.handleMessage(a, { type: 'text.final', call_id: callId, epoch: 1, text: 'y' })
  await settle()
  h.hub.handleGatewayEvent(d())
  await settle()
  assert.equal(h.gateway.submits().length, 2)
})

test('the bot reply is spoken to the owner as it streams (relay), and a failed submit is handed back, not lost', async () => {
  const h = buildHub()
  const { a, callId } = await callWithTwoClients(h)
  await h.hub.handleMessage(a, { type: 'text.final', call_id: callId, epoch: 1, text: 'ne var ne yok' })
  await settle()
  h.hub.handleGatewayEvent(ev('voice.delegate', VOICE, { prompt: 'Durumu söyle', delivery: 'speak_full' }, 1))
  await settle()
  h.hub.handleGatewayEvent(ev('message.start', BOT))
  h.hub.handleGatewayEvent(ev('message.delta', BOT, { text: 'Her şey yolunda.' }))
  h.hub.handleGatewayEvent(ev('message.complete', BOT, { text: 'Her şey yolunda.' }))
  await settle()
  const spoken = h.audio.sockets.filter((s) => s.kind === 'tts').map((s) => s.sent[0].text)
  assert.ok(spoken.includes('Her şey yolunda.'), JSON.stringify(spoken))

  // a bot chat that cannot take the message: the voice agent is told (hand-back prompt), nothing silently vanishes
  h.gateway.failBotSubmit = true
  await h.hub.handleMessage(a, { type: 'text.final', call_id: callId, epoch: 1, text: 'bir daha' })
  await settle()
  const before = h.gateway.voicePrompts().length
  h.hub.handleGatewayEvent(ev('voice.delegate', VOICE, { prompt: 'Başarısız iş' }, 2))
  await settle()
  const handBack = h.gateway.voicePrompts().slice(before).map((c) => c.params.text)
  assert.ok(handBack.some((t) => t.startsWith('[your result]') && /could not get that started/.test(t)), JSON.stringify(handBack))
})

test('barge-in stops the speech at once (tts.stop), drops the queue and interrupts the voice agent', async () => {
  const h = buildHub()
  const { a, callId } = await callWithTwoClients(h)
  await h.hub.handleMessage(a, { type: 'text.final', call_id: callId, epoch: 1, text: 'anlat' })
  await settle()
  h.hub.handleGatewayEvent(ev('message.start', VOICE))
  h.hub.handleGatewayEvent(ev('message.delta', VOICE, { text: 'Bir. İki. Üç.' }))
  await h.hub.handleMessage(a, { type: 'audio.barge_in', call_id: callId, epoch: 1 })
  await settle()
  assert.equal(a.last('tts.stop').call_id, callId)
  assert.ok(h.gateway.calls.some((c) => c.method === 'session.interrupt' && c.params.session_id === VOICE))
  const stopped = a.frames.length
  // late chunks of a stopped sentence never reach the client
  for (const s of h.audio.sockets.filter((x) => x.kind === 'tts')) s.emit('message', Buffer.from([9, 9]), true)
  assert.equal(a.binary.length <= 1, true)
  assert.equal(a.frames.length, stopped)
})

test('a takeover drops the old owner\'s half-said utterance and its half-played speech', async () => {
  const h = buildHub()
  const { a, b, callId } = await callWithTwoClients(h)
  h.hub.handleBinary(a, pcmFrame(1))
  await settle()
  const stt = h.audio.sockets.find((s) => s.kind === 'stt')
  await h.hub.handleMessage(b, { type: 'call.take', call_id: callId })
  assert.equal(stt.closed, true, 'the old epoch\'s STT socket was closed')
  assert.equal(h.gateway.voicePrompts().length, 0, 'what the old owner half said is never submitted')
})

test('a clarify question of the voice agent is shown to everyone, spoken, and answerable from any participant', async () => {
  const h = buildHub()
  const { a, b, callId } = await callWithTwoClients(h)
  await h.hub.handleMessage(a, { type: 'text.final', call_id: callId, epoch: 1, text: 'planla' })
  await settle()
  const consumed = h.hub.handleGatewayRequest({ id: 'srq-1', method: 'clarify', params: { session_id: VOICE, questions: [{ qid: 'q1', question: 'Hangi gün?', choices: ['Pazartesi', 'Salı'] }] } })
  assert.equal(consumed, true)
  for (const c of [a, b]) assert.deepEqual(c.last('call.clarify').questions.map((q) => q.qid), ['q1'])
  await settle()
  assert.ok(h.audio.sockets.some((s) => s.kind === 'tts' && /Hangi gün/.test(s.sent[0].text)))
  await h.hub.handleMessage(b, { type: 'call.clarify.answer', call_id: callId, request_id: 'srq-1', question_id: 'q1', answer: 'Salı' })
  assert.ok(h.gateway.calls.some((c) => c.method === 'clarify.lock' && c.params.answer === 'Salı'))
  assert.equal(a.last('call.clarify.done').request_id, 'srq-1')
  // a clarify of some other session is not ours
  assert.equal(h.hub.handleGatewayRequest({ id: 'srq-2', method: 'clarify', params: { session_id: 'other', questions: [{ qid: 'q', question: 'x' }] } }), false)
})

test('events of unrelated sessions are not consumed', async () => {
  const h = buildHub()
  await callWithTwoClients(h)
  assert.equal(h.hub.handleGatewayEvent(ev('message.delta', 'some-other-session', { text: 'x' })), false)
})

test('an STT that cannot be reached tells the owner calmly and the call stays up', async () => {
  const h = buildHub()
  const { a, callId } = await callWithTwoClients(h)
  h.audio.failConnect = true
  h.hub.handleBinary(a, encodeUp(1, Buffer.alloc(640)))
  await settle()
  assert.equal(a.last('error').code, 'unavailable')
  assert.equal(h.hub._ctx(callId).call.state, 'active')
})
