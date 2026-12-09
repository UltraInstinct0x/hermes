// Standby: the owner went quiet or asked for quiet. The call stays open; the hub drops every final transcript that has no wake
// word (nothing reaches the voice agent, nothing is spoken), a wake word brings it back, and it never ends a call by itself.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { createCallBrain } from '../call-brain.mjs'
import { foldTokens, hasWakeWord, parseWakeWords, wakePatterns } from '../hub.mjs'
import { STANDBY_FRAME_TYPES, validateStandbyFrame } from '../protocol.mjs'
import { STANDBY_PATH, createHubServer, loadConfig } from '../server.mjs'
import { buildHub, fakeAudioNetwork, fakeConn, fakeGateway, pcmFrame, settle, startFreeCall, tmpDir } from './helpers.mjs'

const BOT = 'oracle::hermesbot'
const VOICE = 'rt-hermesvoice'
const ev = (type, payload = {}) => ({ type, session_id: VOICE, payload })

/** The owner says `text` (one utterance: audio, then end of speech). */
async function ownerSays(h, conn, callId, text) {
  h.audio.transcript = text
  h.hub.handleBinary(conn, pcmFrame(1))
  await h.hub.handleMessage(conn, { type: 'audio.eos', call_id: callId, epoch: 1 })
  await settle()
}

async function callInStandby(options = {}) {
  const h = buildHub(options)
  const owner = fakeConn('devOwn001')
  const callId = await startFreeCall(h, owner)
  assert.deepEqual(h.hub.standby({ botKey: BOT, on: true }), { ok: true, call_id: callId })
  return { h, owner, callId }
}

test('foldTokens and hasWakeWord: whole folded tokens, never substrings of other words', () => {
  assert.deepEqual(foldTokens('Hermes Bot, İyi misin?'), ['hermes', 'bot', 'iyi', 'misin'])
  const patterns = wakePatterns(['hermesbot', 'hermes', 'hey hermes', 'Hermes Bot'])
  for (const yes of ['Hermes', 'hermes bot beni duyuyor musun', 'hey hermes', 'HermesBot', 'tamam hermes, devam et', "Hermes'im"]) assert.equal(hasWakeWord(yes, patterns), true, yes)
  for (const no of ['hermesten bahsediyorum', 'ahermes', 'her mes', 'merhaba nasılsın', '']) assert.equal(hasWakeWord(no, patterns), false, no)
  assert.deepEqual(parseWakeWords(' Atlas, , jarvis '), ['Atlas', 'jarvis'])
})

test('standby drops a final transcript without a wake word: nothing is submitted, spoken or shown', async () => {
  const { h, owner, callId } = await callInStandby()
  assert.equal(owner.last('call.standby').on, true)
  assert.equal(validateStandbyFrame(owner.last('call.standby')), true)
  const submitted = h.gateway.voicePrompts().length
  const spoken = h.audio.sockets.filter((s) => s.kind === 'tts').length
  owner.clear()
  await ownerSays(h, owner, callId, 'bugün hava nasıl olacak')
  assert.equal(h.gateway.voicePrompts().length, submitted, 'the voice agent heard nothing')
  assert.equal(h.audio.sockets.filter((s) => s.kind === 'tts').length, spoken, 'no filler, no speech')
  assert.equal(owner.of('call.transcript').length, 0, 'not shown, not in the transcript')
  assert.ok(!h.hub._ctx(callId).ring.some((e) => e.type === 'call.transcript' && /hava/.test(e.text ?? '')))
  assert.equal(h.hub._ctx(callId).call.state, 'active', 'standby never ends the call')
})

test('a wake word resumes the call and the utterance is submitted as normal', async () => {
  const { h, owner, callId } = await callInStandby()
  await ownerSays(h, owner, callId, 'Hermes, bugün hava nasıl')
  assert.equal(owner.last('call.standby').on, false)
  const prompts = h.gateway.voicePrompts()
  assert.equal(prompts.length, 1)
  assert.match(prompts[0].params.text, /Hermes, bugün hava nasıl/, 'the wake word stays in the text')
  assert.equal(h.hub._ctx(callId).standby, false)
  await ownerSays(h, owner, callId, 'bir de yarın')
  assert.equal(h.gateway.voicePrompts().length, 2, 'awake: later utterances go through')
})

test('whole-token matching: hermesten does not wake the call', async () => {
  const { h, owner, callId } = await callInStandby()
  await ownerSays(h, owner, callId, 'hermesten bahsediyordum')
  assert.equal(h.gateway.voicePrompts().length, 0)
  assert.equal(h.hub._ctx(callId).standby, true)
})

