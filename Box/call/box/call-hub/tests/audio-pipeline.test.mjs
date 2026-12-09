// The gateway STT/TTS socket drivers, the sentence streamer and the call audio limits, against fake sockets.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { createReplyStreamer, createSttUtterance, createTtsSpeaker } from '../audio-pipeline.mjs'
import { createCallAudio } from '../call-audio.mjs'
import { audioWsUrl, createAudioConnector } from '../gateway-sockets.mjs'
import { createClock, fakeAudioNetwork, settle } from './helpers.mjs'

const pcm = (n = 640) => Buffer.alloc(n, 1)

test('STT: header first, then PCM, then eos; the gateway final comes back once with the alias raw text', async () => {
  const net = fakeAudioNetwork()
  net.onClientMessage = ({ sock, msg }) => {
    if (msg?.eos) sock.serverSend({ type: 'final', transcript: 'chat sayfasını aç', provider: 'zipformer+alias(v1):chat', alias_table: 'v1', aliased: true, raw_transcript: 'cat sayfasını aç', alias_rules: ['chat'] })
  }
  const finals = []
  const u = createSttUtterance({ connect: net.connect, profile: 'hermesvoice', onFinal: (r) => finals.push(r), onError: (e) => assert.fail(e) })
  u.push(pcm())
  u.push(pcm())
  u.eos()
  await settle()
  const sock = net.sockets[0]
  assert.equal(sock.profile, 'hermesvoice')
  assert.deepEqual(sock.sent[0], { sample_rate: 16000 })
  assert.equal(sock.sent.filter(Buffer.isBuffer).length, 2)
  assert.deepEqual(sock.sent.at(-1), { eos: true })
  const { audio, ...heard } = finals[0]
  assert.deepEqual(heard, { text: 'chat sayfasını aç', raw: 'cat sayfasını aç', provider: 'zipformer+alias(v1):chat' })
  assert.equal(audio.frames, 2, 'the final carries what the utterance heard: frame count and length, never content')
  assert.equal(audio.bytes, pcm().length * 2)
  assert.equal(sock.closed, true)
})

test('STT: an utterance that heard nothing resolves empty without opening a socket', async () => {
  const net = fakeAudioNetwork()
  const finals = []
  const u = createSttUtterance({ connect: net.connect, profile: 'p', onFinal: (r) => finals.push(r) })
  u.eos()
  await settle()
  assert.deepEqual(finals.map((f) => f.text), [''])
  assert.equal(finals[0].audio.frames, 0)
  assert.equal(finals[0].audio.durationMs, 0)
  assert.equal(net.sockets.length, 0)
})

test('STT: a gateway that never answers times out once; a closed or failing socket is an error, not a hang', async () => {
  const clock = createClock()
  const net = fakeAudioNetwork()
  net.onClientMessage = () => {}
  const errors = []
  const u = createSttUtterance({ connect: net.connect, profile: 'p', onFinal: () => assert.fail('no final'), onError: (e) => errors.push(e), setTimer: clock.setTimer, clearTimer: clock.clearTimer, replyTimeoutMs: 30_000 })
  u.push(pcm())
  u.eos()
  await settle()
  clock.advance(30_001)
  assert.equal(errors.length, 1)
  assert.match(errors[0], /in time/)
  clock.advance(60_000)
  assert.equal(errors.length, 1, 'exactly once')

  const net2 = fakeAudioNetwork()
  net2.failConnect = true
  const errors2 = []
  const u2 = createSttUtterance({ connect: net2.connect, profile: 'p', onFinal: () => {}, onError: (e) => errors2.push(e) })
  u2.push(pcm())
  await settle()
  assert.deepEqual(errors2, ['the speech service is not reachable'])
  assert.equal(errors2.join('').includes('no route'), false, 'the raw cause never travels')

  const net3 = fakeAudioNetwork()
  net3.onClientMessage = () => {}
  const errors3 = []
  const u3 = createSttUtterance({ connect: net3.connect, profile: 'p', onFinal: () => {}, onError: (e) => errors3.push(e) })
  u3.push(pcm())
  await settle()
  net3.sockets[0].serverSend({ type: 'error', message: 'provider exploded token=abc' })
  assert.equal(errors3.length, 1)
  assert.equal(errors3[0].includes('abc'), false)
})

test('STT: cancel closes the socket and nothing is reported afterwards', async () => {
  const net = fakeAudioNetwork()
  net.onClientMessage = () => {}
  const u = createSttUtterance({ connect: net.connect, profile: 'p', onFinal: () => assert.fail('final'), onError: () => assert.fail('error') })
  u.push(pcm())
  await settle()
  u.cancel()
  assert.equal(net.sockets[0].closed, true)
  net.sockets[0].serverSend({ type: 'final', transcript: 'late' })
})

