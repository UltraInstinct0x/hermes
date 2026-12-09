// `/voice-new`: POST /bff/voice/reset is a device (or desktop) authenticated route that forwards to the call hub's
// loopback `POST /call/internal/voice-reset` (hub secret). Fakes only: a fake hub on loopback, no APNs, no gateway.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'

import { VOICE_RESET_PATH } from '../call-owner.mjs'
import { request } from './helpers.mjs'
import { jsonHeaders, ownerHeaders, startBff } from './s07-harness.mjs'

const HUB_SECRET = 'h'.repeat(48)
const BOT = 'oracle::hermesbot'

/** A fake hub: `POST /call/internal/voice-reset`; `answer(body)` decides `{ status, body }`. */
function createFakeHub(answer = () => ({ status: 200, body: { ok: true, reset: true } })) {
  const seen = []
  const server = http.createServer((req, res) => {
    const chunks = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', () => {
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8') || 'null')
      seen.push({ url: req.url, method: req.method, secret: req.headers['x-hermes-hub-secret'], body })
      const out = req.headers['x-hermes-hub-secret'] === HUB_SECRET ? answer(body) : { status: 403, body: { ok: false, code: 'unauthorized' } }
      res.writeHead(out.status, { 'content-type': 'application/json' })
      res.end(JSON.stringify(out.body))
    })
  })
  return {
    seen,
    listen: async () => {
      await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
      return server.address().port
    },
    close: () => new Promise((resolve) => server.close(() => resolve())),
  }
}

async function start({ answer, callHub = true } = {}) {
  const hub = createFakeHub(answer)
  const port = await hub.listen()
  const started = await startBff(callHub ? { callHub: { enabled: true, host: '127.0.0.1', port, gatewayId: 'oracle', secret: HUB_SECRET, secretFile: '/nonexistent' } } : {})
  return {
    ...started,
    hub,
    async close() {
      await started.bff.close()
      await hub.close()
    },
  }
}

const post = (port, headers, body) => request(port, VOICE_RESET_PATH, { method: 'POST', headers: { ...jsonHeaders, ...headers }, body: typeof body === 'string' ? body : JSON.stringify(body) })

test('an authenticated caller resets a bot voice chat: the hub gets the bot key and the secret, the answer says whether one existed', async () => {
  const s = await start()
  try {
    const res = await post(s.port, ownerHeaders, { bot_key: BOT })
    assert.equal(res.status, 200)
    assert.deepEqual(JSON.parse(res.text), { ok: true, reset: true })
    assert.deepEqual(s.hub.seen.map((r) => [r.method, r.url, r.secret, r.body]), [['POST', '/call/internal/voice-reset', HUB_SECRET, { bot_key: BOT }]])
  } finally {
    await s.close()
  }
})

test('no credential is refused and the hub is never asked; GET is a 405; a malformed bot key is a 400', async () => {
  const s = await start()
  try {
    assert.equal((await post(s.port, {}, { bot_key: BOT })).status, 403)
    assert.equal((await request(s.port, VOICE_RESET_PATH, { headers: ownerHeaders })).status, 405)
    assert.equal((await post(s.port, ownerHeaders, { bot_key: 'no key' })).status, 400)
    assert.equal((await post(s.port, ownerHeaders, {})).status, 400)
    assert.equal((await post(s.port, ownerHeaders, '{not json')).status, 400)
    assert.equal(s.hub.seen.length, 0)
  } finally {
    await s.close()
  }
})

test('a hub that does not know the bot is a 404, one that fails is a calm 503-class error with nothing leaked', async () => {
  const gone = await start({ answer: () => ({ status: 404, body: { ok: false, code: 'not_found' } }) })
  try {
    assert.equal((await post(gone.port, ownerHeaders, { bot_key: BOT })).status, 404)
  } finally {
    await gone.close()
  }
  const down = await start({ answer: () => ({ status: 503, body: { ok: false, code: 'unavailable' } }) })
  try {
    const res = await post(down.port, ownerHeaders, { bot_key: BOT })
    assert.ok(res.status >= 500, `status ${res.status}`)
    assert.doesNotMatch(res.text, new RegExp(HUB_SECRET))
  } finally {
    await down.close()
  }
})

test('without the call hub route the endpoint does not exist', async () => {
  const s = await start({ callHub: false })
  try {
    assert.equal((await post(s.port, ownerHeaders, { bot_key: BOT })).status, 404)
    assert.equal(s.hub.seen.length, 0)
  } finally {
    await s.close()
  }
})