test('the bot id and HERMES_BOT_WAKE_WORDS wake it too; a word that is not configured does not', async () => {
  const { h, owner, callId } = await callInStandby({ hubOptions: { wakeWords: parseWakeWords('Atlas, merhaba dostum') } })
  await ownerSays(h, owner, callId, 'jarvis orada mısın')
  assert.equal(h.hub._ctx(callId).standby, true)
  await ownerSays(h, owner, callId, 'atlas orada mısın')
  assert.equal(h.hub._ctx(callId).standby, false)
  h.hub.standby({ botKey: BOT, on: true })
  await ownerSays(h, owner, callId, 'Merhaba, dostum')
  assert.equal(h.hub._ctx(callId).standby, false)
  h.hub.standby({ botKey: BOT, on: true })
  await ownerSays(h, owner, callId, 'hermesbot')
  assert.equal(h.hub._ctx(callId).standby, false, 'the profile id, folded')
})

test('loadConfig reads HERMES_BOT_WAKE_WORDS as a comma list', () => {
  assert.deepEqual(loadConfig({ HERMES_HOME: '/h', HERMES_BOT_WAKE_WORDS: 'Atlas, jarvis' }).wakeWords, ['Atlas', 'jarvis'])
  assert.deepEqual(loadConfig({ HERMES_HOME: '/h' }).wakeWords, [])
})

test('the bot own line does not wake it: a wake word heard while it is still speaking is ignored', async () => {
  const { h, owner, callId } = await callInStandby()
  h.hub._ctx(callId).playing = 1
  await ownerSays(h, owner, callId, 'Hermes')
  assert.equal(h.hub._ctx(callId).standby, true)
  h.hub._ctx(callId).playing = 0
  await ownerSays(h, owner, callId, 'Hermes')
  assert.equal(h.hub._ctx(callId).standby, false)
})

test('entering standby lets the line being said finish, then the agent stays silent; waking restores speech', async () => {
  const h = buildHub()
  const owner = fakeConn('devOwn001')
  const callId = await startFreeCall(h, owner)
  await h.hub.handleMessage(owner, { type: 'text.final', call_id: callId, epoch: 1, text: 'sessiz ol' })
  await settle()
  const ttsLines = () => h.audio.sockets.filter((s) => s.kind === 'tts').map((s) => s.sent[0].text)
  h.hub.handleGatewayEvent(ev('message.start'))
  h.hub.handleGatewayEvent(ev('message.delta', { text: 'Tamam, buradayım, adımı söylersen devam ederim' }))
  await settle()
  assert.deepEqual(ttsLines(), [], 'the unfinished line has not been handed to speech yet')
  h.hub.standby({ botKey: BOT, on: true })
  await settle()
  assert.deepEqual(ttsLines(), ['Tamam, buradayım, adımı söylersen devam ederim'], 'the line that was started is finished')
  h.hub.handleGatewayEvent(ev('message.delta', { text: '. Başka bir şey daha.' }))
  h.hub.handleGatewayEvent(ev('message.complete', { text: '' }))
  await settle()
  assert.equal(ttsLines().length, 1, 'nothing more is spoken in standby')
  h.hub.standby({ botKey: BOT, on: false })
  h.hub.handleGatewayEvent(ev('message.start'))
  h.hub.handleGatewayEvent(ev('message.delta', { text: 'Yine buradayım.' }))
  await settle()
  assert.equal(ttsLines().at(-1), 'Yine buradayım.')
})

test('typed text from the owner ends standby (he is clearly here)', async () => {
  const { h, owner, callId } = await callInStandby()
  await h.hub.handleMessage(owner, { type: 'text.final', call_id: callId, epoch: 1, text: 'merhaba' })
  assert.equal(h.hub._ctx(callId).standby, false)
  assert.equal(owner.last('call.standby').on, false)
})

test('a joiner and a taker get the current standby state right after call.joined and call.taken; an awake call sends none', async () => {
  const { h, callId } = await callInStandby()
  const late = fakeConn('devLat001')
  h.hub.attach(late)
  await h.hub.handleMessage(late, { type: 'call.join', id: 'j', call_id: callId })
  const tail = late.frames.slice(late.frames.findIndex((f) => f.type === 'call.joined'))
  assert.deepEqual(tail.map((f) => f.type).filter((t) => t === 'call.joined' || t === 'call.standby'), ['call.joined', 'call.standby'])
  const frame = tail.find((f) => f.type === 'call.standby')
  assert.deepEqual([frame.on, validateStandbyFrame(frame)], [true, true])
  const taker = fakeConn('devTak001')
  h.hub.attach(taker)
  await h.hub.handleMessage(taker, { type: 'call.take', id: 't', call_id: callId })
  assert.equal(taker.last('call.standby').on, true)

  h.hub.standby({ botKey: BOT, on: false })
  assert.equal(late.last('call.standby').on, false, 'participants hear about it live')
  const after = fakeConn('devAft001')
  h.hub.attach(after)
  await h.hub.handleMessage(after, { type: 'call.join', id: 'j2', call_id: callId })
  assert.equal(after.last('call.joined').events.filter((e) => e.type === 'call.standby').at(-1).on, false, 'the event replay ends on the off')
  assert.equal(after.of('call.standby').length, 0, 'no standalone frame for an awake call')
})

