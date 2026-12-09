// Hermes Neo's Talk screen: while the phone runs a Talk call itself (GPT-Live, the Codex lane or its own voice), it
// holds a silent `live` call on the hub for the bot, so the bot's show_on_screen and end_call find a live call.
// These pin the parts of the hub that companion relies on. Fakes only: fake sockets, fake gateway.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { validateDisplayItem } from '../protocol.mjs'
import { buildHub, fakeConn } from './helpers.mjs'

// A bot with no voice agent: the Talk call's voice is on the phone, so the hub needs none.
const BOT = 'oracle::appdev'
const item = { id: '00000000-0000-4000-8000-000000000001', kind: 'markdown', title: 'Ozet', body: '| a | b |\n|---|---|\n| 1 | 2 |' }

async function startTalkScreen(h, conn, botKey = BOT) {
  h.hub.attach(conn)
  await h.hub.handleMessage(conn, { type: 'call.start', id: 's', bot_key: botKey, engine: 'live' })
  return conn.last('call.started')?.call_id
}

test('a live call for a bot without a voice agent starts active and never touches the gateway', async () => {
  const h = buildHub()
  const phone = fakeConn('devNeo001')
  const callId = await startTalkScreen(h, phone)
  assert.ok(callId)
  assert.equal(phone.last('call.started').call.state, 'active')
  assert.equal(h.gateway.calls.length, 0)
})

test('the bot\'s screen items reach the phone, and a clear empties it', async () => {
  const h = buildHub()
  const phone = fakeConn('devNeo001')
  const callId = await startTalkScreen(h, phone)
  assert.deepEqual(h.hub.display({ botKey: BOT, op: 'show', item: validateDisplayItem(item).item }), { ok: true, call_id: callId })
  assert.equal(phone.last('call.display').item.id, item.id)
  assert.deepEqual(h.hub.display({ botKey: BOT, op: 'clear' }), { ok: true, call_id: callId })
  assert.equal(phone.last('call.display.clear').call_id, callId)
})

test('the bot hanging up ends the call as ended_by_bot, which the phone reads as the end of Talk', async () => {
  const h = buildHub()
  const phone = fakeConn('devNeo001')
  const callId = await startTalkScreen(h, phone)
  assert.deepEqual(h.hub.endBotCall({ botKey: BOT }), { ok: true, call_id: callId })
  assert.equal(phone.last('call.ended').reason, 'ended_by_bot')
  assert.deepEqual(h.hub.display({ botKey: BOT, op: 'show', item: validateDisplayItem(item).item }), { ok: false, code: 'not_found' })
})

test('the phone ending Talk ends the call, and the bot\'s tools are refused again', async () => {
  const h = buildHub()
  const phone = fakeConn('devNeo001')
  const callId = await startTalkScreen(h, phone)
  await h.hub.handleMessage(phone, { type: 'call.end', id: 'e', call_id: callId })
  assert.equal(h.hub._ctx(callId), undefined)
  assert.deepEqual(h.hub.endBotCall({ botKey: BOT }), { ok: false, code: 'not_found' })
})

test('a ring for that bot during Talk is refused as call_exists, and a second Talk screen too', async () => {
  const h = buildHub({ voiceAgents: { [BOT]: 'appdevvoice' } })
  const phone = fakeConn('devNeo001')
  await startTalkScreen(h, phone)
  assert.deepEqual(await h.hub.ring({ botKey: BOT, opener: 'hi' }), { ok: false, code: 'call_exists' })
  const other = fakeConn('devMac001', { kind: 'desktop' })
  h.hub.attach(other)
  await h.hub.handleMessage(other, { type: 'call.start', id: 's2', bot_key: BOT, engine: 'live' })
  assert.equal(other.last('error').code, 'call_exists')
})

test('a reconnect inside the grace period joins the same call and gets the screen back', async () => {
  const h = buildHub()
  const phone = fakeConn('devNeo001')
  const callId = await startTalkScreen(h, phone)
  h.hub.display({ botKey: BOT, op: 'show', item: validateDisplayItem(item).item })
  h.hub.detach(phone)
  h.clock.advance(5_000)
  const again = fakeConn('devNeo001')
  h.hub.attach(again)
  await h.hub.handleMessage(again, { type: 'call.join', id: 'j', call_id: callId })
  assert.equal(again.last('call.joined').resumed, true)
  assert.deepEqual(again.of('call.display').map((f) => f.item.id), [item.id])
  assert.equal(h.hub._ctx(callId).call.owner_client_id, 'devNeo001')
})
