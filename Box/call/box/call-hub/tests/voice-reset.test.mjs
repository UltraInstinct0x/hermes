// `/voice-new` and continuity on the call hub: `POST /call/internal/voice-reset` (loopback, hub secret) sets the bot's voice
// chat aside on the gateway, and a hub call opens a NEW voice chat after it, after a compaction of the bot's chat, or
// when the last call ended long ago. Fakes only: fake gateway, loopback HTTP with no gateway link.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { createCallBrain } from '../call-brain.mjs'
import { createDelegationLedger } from '../delegation-ledger.mjs'
import { VOICE_RESET_PATH, createHubServer, loadConfig } from '../server.mjs'
import { tmpDir } from './helpers.mjs'

const BOT = 'oracle::hermesbot'
const MIN = 60_000

async function startServer({ voiceReset } = {}) {
  const secret = 'e'.repeat(48)
  const logs = []
  const config = { ...loadConfig({ HERMES_HOME: tmpDir('hub-voice-reset-'), HERMES_BOT_VOICE_AGENTS: '' }), port: 0, gatewayId: 'oracle', voiceAgents: { [BOT]: 'hermesvoice' }, greeting: false }
  const app = createHubServer({ config, secret, log: (l) => logs.push(String(l)), voiceReset })
  const addr = await app.listen(0)
  const post = async (body, headers = { 'x-hermes-hub-secret': secret }, method = 'POST') => {
    const res = await fetch(`http://127.0.0.1:${addr.port}${VOICE_RESET_PATH}`, { method, headers: { 'content-type': 'application/json', ...headers }, body: method === 'GET' ? undefined : typeof body === 'string' ? body : JSON.stringify(body) })
    return { status: res.status, body: await res.json() }
  }
  return { app, post, logs, secret }
}

test('POST /call/internal/voice-reset: loopback and secret only, strict body, 404 for a bot without a voice agent, the voice profile is what gets reset', async () => {
  const asked = []
  const s = await startServer({ voiceReset: async (profile) => (asked.push(profile), { ok: true, reset: true }) })
  try {
    assert.equal((await s.post({ bot_key: BOT }, {})).status, 403, 'no secret')
    assert.equal((await s.post({ bot_key: BOT }, { 'x-hermes-hub-secret': 'c'.repeat(48) })).status, 403, 'wrong secret')
    assert.equal((await s.post({ bot_key: BOT }, { 'x-hermes-hub-secret': s.secret, 'x-forwarded-for': '1.2.3.4' })).status, 403, 'proxied')
    assert.equal((await s.post(null, { 'x-hermes-hub-secret': s.secret }, 'GET')).status, 405)
    assert.equal((await s.post('{not json')).status, 400)
    assert.equal((await s.post({ bot_key: 'no key' })).status, 400)
    assert.equal((await s.post({})).status, 400)
    assert.equal((await s.post({ bot_key: 'oracle::someoneelse' })).status, 404)
    assert.equal((await s.post({ bot_key: 'mac::hermesbot' })).status, 404, 'another gateway')
    assert.deepEqual(asked, [])
    const ok = await s.post({ bot_key: BOT })
    assert.equal(ok.status, 200)
    assert.deepEqual(ok.body, { ok: true, reset: true })
    assert.deepEqual(asked, ['hermesvoice'])
  } finally {
    await s.app.close()
  }
})

test('a failed reset is a 503 with a code only, and the reason stays in the log; without a gateway link it is unavailable too', async () => {
  const failing = await startServer({ voiceReset: async () => ({ ok: false, reason: 'gateway down: token=abc123' }) })
  try {
    const res = await failing.post({ bot_key: BOT })
    assert.equal(res.status, 503)
    assert.deepEqual(res.body, { ok: false, code: 'unavailable' })
    assert.ok(failing.logs.some((l) => /voice reset failed/.test(l)))
    assert.ok(failing.logs.every((l) => !/abc123/.test(l)), 'a token never reaches the log')
  } finally {
    await failing.app.close()
  }
  const nolink = await startServer()
  try {
    assert.equal((await nolink.post({ bot_key: BOT })).status, 503)
  } finally {
    await nolink.app.close()
  }
})

// --- the hub's own calls honour continuity --------------------------------------------------------------