test('TTS: sentences play in order, one socket each, chunks stream as they arrive, stop() drops the rest', async () => {
  const net = fakeAudioNetwork()
  const log = []
  net.onClientMessage = () => {}
  const speaker = createTtsSpeaker({
    connect: net.connect,
    profile: 'hermesvoice',
    onStart: (i) => log.push(`start:${i.replyId}:${i.sampleRate}`),
    onChunk: (id, b) => log.push(`chunk:${id}:${b.length}`),
    onEnd: ({ replyId }) => log.push(`end:${replyId}`),
    onError: ({ reason }) => log.push(`error:${reason}`),
  })
  speaker.speak('Bir.')
  speaker.speak('İki.')
  speaker.speak('  ')
  await settle()
  assert.equal(net.sockets.length, 1, 'the second sentence waits for the first')
  const s1 = net.sockets[0]
  assert.deepEqual(s1.sent, [{ text: 'Bir.', done: true }])
  s1.serverSend({ type: 'start', sample_rate: 22050 })
  s1.serverBinary(Buffer.from([1, 2, 3, 4]))
  s1.serverBinary(Buffer.from([5, 6]))
  s1.serverSend({ type: 'end' })
  await settle()
  assert.equal(net.sockets.length, 2)
  speaker.stop() // barge-in while the second sentence is in flight
  net.sockets[1].serverSend({ type: 'start', sample_rate: 22050 })
  net.sockets[1].serverBinary(Buffer.from([9, 9]))
  await settle()
  assert.deepEqual(log, ['start:1:22050', 'chunk:1:4', 'chunk:1:2', 'end:1'])
  assert.equal(net.sockets[1].closed, true)
  speaker.speak('Üç.')
  await settle()
  assert.equal(net.sockets.length, 3, 'speaking works again after a stop')
})

test('TTS: a provider that cannot stream (fallback) or a dead socket is reported, then the queue moves on', async () => {
  const net = fakeAudioNetwork()
  net.onClientMessage = ({ kind, sock, msg }) => {
    if (kind === 'tts' && msg?.text === 'Hata.') sock.serverSend({ type: 'fallback' })
    else if (kind === 'tts') {
      sock.serverSend({ type: 'start', sample_rate: 24000 })
      sock.serverSend({ type: 'end' })
    }
  }
  const events = []
  const speaker = createTtsSpeaker({ connect: net.connect, profile: 'p', onStart: () => events.push('start'), onEnd: () => events.push('end'), onError: ({ reason }) => events.push(reason) })
  speaker.speak('Hata.')
  speaker.speak('Tamam.')
  await settle()
  assert.deepEqual(events, ['the gateway could not speak that', 'start', 'end'])
})

test('TTS: a gateway that never finishes is cut after the timeout', async () => {
  const clock = createClock()
  const net = fakeAudioNetwork()
  net.onClientMessage = () => {}
  const errors = []
  const speaker = createTtsSpeaker({ connect: net.connect, profile: 'p', onError: ({ reason }) => errors.push(reason), setTimer: clock.setTimer, clearTimer: clock.clearTimer, replyTimeoutMs: 1000 })
  speaker.speak('Takıldı.')
  await settle()
  clock.advance(1001)
  assert.deepEqual(errors, ['the gateway did not finish speaking in time'])
})

test('reply streamer: only finished sentences go out while a reply grows; the rest on final; a new id starts over', () => {
  const said = []
  const s = createReplyStreamer({ speak: (t) => said.push(t) })
  s.update({ id: 'a', text: 'Merhaba', final: false })
  assert.deepEqual(said, [])
  s.update({ id: 'a', text: 'Merhaba dünya. Nasıl', final: false })
  assert.deepEqual(said, ['Merhaba dünya.'])
  s.update({ id: 'a', text: 'Merhaba dünya. Nasılsın? Iyi', final: false })
  assert.deepEqual(said, ['Merhaba dünya.', ' Nasılsın?'])
  s.update({ id: 'a', text: 'Merhaba dünya. Nasılsın? Iyi misin', final: true })
  assert.deepEqual(said, ['Merhaba dünya.', ' Nasılsın?', ' Iyi misin'])
  s.update({ id: 'a', text: 'Merhaba dünya. Nasılsın? Iyi misin', final: true })
  assert.equal(said.length, 3, 'repeating a final says nothing twice')
  s.update({ id: 'b', text: 'Yeni.', final: true })
  assert.equal(said.at(-1), 'Yeni.')
  s.update({ id: 'c', text: 'Uzun cümle. Devam', final: false })
  assert.equal(said.length, 5)
  s.update({ id: 'c', text: 'Uzun', final: true }) // a hand-off lead that is shorter than what was already spoken: ignored
  assert.equal(said.length, 5)
})

