// The hub's gateway link over a fake client class: connect, route events and requests, drop, reconnect.
// Also the plain-Node proof for the shared voice agent module (no Electron needed to import or run it).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { createFakeGateway } from '../../../tests/fixtures/fake-gateway.mjs'
import { createGatewayLink } from '../gateway-link.mjs'
import { createClock, settle } from './helpers.mjs'

function fakeClientClass() {
  const instances = []
  class FakeClient {
    constructor(opts) {
      this.opts = opts
      this.urls = []
      this.handlers = { event: [], request: [], state: [] }
      this.requests = []
      this.closed = false
      instances.push(this)
    }
    onEvent(fn) { this.handlers.event.push(fn) }
    onRequest(fn) { this.handlers.request.push(fn) }
    onState(fn) { this.handlers.state.push(fn) }
    async connect(url) {
      this.urls.push(url)
      if (FakeClient.failNext) {
        FakeClient.failNext = false
        throw new Error(`refused ${url}`)
      }
    }
    async request(method, params) {
      this.requests.push({ method, params })
      return { ok: true }
    }
    close() { this.closed = true }
    emitState(s) { for (const fn of this.handlers.state) fn(s) }
  }
  FakeClient.instances = instances
  FakeClient.failNext = false
  return FakeClient
}

test('connect: token goes into the url only, the link proves itself with profiles.list, events and requests are routed', async () => {
  const Client = fakeClientClass()
  const events = []
  const requests = []
  const logs = []
  const link = createGatewayLink({ baseUrl: 'http://127.0.0.1:19119', getToken: () => 'SECRET-TOKEN', ClientClass: Client, onEvent: (e) => events.push(e), onRequest: (r) => { requests.push(r); return true }, onLost: () => assert.fail('not lost'), log: (m) => logs.push(m) })
  assert.equal(await link.connect(), true)
  const client = Client.instances[0]
  assert.equal(client.urls[0], 'ws://127.0.0.1:19119/api/ws?token=SECRET-TOKEN')
  assert.deepEqual(client.requests[0], { method: 'profiles.list', params: {} })
  assert.equal(link.isLive, true)
  client.handlers.event[0]({ type: 'message.delta' })
  assert.equal(client.handlers.request[0]({ id: 'r' }), true)
  assert.deepEqual([events.length, requests.length], [1, 1])
  assert.deepEqual(await link.request('session.resume', { a: 1 }), { ok: true })
  assert.equal(logs.join('\n').includes('SECRET-TOKEN'), false)
  link.close()
  assert.equal(client.closed, true)
  await assert.rejects(link.request('x', {}), /not connected/)
})

test('a failed first connect is retried with backoff and never leaks the token into the log', async () => {
  const Client = fakeClientClass()
  Client.failNext = true
  const clock = createClock()
  const logs = []
  const link = createGatewayLink({ baseUrl: 'http://127.0.0.1:19119', getToken: () => 'SECRET-TOKEN', ClientClass: Client, onEvent: () => {}, onRequest: () => false, onLost: () => {}, log: (m) => logs.push(m), reconnectorOptions: { timers: { setTimeout: clock.setTimer, clearTimeout: clock.clearTimer } } })
  assert.equal(await link.connect(), false)
  assert.equal(link.isLive, false)
  assert.equal(logs.join('\n').includes('SECRET-TOKEN'), false)
  clock.advance(1001)
  await settle()
  assert.equal(link.isLive, true)
  assert.equal(Client.instances.length, 2)
  link.close()
})

test('a dropped link reports lost ONCE (every call ends), then reconnects; events of the dead client are ignored', async () => {
  const Client = fakeClientClass()
  const clock = createClock()
  const events = []
  let lost = 0
  const link = createGatewayLink({ baseUrl: 'http://127.0.0.1:19119', getToken: () => 't', ClientClass: Client, onEvent: (e) => events.push(e), onRequest: () => false, onLost: () => { lost += 1 }, reconnectorOptions: { timers: { setTimeout: clock.setTimer, clearTimeout: clock.clearTimer } } })
  await link.connect()
  const first = Client.instances[0]
  first.emitState('closed')
  first.emitState('error')
  assert.equal(lost, 1)
  assert.equal(link.isLive, false)
  first.handlers.event[0]({ type: 'late' })
  assert.equal(events.length, 0)
  await settle()
  assert.equal(Client.instances.length >= 2, true, 'a new attempt started')
  await settle()
  assert.equal(link.isLive, true)
  Client.instances.at(-1).handlers.event[0]({ type: 'fresh' })
  assert.deepEqual(events.map((e) => e.type), ['fresh'])
  link.close()
})

