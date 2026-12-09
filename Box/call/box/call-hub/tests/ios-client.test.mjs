// The iPhone as a client of the REAL hub process over real loopback sockets, with the framing ported from
// ios/Packages/HermesKit/Sources/HermesKit/Call/CallWire.swift (header bytes built by hand, JSON with sorted
// keys exactly as `CallOutbound.json` encodes it) and the 20 ms / 640 byte frames the phone's UtteranceGate
// emits. Only the gateway is faked. Answers: is a frame the phone builds accepted, does an utterance followed
// by audio.eos become a transcript, and do the counters say so (owner report 2026-10-11: connected, no words).
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { createCallBrain } from '../call-brain.mjs'
import { createHubServer, loadConfig } from '../server.mjs'
import { fakeAudioNetwork, fakeGateway, tmpDir } from './helpers.mjs'
import { connectRaw } from './ws-client.mjs'

const SECRET = 'b'.repeat(48)
const HEADERS = { 'x-hermes-hub-secret': SECRET, 'x-hermes-device': 'iphone-0001', 'x-hermes-device-kind': 'ios', 'x-hermes-device-label': 'iPhone' }

/** CallAudioFrame.encodeUp, byte by byte as Swift's `header(up, epoch) + pcm`. */
function swiftEncodeUp(epoch, pcm) {
  return Buffer.concat([Buffer.from([0x01, (epoch >>> 24) & 0xff, (epoch >>> 16) & 0xff, (epoch >>> 8) & 0xff, epoch & 0xff]), pcm])
}

/** JSONSerialization with .sortedKeys: keys in byte order, no spaces. */
const swiftJson = (obj) => JSON.stringify(Object.fromEntries(Object.entries(obj).sort(([a], [b]) => (a < b ? -1 : 1))))

/** What the gate emits: 20 ms of 16 kHz mono PCM16 little endian (320 samples, 640 bytes). */
const phoneFrame = () => {
  const frame = Buffer.alloc(640)
  for (let i = 0; i < 320; i += 1) frame.writeInt16LE(Math.round(3000 * Math.sin((2 * Math.PI * 220 * i) / 16000)), i * 2)
  return frame
}

async function startServer(options = {}) {
  const gateway = fakeGateway()
  const audio = fakeAudioNetwork()
  const logs = []
  const config = { ...loadConfig({ HERMES_HOME: tmpDir('hub-home-'), HERMES_BOT_VOICE_AGENTS: 'oracle::hermesbot=hermesvoice' }), port: 0, gatewayId: 'oracle' }
  const app = createHubServer({
    config,
    secret: SECRET,
    log: (m) => logs.push(String(m)),
    connectAudio: audio.connect,
    brainFactory: ({ botKey, voiceProfile, ledger, sinks, identity }) => createCallBrain({ botKey, voiceProfile, gateway, ledger, sinks, identity, log: {} }),
    ...options,
  })
  const addr = await app.listen(0)
  return { app, port: addr.port, gateway, audio, logs }
}

async function phoneStartsCall(port) {
  const ws = await connectRaw(port, HEADERS)
  assert.equal(ws.status, 101)
  await ws.waitFor((f) => f.type === 'hello.ok')
  ws.sendText(swiftJson({ bot_key: 'oracle::hermesbot', engine: 'free', id: 'c1', type: 'call.start' }))
  const started = await ws.waitFor((f) => f.type === 'call.started')
  return { ws, started }
}

test('the phone: an utterance of its own 640 byte frames, then audio.eos, becomes a transcript; the counters say so', async () => {
  const { app, port, audio, gateway, logs } = await startServer()
  audio.transcript = 'merhaba nasılsın'
  try {
    const { ws, started } = await phoneStartsCall(port)
    const epoch = started.owner_epoch
    assert.equal(epoch, 1, 'the owner epoch of a fresh call')
    for (let i = 0; i < 60; i += 1) ws.sendBinary(swiftEncodeUp(epoch, phoneFrame()))
    await new Promise((r) => setTimeout(r, 150))
    const stt = audio.sockets.find((s) => s.kind === 'stt')
    assert.ok(stt, 'the hub opened the gateway speech socket for the phone audio')
    assert.deepEqual(stt.sent[0], { sample_rate: 16000 })
    assert.equal(stt.sent.filter(Buffer.isBuffer).length, 60)
    assert.equal(stt.sent.filter(Buffer.isBuffer).every((b) => b.length === 640), true)

    ws.sendText(swiftJson({ call_id: started.call_id, epoch, type: 'audio.eos' }))
    const final = await ws.waitFor((f) => f.type === 'call.transcript' && f.speaker === 'person' && f.final === true && f.text === 'merhaba nasılsın')
    assert.equal(final.call_id, started.call_id)
    assert.equal(gateway.voicePrompts().length, 1, 'the voice agent heard it')

    const health = await (await fetch(`http://127.0.0.1:${port}/call/health`)).json()
    const live = health.live.find((c) => c.call_id === started.call_id)
    assert.equal(live.stats.uplink.accepted, 60)
    assert.equal(live.stats.uplink.acceptedBytes, 60 * 640)
    assert.deepEqual(live.stats.uplink.dropped, { stale_epoch: 0, not_owner: 0, not_active: 0, bad_frame: 0, rate_limited: 0, not_found: 0 })
    assert.equal(live.stats.eos.received, 1)
    assert.equal(live.stats.eos.ended, 1)
    assert.equal(live.stats.stt.opened, 1)
    assert.equal(live.stats.stt.finals, 1)
    assert.equal(live.stats.turns.submitted, 1)

    ws.sendText(swiftJson({ call_id: started.call_id, id: 'c2', type: 'call.end' }))
    await ws.waitFor((f) => f.type === 'call.ended')
    const line = logs.find((l) => l.startsWith(`call stats id=${started.call_id}`))
    assert.match(line, /uplink frames=60 accepted=60 bytes=38400 dropped=\[\]/)
    assert.match(line, /eos received=1 ended=1/)
    const after = await (await fetch(`http://127.0.0.1:${port}/call/health`)).json()
    assert.equal(after.recent.at(-1).stats.stt.finals, 1)
    const stored = app.store.readEvents(started.call_id, { since: 0 })
    assert.ok(stored.some((e) => e.type === 'call.stats' && e.stats.uplink.accepted === 60), 'the counters are in the call events too')
    ws.close()
  } finally {
    await app.close()
  }
})

test('a stale epoch from the phone is counted and journaled once, not silently dropped', async () => {
  const { app, port, audio, logs } = await startServer()
  try {
    const { ws, started } = await phoneStartsCall(port)
    for (let i = 0; i < 5; i += 1) ws.sendBinary(swiftEncodeUp(started.owner_epoch + 7, phoneFrame()))
    const err = await ws.waitFor((f) => f.type === 'error' && f.code === 'stale_epoch')
    assert.equal(err.owner_epoch, started.owner_epoch)
    assert.equal(audio.sockets.length, 0, 'nothing reached the speech socket')
    await new Promise((r) => setTimeout(r, 50))
    const health = await (await fetch(`http://127.0.0.1:${port}/call/health`)).json()
    assert.equal(health.live[0].stats.uplink.dropped.stale_epoch, 5)
    assert.equal(health.live[0].stats.uplink.accepted, 0)
    assert.equal(logs.filter((l) => /uplink frame dropped .*reason=stale_epoch/.test(l)).length, 1, 'logged once per reason')
    ws.close()
  } finally {
    await app.close()
  }
})