test('call audio: uplink budget (twice real time), 60 s utterance cap that cuts as eos, barge-in vs reset', async () => {
  const clock = createClock()
  const net = fakeAudioNetwork()
  net.onClientMessage = () => {}
  const events = []
  const audio = createCallAudio({
    connect: net.connect,
    profile: 'p',
    now: clock.now,
    timers: { setTimer: clock.setTimer, clearTimer: clock.clearTimer },
    limits: { burstBytes: 6400, ratePerSec: 64000, maxUtteranceBytes: 12800 },
    sinks: { final: (r) => events.push(['final', r.text]), speaking: (on) => events.push(['speaking', on]), sttError: () => events.push(['err']) },
  })
  assert.equal(audio.pushPcm(pcm(3200)), 'ok')
  assert.equal(audio.pushPcm(pcm(3200)), 'ok')
  assert.equal(audio.pushPcm(pcm(3200)), 'limited', 'burst spent')
  clock.advance(100) // 6400 bytes of budget back
  assert.equal(audio.pushPcm(pcm(3200)), 'ok')
  await settle()
  assert.equal(net.sockets.length, 1)
  const sock = net.sockets[0]
  // 3 accepted frames = 9600 bytes < cap; one more crosses it and the utterance is closed by the hub
  clock.advance(100)
  assert.equal(audio.pushPcm(pcm(3200)), 'ok')
  await settle()
  assert.ok(sock.sent.some((m) => m && m.eos === true), 'the cap cut the utterance as if the client had sent eos')
  // the next frame starts the NEXT utterance on a new socket
  clock.advance(1000)
  audio.pushPcm(pcm(640))
  await settle()
  assert.equal(net.sockets.length, 2)
  audio.bargeIn()
  assert.equal(net.sockets[1].closed, false, 'barge-in keeps the utterance that IS the interruption')
  audio.reset()
  assert.equal(net.sockets[1].closed, true)
  audio.close()
})

test('call audio: an utterance whose audio.eos never comes is ended by the hub after a quiet spell; a client eos wins', async () => {
  const clock = createClock()
  const net = fakeAudioNetwork()
  const events = []
  const audio = createCallAudio({
    connect: net.connect,
    profile: 'p',
    now: clock.now,
    timers: { setTimer: clock.setTimer, clearTimer: clock.clearTimer },
    limits: { autoEosMs: 2500 },
    sinks: { final: (r) => events.push(['final', r.text]), autoEos: () => events.push(['auto']) },
  })
  audio.pushPcm(pcm())
  clock.advance(1000)
  audio.pushPcm(pcm()) // more audio: the quiet spell starts over
  clock.advance(2000)
  await settle()
  assert.deepEqual(events, [], 'not yet: 2 s since the last frame')
  clock.advance(600)
  await settle()
  assert.deepEqual(events[0], ['auto'])
  assert.ok(net.sockets[0].sent.some((m) => m && m.eos === true))
  assert.equal(events.at(-1)[0], 'final')

  // a client eos clears the timer: no second, automatic one
  events.length = 0
  audio.pushPcm(pcm())
  assert.equal(audio.eos(), true)
  assert.equal(audio.eos(), false, 'nothing left to end')
  clock.advance(5000)
  await settle()
  assert.equal(events.filter((e) => e[0] === 'auto').length, 0)
  audio.close()
})

test('gateway audio url: kind and profile in the path and query, token only in the url, never in an error', async () => {
  assert.equal(audioWsUrl('http://127.0.0.1:19119', 'tok', 'stt', 'hermesvoice'), 'ws://127.0.0.1:19119/api/audio/transcribe-stream?profile=hermesvoice&token=tok')
  assert.equal(audioWsUrl('https://gw.example', 'tok', 'tts', '').startsWith('wss://gw.example/api/audio/speak-stream?token=tok'), true)
  const urls = []
  class FailingSocket {
    constructor(url) {
      urls.push(url)
      setTimeout(() => this.listeners.error?.(), 0)
    }
    listeners = {}
    addEventListener(name, fn) {
      this.listeners[name] = fn
    }
    close() {}
  }
  const connect = createAudioConnector({ baseUrl: 'http://127.0.0.1:19119', getToken: () => 'SECRET-TOKEN', WebSocketImpl: FailingSocket })
  await assert.rejects(connect('stt', 'hermesvoice'), (err) => !/SECRET-TOKEN/.test(err.message) && /could not be opened/.test(err.message))
  await assert.rejects(createAudioConnector({ baseUrl: 'http://x', getToken: () => '' })('stt', 'p'), /no gateway token/)
  assert.match(urls[0], /token=SECRET-TOKEN/)
})
