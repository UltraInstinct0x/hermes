// The hub process over real loopback sockets: auth through the BFF's headers, the S19 protocol on the
// wire, framing limits. The gateway side is faked (no gateway link, fake audio sockets); nothing leaves
// 127.0.0.1.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'

import { authenticate, createHubServer, isLoopbackAddress, loadConfig, resolveGatewayToken, resolveHubSecret } from '../server.mjs'
import { createCallBrain } from '../call-brain.mjs'
import { encodeUp } from '../protocol.mjs'
import { fakeAudioNetwork, fakeGateway, tmpDir } from './helpers.mjs'
import { connectRaw, maskedFrame } from './ws-client.mjs'

const SECRET = 'a'.repeat(48)
const headers = (device = 'phone-0001', extra = {}) => ({
  'x-hermes-hub-secret': SECRET,
  'x-hermes-device': device,
  'x-hermes-device-kind': 'ios',
  'x-hermes-device-label': 'Owner iPhone',
  ...extra,
})

async function startServer() {
  const gateway = fakeGateway()
  const audio = fakeAudioNetwork()
  const config = { ...loadConfig({ HERMES_HOME: tmpDir('hub-home-'), HERMES_BOT_VOICE_AGENTS: '' }), port: 0, gatewayId: 'oracle' }
  const app = createHubServer({
    config,
    secret: SECRET,
    log: () => {},
    connectAudio: audio.connect,
    brainFactory: ({ botKey, voiceProfile, ledger, sinks, identity }) => createCallBrain({ botKey, voiceProfile, gateway, ledger, sinks, identity, log: {} }),
  })
  const addr = await app.listen(0)
  return { app, port: addr.port, gateway, audio, config }
}

test('authenticate: loopback peer, shared secret and a device handle are all required', () => {
  const req = (h, remoteAddress = '127.0.0.1') => ({ headers: h, socket: { remoteAddress } })
  assert.deepEqual(authenticate(req(headers()), { secret: SECRET }), { ok: true, client: { clientId: 'phone-0001', kind: 'ios', label: 'Owner iPhone' } })
  assert.equal(authenticate(req(headers(), '100.64.0.9'), { secret: SECRET }).ok, false, 'not from loopback')
  assert.equal(authenticate(req(headers('phone-0001', { 'x-hermes-hub-secret': 'wrong' })), { secret: SECRET }).ok, false)
  const noSecret = headers()
  delete noSecret['x-hermes-hub-secret']
  assert.equal(authenticate(req(noSecret), { secret: SECRET }).ok, false)
  assert.equal(authenticate(req(headers('x')), { secret: SECRET }).ok, false, 'handle too short')
  assert.equal(authenticate(req(headers('bad handle!!')), { secret: SECRET }).ok, false)
  assert.equal(authenticate(req(headers()), { secret: '' }).ok, false, 'an empty configured secret never matches')
  assert.equal(authenticate(req(headers('phone-0001', { 'x-hermes-device-kind': 'toaster' })), { secret: SECRET }).client.kind, 'other')
  assert.equal(authenticate(req(headers('phone-0001', { 'x-hermes-device-label': 'x'.repeat(200) })), { secret: SECRET }).client.label.length, 60)
  assert.equal(isLoopbackAddress('::ffff:127.0.0.1'), true)
  assert.equal(isLoopbackAddress('10.0.0.1'), false)
})

test('config: loopback only by construction, token from either env name, placeholders refused', () => {
  const cfg = loadConfig({ HERMES_HOME: '/h', HERMES_BOT_HUB_PORT: '9000', HERMES_GATEWAY_TOKEN: 'real-token' })
  assert.equal(cfg.host, '127.0.0.1')
  assert.equal(cfg.port, 9000)
  assert.equal(cfg.stateDir, path.join('/h', 'runtime', 'bot-hub'))
  assert.equal(loadConfig({ HERMES_BOT_HUB_HOST: '0.0.0.0' }).host, '127.0.0.1', 'there is no setting that widens it')
  assert.equal(resolveGatewayToken({ HERMES_GATEWAY_TOKEN: '${HERMES_DASHBOARD_SESSION_TOKEN}', HERMES_DASHBOARD_SESSION_TOKEN: 'fallback' }), 'fallback')
  assert.equal(resolveGatewayToken({ HERMES_GATEWAY_TOKEN: '${X}' }), '')
})

test('the shared secret file is created once, 0600, and then reused', () => {
  const config = { secret: '', secretFile: path.join(tmpDir('hub-secret-'), 'nested', 'hub-secret') }
  const first = resolveHubSecret(config)
  assert.match(first, /^[0-9a-f]{64}$/)
  assert.equal(fs.statSync(config.secretFile).mode & 0o777, 0o600)
  assert.equal(resolveHubSecret(config), first)
  assert.equal(resolveHubSecret({ ...config, secret: 'from-env' }), 'from-env')
})

test('upgrade is refused without the BFF secret, with a wrong one, on another path; and the hub only listens on loopback', async () => {
  const { app, port } = await startServer()
  try {
    assert.equal((await connectRaw(port, {})).status, 403)
    assert.equal((await connectRaw(port, headers('phone-0001', { 'x-hermes-hub-secret': 'nope' }))).status, 403)
    assert.equal((await connectRaw(port, headers(), '/api/ws')).status, 404)
    await assert.rejects(app.listen(0, '0.0.0.0'), /loopback/)
    const health = await fetch(`http://127.0.0.1:${port}/call/health`).then((r) => r.json())
    assert.equal(health.ok, true)
    assert.equal(health.gateway, 'none')
    assert.equal(JSON.stringify(health).includes(SECRET), false)
  } finally {
    await app.close()
  }
})