const BOT_CHAT_ID = '20261006_141128_d2c225'
const voiceRows = (bornS, lastS) => [
  { role: 'user', text: `[voice context persona=v4 bot=${BOT_CHAT_ID}]\n[end context]\ndiskin doluluk durumu nedir`, timestamp: bornS },
  { role: 'assistant', text: 'Yuzde altmis uc dolu.', timestamp: lastS },
]

/** A gateway whose voice chat and bot chat have the shapes the box really serves; `botRows` is what session.resume of the bot returns. */
function gatewayWith({ voice, botRows }) {
  const calls = []
  return {
    calls,
    async request(method, params) {
      calls.push({ method, params })
      if (method === 'session.archive' || method === 'session.title') throw new Error(`unknown method: ${method}`)
      if (method === 'profiles.list') {
        return {
          profiles: [
            { name: 'hermesvoice', description: 'Hermes Voice persona v4', canonical_session: { id: 'voice-chat-1', title: 'Bot Chat', message_count: voice.length } },
            { name: 'hermesbot', canonical_session: { id: BOT_CHAT_ID, resolved_id: BOT_CHAT_ID, title: 'Bot Chat', root_title: 'Bot Chat', message_count: 110 } },
          ],
        }
      }
      if (method === 'session.resume') return { session_id: `rt-${params.profile}`, stored_session_id: params.session_id, revision: 12, messages: params.profile === 'hermesbot' ? botRows : voice }
      if (method === 'session.mutate') return { session_id: params.session_id, operation: params.operation, revision: 13, archived: params.payload.archived }
      if (method === 'session.create') return { session_id: `rt-${params.profile}-new`, stored_session_id: `new-${params.profile}`, revision: 0 }
      return {}
    },
    voiceCreates: () => calls.filter((c) => c.method === 'session.create' && c.params.profile === 'hermesvoice').length,
  }
}

const brainFor = (gateway, nowMs) => createCallBrain({ botKey: BOT, voiceProfile: 'hermesvoice', gateway, ledger: createDelegationLedger({ now: () => nowMs }), sinks: {}, now: () => nowMs, log: {} })

test('a hub call after the bot chat was compacted (history now starts after the voice chat was born) opens a new voice chat; before it, the voice chat is continued', async () => {
  const bornS = 1791931200 // 22:40
  const lastS = 1791931800 // 22:50
  const nowMs = (lastS + 7 * 60) * 1000 // 22:57
  const compacted = gatewayWith({ voice: voiceRows(bornS, lastS), botRows: [{ role: 'assistant', text: 'tamam', timestamp: 1791931943.9655 }, { role: 'user', text: 'devam', timestamp: 1791932658 }] })
  assert.equal((await brainFor(compacted, nowMs).open()).ok, true)
  const { request_id, ...archive } = compacted.calls.find((c) => c.method === 'session.mutate').params
  assert.match(request_id, /^[0-9a-f-]{36}$/)
  assert.deepEqual(archive, { session_id: 'rt-hermesvoice', profile: 'hermesvoice', expected_revision: 12, operation: 'archive', payload: { archived: true } })
  assert.equal(compacted.calls.some((c) => c.method === 'session.archive'), false)
  assert.equal(compacted.voiceCreates(), 1)
  assert.equal(compacted.calls.find((c) => c.method === 'session.create').params.title, 'Bot Chat')

  const untouched = gatewayWith({ voice: voiceRows(bornS, lastS), botRows: [{ role: 'user', text: 'eski', timestamp: 1791364102.289 }, { role: 'user', text: 'devam', timestamp: 1791932658 }] })
  assert.equal((await brainFor(untouched, nowMs).open()).ok, true)
  assert.equal(untouched.voiceCreates(), 0)
})

test('a hub call more than 20 minutes after the last turn of the voice chat opens a new one; inside the window it continues', async () => {
  const lastS = 1_800_000_000
  const rows = voiceRows(lastS - 120, lastS)
  const late = gatewayWith({ voice: rows, botRows: [] })
  assert.equal((await brainFor(late, lastS * 1000 + 25 * MIN).open()).ok, true)
  assert.equal(late.voiceCreates(), 1)
  const soon = gatewayWith({ voice: rows, botRows: [] })
  assert.equal((await brainFor(soon, lastS * 1000 + 10 * MIN).open()).ok, true)
  assert.equal(soon.voiceCreates(), 0)
})