test('hub.standby: not_found without a live call, idempotent, and the max-duration timer still ends a call in standby', async () => {
  const h = buildHub()
  assert.deepEqual(h.hub.standby({ botKey: BOT, on: true }), { ok: false, code: 'not_found' })
  const owner = fakeConn('devOwn001')
  await startFreeCall(h, owner)
  h.hub.standby({ botKey: BOT, on: true })
  h.hub.standby({ botKey: BOT, on: true })
  assert.equal(owner.of('call.standby').length, 1, 'one frame per change')
  h.clock.advance(4 * 3_600_000 + 1000)
  assert.equal(owner.last('call.ended').reason, 'max_duration')
  assert.deepEqual(h.hub.standby({ botKey: BOT, on: true }), { ok: false, code: 'not_found' })
})

test('the frame schema', () => {
  assert.deepEqual([...STANDBY_FRAME_TYPES], ['call.standby'])
  const id = '11111111-2222-4333-8444-555555555555'
  assert.equal(validateStandbyFrame({ type: 'call.standby', call_id: id, on: false, at: 1 }), true)
  assert.equal(validateStandbyFrame({ type: 'call.standby', call_id: id, on: 'yes', at: 1 }), false)
  assert.equal(validateStandbyFrame({ type: 'call.standby', call_id: 'nope', on: true, at: 1 }), false)
  assert.equal(validateStandbyFrame({ type: 'call.display', call_id: id, on: true, at: 1 }), false)
})

async function startServer() {
  const secret = 'e'.repeat(48)
  const gateway = fakeGateway()
  const audio = fakeAudioNetwork()
  const config = { ...loadConfig({ HERMES_HOME: tmpDir('hub-standby-home-'), HERMES_BOT_VOICE_AGENTS: '' }), port: 0, gatewayId: 'oracle', voiceAgents: { [BOT]: 'hermesvoice' }, greeting: false }
  const app = createHubServer({
    config,
    secret,
    log: () => {},
    connectAudio: audio.connect,
    brainFactory: ({ botKey, voiceProfile, ledger, sinks, identity, opener }) => createCallBrain({ botKey, voiceProfile, gateway, ledger, sinks, identity, opener, log: {} }),
  })
  const addr = await app.listen(0)
  const post = async (body, headers = { 'x-hermes-hub-secret': secret }, method = 'POST') => {
    const res = await fetch(`http://127.0.0.1:${addr.port}${STANDBY_PATH}`, { method, headers: { 'content-type': 'application/json', ...headers }, body: method === 'GET' ? undefined : typeof body === 'string' ? body : JSON.stringify(body) })
    return { status: res.status, body: await res.json() }
  }
  return { app, post, secret }
}

test('POST /call/internal/standby over loopback: auth, strict 400, 404 without a call, 200 with one (on and off)', async () => {
  const s = await startServer()
  try {
    assert.equal((await s.post({ bot_key: BOT, on: true }, {})).status, 403, 'no secret')
    assert.equal((await s.post({ bot_key: BOT, on: true }, { 'x-hermes-hub-secret': 'c'.repeat(48) })).status, 403, 'wrong secret')
    assert.equal((await s.post({ bot_key: BOT, on: true }, { 'x-hermes-hub-secret': s.secret, 'x-forwarded-for': '1.2.3.4' })).status, 403, 'proxied')
    assert.equal((await s.post(null, { 'x-hermes-hub-secret': s.secret }, 'GET')).status, 405)
    assert.equal((await s.post('{not json')).status, 400)
    assert.equal((await s.post({ on: true })).status, 400)
    assert.equal((await s.post({ bot_key: 'no key', on: true })).status, 400)
    assert.equal((await s.post({ bot_key: BOT, on: 'yes' })).status, 400)
    assert.equal((await s.post({ bot_key: BOT, on: true, extra: 1 })).status, 400)
    const none = await s.post({ bot_key: BOT, on: true })
    assert.deepEqual([none.status, none.body], [404, { ok: false, code: 'not_found' }])

    const owner = fakeConn('devOwn001')
    s.app.hub.attach(owner)
    await s.app.hub.handleMessage(owner, { type: 'call.start', id: 's', bot_key: BOT, engine: 'free' })
    await settle()
    const callId = owner.last('call.started').call_id
    const on = await s.post({ bot_key: BOT, on: true })
    assert.deepEqual([on.status, on.body], [200, { ok: true, call_id: callId }])
    assert.equal(owner.last('call.standby').on, true)
    assert.equal((await s.post({ bot_key: BOT, on: false })).status, 200)
    assert.equal(owner.last('call.standby').on, false)
  } finally {
    await s.app.close()
  }
})