test('wire: hello, start, text typed into the call, a second device joins and takes over, fenced audio is dropped', async () => {
  const { app, port, gateway, audio } = await startServer()
  try {
    const a = await connectRaw(port, headers('phone-aaaa'))
    assert.equal(a.status, 101)
    const hello = await a.waitFor((f) => f.type === 'hello.ok')
    assert.equal(hello.client_id, 'phone-aaaa')
    a.sendJson({ type: 'hello', proto: 1 })
    a.sendJson({ type: 'call.start', id: 's1', bot_key: 'oracle::hermesbot', engine: 'free' })
    const started = await a.waitFor((f) => f.type === 'call.started' && f.id === 's1')
    assert.equal(started.owner_epoch, 1)
    const callId = started.call_id

    a.sendJson({ type: 'call.say_text', id: 't1', call_id: callId, text: 'selam' })
    await a.waitFor((f) => f.type === 'call.transcript' && f.text === 'selam')
    assert.equal(gateway.voicePrompts().length, 1)

    const b = await connectRaw(port, headers('desk-bbbb', { 'x-hermes-device-kind': 'desktop' }))
    await b.waitFor((f) => f.type === 'hello.ok')
    assert.equal((await b.waitFor((f) => f.type === 'hello.ok')).calls[0].call_id, callId, 'an idle client learns about the call from hello')
    b.sendJson({ type: 'call.take', id: 'k', call_id: callId })
    const taken = await b.waitFor((f) => f.type === 'call.taken')
    assert.equal(taken.owner_epoch, 2)
    await a.waitFor((f) => f.type === 'call.state' && f.you.role === 'listener')

    a.sendBinary(encodeUp(1, Buffer.alloc(640)))
    await a.waitFor((f) => f.type === 'error' && f.code === 'not_owner')
    assert.equal(audio.sockets.length, 0)
    b.sendBinary(encodeUp(2, Buffer.alloc(640)))
    await new Promise((r) => setTimeout(r, 50))
    assert.equal(audio.sockets.filter((s) => s.kind === 'stt').length, 1)
    a.close()
    b.close()
  } finally {
    await app.close()
  }
})

test('wire: junk text, unknown verbs and oversize frames get a calm error or a close, never a crash', async () => {
  const { app, port } = await startServer()
  try {
    const a = await connectRaw(port, headers('phone-cccc'))
    await a.waitFor((f) => f.type === 'hello.ok')
    a.sendText('not json')
    assert.equal((await a.waitFor((f) => f.type === 'error' && f.code === 'bad_request')).message, 'That request could not be understood.')
    a.sendJson({ type: 'call.fly' })
    a.sendJson({ type: 'call.take', call_id: '00000000-0000-4000-8000-0000000000ff', id: 'z' })
    assert.equal((await a.waitFor((f) => f.type === 'error' && f.code === 'not_found')).id, 'z')
    // a frame above the payload cap: the server closes with 1009
    a.socket.write(maskedFrame(0x1, Buffer.alloc(200 * 1024, 0x61)))
    await a.waitFor(() => false, 300).catch(() => {})
    assert.ok(a.frames.some((f) => f.opcode === 0x8 && f.data.readUInt16BE(0) === 1009))
  } finally {
    await app.close()
  }
})

test('wire: a message flood is rate limited per connection', async () => {
  const { app, port } = await startServer()
  try {
    const a = await connectRaw(port, headers('phone-dddd'))
    await a.waitFor((f) => f.type === 'hello.ok')
    for (let i = 0; i < 300; i += 1) a.sendJson({ type: 'ping', id: `p${i}` })
    await a.waitFor((f) => f.type === 'error' && f.code === 'rate_limited')
    a.close()
  } finally {
    await app.close()
  }
})

test('wire: fragmented messages are reassembled and ping is answered with pong', async () => {
  const { app, port } = await startServer()
  try {
    const a = await connectRaw(port, headers('phone-eeee'))
    await a.waitFor((f) => f.type === 'hello.ok')
    const text = JSON.stringify({ type: 'ping', id: 'frag' })
    a.socket.write(maskedFrame(0x1, text.slice(0, 5), { fin: false }))
    a.socket.write(maskedFrame(0x0, text.slice(5)))
    assert.equal((await a.waitFor((f) => f.type === 'pong')).id, 'frag')
    a.socket.write(maskedFrame(0x9, 'hb'))
    await new Promise((r) => setTimeout(r, 50))
    assert.ok(a.frames.some((f) => f.opcode === 0xa && f.data.toString() === 'hb'))
    a.close()
  } finally {
    await app.close()
  }
})

test('wire: a stray socket without a mask is closed with a protocol error', async () => {
  const { app, port } = await startServer()
  try {
    const a = await connectRaw(port, headers('phone-ffff'))
    await a.waitFor((f) => f.type === 'hello.ok')
    a.socket.write(Buffer.from([0x81, 0x02, 0x68, 0x69])) // unmasked text frame
    await new Promise((r) => setTimeout(r, 80))
    assert.ok(a.frames.some((f) => f.opcode === 0x8 && f.data.readUInt16BE(0) === 1002))
  } finally {
    await app.close()
  }
})

test('the built-in WebSocket client (what a Node client would use) is refused without the BFF headers', async () => {
  const { app, port } = await startServer()
  try {
    const result = await new Promise((resolve) => {
      const ws = new WebSocket(`ws://127.0.0.1:${port}/call/ws`)
      ws.addEventListener('open', () => resolve('open'))
      ws.addEventListener('error', () => resolve('refused'))
      ws.addEventListener('close', () => resolve('refused'))
    })
    assert.equal(result, 'refused')
  } finally {
    await app.close()
  }
})