test('no token means no connection attempt that could leak or fail loudly', async () => {
  const Client = fakeClientClass()
  const link = createGatewayLink({ baseUrl: 'http://127.0.0.1:19119', getToken: () => '', ClientClass: Client, onEvent: () => {}, onRequest: () => false, onLost: () => {}, reconnectorOptions: { maxAttempts: 1 } })
  assert.equal(await link.connect(), false)
  assert.equal(Client.instances.length, 0)
  link.close()
})

// MEASURED, not assumed: does electron/voice-agent.mjs run without Electron? A fresh plain Node process
// (no test runner, no Electron on the module path) imports it and the helpers it uses.
test('electron/voice-agent.mjs and its shared core import and run under plain Node', () => {
  const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..')
  const script = `
    const agent = await import(${JSON.stringify(path.join(root, 'electron', 'voice-agent.mjs'))})
    const core = await import(${JSON.stringify(path.join(root, 'electron', 'voice-agent-core.mjs'))})
    if (agent.sanitizeDelegation !== core.sanitizeDelegation) throw new Error('core is not shared')
    const said = []
    const sent = []
    const client = { request: async (m, p) => { sent.push(m); return m === 'profiles.list' ? { profiles: [{ name: 'v', description: '', canonical_session: { id: 's', title: 'Bot Chat' } }] } : { session_id: 'rt', stored_session_id: 's', messages: [] } } }
    const va = agent.createVoiceAgent({ agents: { 'g::b': 'v' }, clientForGateway: () => client, submitToBot: async () => ({ ok: true }), publishTurns() {}, say: (_k, s) => said.push(s) })
    const res = await va.available('g::b')
    if (!res.ok) throw new Error('available failed: ' + res.reason)
    await va.submit('g::b', 'merhaba')
    if (!sent.includes('prompt.submit')) throw new Error('no prompt.submit')
    process.stdout.write('ok:' + Object.keys(process.versions).includes('electron'))
  `
  const run = spawnSync(process.execPath, ['--input-type=module', '-e', script], { encoding: 'utf8', timeout: 20_000, env: { PATH: process.env.PATH } })
  assert.equal(run.status, 0, run.stderr)
  assert.equal(run.stdout, 'ok:false')
})

// MEASURED: the vendored shared client (what the desktop uses) plus Node's built-in WebSocket reach a
// gateway from a plain Node process, with the token only in the url. Loopback fake, nothing else.
test('the real vendored JsonRpcGatewayClient connects to the fake gateway under plain Node and answers RPCs', async () => {
  const shared = await import('../../../vendor/hermes-shared.mjs')
  const gateway = await createFakeGateway({ token: 'sk-test-0000' })
  const events = []
  const link = createGatewayLink({ baseUrl: `http://127.0.0.1:${gateway.port}`, getToken: () => 'sk-test-0000', ClientClass: shared.JsonRpcGatewayClient, onEvent: (e) => events.push(e), onRequest: () => false, onLost: () => {} })
  try {
    assert.equal(await link.connect(), true)
    const roster = await link.request('profiles.list', {}, 5000)
    assert.equal(roster.profiles[0].name, 'hermesbot')
    assert.ok(gateway.frames.some((f) => f.method === 'profiles.list'))
  } finally {
    link.close()
    await gateway.close()
  }
})

test('a wrong token never connects and says nothing about the token', async () => {
  const shared = await import('../../../vendor/hermes-shared.mjs')
  const gateway = await createFakeGateway({ token: 'sk-test-0000' })
  const logs = []
  const link = createGatewayLink({ baseUrl: `http://127.0.0.1:${gateway.port}`, getToken: () => 'WRONG-TOKEN', ClientClass: shared.JsonRpcGatewayClient, onEvent: () => {}, onRequest: () => false, onLost: () => {}, log: (m) => logs.push(m), reconnectorOptions: { maxAttempts: 1 } })
  try {
    assert.equal(await link.connect(), false)
    assert.equal(logs.join('\n').includes('WRONG-TOKEN'), false)
  } finally {
    link.close()
    await gateway.close()
  }
})
