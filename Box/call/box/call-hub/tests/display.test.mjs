// The call screen: a bot puts markdown, a link or an image on the owner's call screen (`call.display`) or clears it
// (`call.display.clear`). Strict validation, at most 5 items per call, replay on join, gone with the call, and no
// title, body or URL in any log. Fakes only: fake sockets, fake gateway, loopback HTTP with no gateway link.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { createCallBrain } from '../call-brain.mjs'
import { DISPLAY_FRAME_TYPES, validateDisplayFrame, validateDisplayItem, validateDisplayUrl } from '../protocol.mjs'
import { DISPLAY_PATH, createHubServer, loadConfig } from '../server.mjs'
import { buildHub, fakeAudioNetwork, fakeConn, fakeGateway, settle, startFreeCall, tmpDir } from './helpers.mjs'

const BOT = 'oracle::hermesbot'
const TITLE = 'Servis durumu ozeti'
const BODY = '| servis | durum |\n|---|---|\n| bff | up |'
const SECRET_URL = 'https://example.com/private/report?token=abc123'
const uuid = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const md = (n = 1) => ({ id: uuid(n), kind: 'markdown', title: `${TITLE} ${n}`, body: BODY })

test('validateDisplayItem: kinds, limits and the https-only public-host rule for url and image', () => {
  assert.equal(validateDisplayItem(md()).ok, true)
  assert.equal(validateDisplayItem({ id: uuid(2), kind: 'url', title: 'Rapor', url: SECRET_URL }).ok, true)
  assert.equal(validateDisplayItem({ id: uuid(3), kind: 'image', title: 'Grafik', url: 'https://cdn.example.org/a.png' }).ok, true)

  const code = (item) => validateDisplayItem(item).code
  assert.equal(code({ ...md(), id: 'not-a-uuid' }), 'bad_id')
  assert.equal(code({ ...md(), kind: 'video' }), 'bad_kind')
  assert.equal(code({ ...md(), title: '' }), 'bad_title')
  assert.equal(code({ ...md(), title: 'x'.repeat(81) }), 'bad_title')
  assert.equal(validateDisplayItem({ ...md(), title: 'x'.repeat(80) }).ok, true)
  assert.equal(code({ ...md(), body: 'x'.repeat(8001) }), 'bad_body')
  assert.equal(validateDisplayItem({ ...md(), body: 'x'.repeat(8000) }).ok, true)
  assert.equal(code({ ...md(), body: undefined }), 'bad_body')
  assert.equal(code({ ...md(), url: 'https://example.com/' }), 'bad_item', 'markdown carries no url')
  assert.equal(code({ id: uuid(2), kind: 'url', title: 't', url: 'https://example.com/', body: 'x' }), 'bad_item', 'url carries no body')
  assert.equal(code({ ...md(), extra: 1 }), 'bad_item')
  assert.equal(code([]), 'bad_item')
  assert.equal(code(null), 'bad_item')
})

test('validateDisplayUrl refuses http, credentials, localhost, private ranges, tailnet and IPv6 literals', () => {
  const bad = [
    'http://example.com/a',
    'ftp://example.com/a',
    'javascript:alert(1)',
    'https://user:pw@example.com/',
    'https://user@example.com/',
    'https://localhost/a',
    'https://app.localhost/a',
    'https://127.0.0.1/a',
    'https://2130706433/a',
    'https://0x7f.0.0.1/a',
    'https://10.1.2.3/a',
    'https://172.16.0.1/a',
    'https://192.168.1.1/a',
    'https://169.254.169.254/latest',
    'https://100.100.1.1/a',
    'https://0.0.0.0/a',
    'https://[::1]/a',
    'https://[fe80::1]/a',
    'https://box.tailnet-1234.ts.net/a',
    'https://printer.local/a',
    'https://intranet/a',
    'https://example.com/a b',
    `https://example.com/${'a'.repeat(1000)}`,
    '',
    'not a url',
  ]
  for (const url of bad) assert.equal(validateDisplayUrl(url).ok, false, url.slice(0, 60))
  assert.equal(validateDisplayUrl('https://example.com:8443/a?b=1#c').ok, true)
  assert.equal(validateDisplayUrl('https://93.184.216.34/a').ok, true)
})

test('validateDisplayFrame checks the hub -> client frame shape', () => {
  assert.deepEqual([...DISPLAY_FRAME_TYPES], ['call.display', 'call.display.clear'])
  const callId = uuid(1)
  assert.equal(validateDisplayFrame({ type: 'call.display', call_id: callId, item: md(), at: 1 }), true)
  assert.equal(validateDisplayFrame({ type: 'call.display.clear', call_id: callId, at: 1 }), true)
  assert.equal(validateDisplayFrame({ type: 'call.display', call_id: callId, item: { ...md(), kind: 'x' }, at: 1 }), false)
  assert.equal(validateDisplayFrame({ type: 'call.display', call_id: 'nope', item: md(), at: 1 }), false)
  assert.equal(validateDisplayFrame({ type: 'call.other', call_id: callId, at: 1 }), false)
})

test('hub.display: every participant gets the frame, the replay ring keeps it, a clear empties the screen', async () => {
  const h = buildHub()
  const owner = fakeConn('devOwn001')
  const callId = await startFreeCall(h, owner)
  const watcher = fakeConn('devWat001')
  h.hub.attach(watcher)
  await h.hub.handleMessage(watcher, { type: 'call.join', id: 'j', call_id: callId })
  owner.clear()
  watcher.clear()

  const shown = h.hub.display({ botKey: BOT, op: 'show', item: validateDisplayItem(md(1)).item })
  assert.deepEqual(shown, { ok: true, call_id: callId })
  for (const conn of [owner, watcher]) {
    const frame = conn.last('call.display')
    assert.equal(validateDisplayFrame(frame), true)
    assert.deepEqual([frame.call_id, frame.item.id, frame.at], [callId, uuid(1), h.clock.now()])
  }

  const late = fakeConn('devLat001')
  h.hub.attach(late)
  await h.hub.handleMessage(late, { type: 'call.join', id: 'j2', call_id: callId })
  assert.deepEqual(late.last('call.joined').events.filter((e) => e.type === 'call.display').map((e) => e.item.id), [uuid(1)], 'a joiner gets the screen in its replay')

  h.hub.display({ botKey: BOT, op: 'clear' })
  assert.equal(owner.last('call.display.clear').call_id, callId)
  assert.equal(watcher.of('call.display.clear').length, 1)
  const afterClear = fakeConn('devAft001')
  h.hub.attach(afterClear)
  await h.hub.handleMessage(afterClear, { type: 'call.join', id: 'j3', call_id: callId })
  const types = afterClear.last('call.joined').events.map((e) => e.type).filter((t) => t.startsWith('call.display'))
  assert.deepEqual(types, ['call.display', 'call.display.clear'], 'the replay ends on the clear')
})

test('hub.display keeps at most 5 items (oldest dropped) and they survive a long call pushing them out of the replay window', async () => {
  const h = buildHub({ hubOptions: { limits: { replayDefault: 3 } } })
  const owner = fakeConn('devOwn001')
  const callId = await startFreeCall(h, owner)
  for (let n = 1; n <= 7; n += 1) h.hub.display({ botKey: BOT, op: 'show', item: validateDisplayItem(md(n)).item })
  // same id again replaces, it does not add
  h.hub.display({ botKey: BOT, op: 'show', item: { ...validateDisplayItem(md(7)).item, title: 'Yenilendi' } })
  for (let n = 0; n < 6; n += 1) h.hub.handleMessage(owner, { type: 'live.transcript', call_id: callId, epoch: 0, speaker: 'person', text: 'x', row_id: `r${n}`, final: true })
  await settle()
  const late = fakeConn('devLat001')
  h.hub.attach(late)
  await h.hub.handleMessage(late, { type: 'call.join', id: 'j', call_id: callId })
  const events = late.last('call.joined').events.filter((e) => e.type === 'call.display')
  // applied in order (a repeated id replaces), the replay leaves exactly the 5 newest items
  const screen = new Map(events.map((e) => [e.item.id, e.item]))
  assert.deepEqual([...screen.keys()], [uuid(3), uuid(4), uuid(5), uuid(6), uuid(7)])
  assert.equal(screen.get(uuid(7)).title, 'Yenilendi')
  assert.deepEqual(late.of('call.display').map((f) => f.item.id), [uuid(3), uuid(4), uuid(5), uuid(6), uuid(7)], 'the standalone frames are exactly the kept items')
})

test('a joining or taking connection gets each current item as a standalone call.display frame right after call.joined, oldest first', async () => {
  const h = buildHub()
  const owner = fakeConn('devOwn001')
  const callId = await startFreeCall(h, owner)
  for (const n of [1, 2, 3]) h.hub.display({ botKey: BOT, op: 'show', item: validateDisplayItem(md(n)).item })

  const late = fakeConn('devLat001')
  h.hub.attach(late)
  await h.hub.handleMessage(late, { type: 'call.join', id: 'j', call_id: callId })
  const tail = late.frames.slice(late.frames.findIndex((f) => f.type === 'call.joined'))
  assert.deepEqual(tail.map((f) => f.type).filter((t) => t === 'call.joined' || t === 'call.display'), ['call.joined', 'call.display', 'call.display', 'call.display'])
  assert.deepEqual(tail.filter((f) => f.type === 'call.display').map((f) => f.item.id), [uuid(1), uuid(2), uuid(3)])
  assert.ok(tail.filter((f) => f.type === 'call.display').every((f) => validateDisplayFrame(f)))

  const taker = fakeConn('devTak001')
  h.hub.attach(taker)
  await h.hub.handleMessage(taker, { type: 'call.take', id: 't', call_id: callId })
  assert.deepEqual(taker.of('call.display').map((f) => f.item.id), [uuid(1), uuid(2), uuid(3)], 'a take without a join also gets the screen')

  h.hub.display({ botKey: BOT, op: 'clear' })
  const after = fakeConn('devAft001')
  h.hub.attach(after)
  await h.hub.handleMessage(after, { type: 'call.join', id: 'j2', call_id: callId })
  assert.equal(after.of('call.display').length, 0, 'a cleared screen sends nothing')
})

test('hub.display: not_found without a live call, and the call end drops the items with the call', async () => {
  const h = buildHub()
  assert.deepEqual(h.hub.display({ botKey: BOT, op: 'show', item: validateDisplayItem(md()).item }), { ok: false, code: 'not_found' })
  const owner = fakeConn('devOwn001')
  const callId = await startFreeCall(h, owner)
  h.hub.display({ botKey: BOT, op: 'show', item: validateDisplayItem(md()).item })
  assert.equal(h.hub.endBotCall({ botKey: BOT }).ok, true)
  assert.equal(owner.last('call.ended').call_id, callId)
  assert.deepEqual(h.hub.display({ botKey: BOT, op: 'show', item: validateDisplayItem(md(2)).item }), { ok: false, code: 'not_found' })
  assert.deepEqual(h.hub.display({ botKey: 'oracle::other', op: 'clear' }), { ok: false, code: 'not_found' })
})

test('the journal never holds a title, body or URL, only call id, kind and sizes', async () => {
  const h = buildHub()
  const owner = fakeConn('devOwn001')
  await startFreeCall(h, owner)
  h.hub.display({ botKey: BOT, op: 'show', item: validateDisplayItem(md()).item })
  h.hub.display({ botKey: BOT, op: 'show', item: validateDisplayItem({ id: uuid(2), kind: 'url', title: 'Rapor', url: SECRET_URL }).item })
  h.hub.display({ botKey: BOT, op: 'clear' })
  const journal = h.logs.join('\n')
  assert.match(journal, /display shown call=\S+ kind=markdown title_len=\d+ size=\d+/)
  for (const text of [TITLE, BODY, SECRET_URL, 'abc123', 'Rapor']) assert.ok(!journal.includes(text), text)
})

async function startServer() {
  const secret = 'd'.repeat(48)
  const gateway = fakeGateway()
  const audio = fakeAudioNetwork()
  const logs = []
  const config = { ...loadConfig({ HERMES_HOME: tmpDir('hub-display-home-'), HERMES_BOT_VOICE_AGENTS: '' }), port: 0, gatewayId: 'oracle', voiceAgents: { [BOT]: 'hermesvoice' }, greeting: false }
  const app = createHubServer({
    config,
    secret,
    log: (l) => logs.push(String(l)),
    connectAudio: audio.connect,
    brainFactory: ({ botKey, voiceProfile, ledger, sinks, identity, opener }) => createCallBrain({ botKey, voiceProfile, gateway, ledger, sinks, identity, opener, log: {} }),
  })
  const addr = await app.listen(0)
  const post = async (body, headers = { 'x-hermes-hub-secret': secret }, method = 'POST') => {
    const res = await fetch(`http://127.0.0.1:${addr.port}${DISPLAY_PATH}`, { method, headers: { 'content-type': 'application/json', ...headers }, body: method === 'GET' ? undefined : typeof body === 'string' ? body : JSON.stringify(body) })
    return { status: res.status, body: await res.json() }
  }
  return { app, post, logs, secret }
}

test('POST /call/internal/display over loopback: auth, strict 400 codes that never echo content, 404 without a call, 200 with one', async () => {
  const s = await startServer()
  try {
    const item = md()
    assert.equal((await s.post({ bot_key: BOT, op: 'show', item }, {})).status, 403, 'no secret')
    assert.equal((await s.post({ bot_key: BOT, op: 'show', item }, { 'x-hermes-hub-secret': 'c'.repeat(48) })).status, 403, 'wrong secret')
    assert.equal((await s.post({ bot_key: BOT, op: 'show', item }, { 'x-hermes-hub-secret': s.secret, 'x-forwarded-for': '1.2.3.4' })).status, 403, 'proxied')
    assert.equal((await s.post(null, { 'x-hermes-hub-secret': s.secret }, 'GET')).status, 405)
    assert.equal((await s.post('{not json')).status, 400)
    assert.equal((await s.post({ bot_key: BOT, op: 'show', item: { ...item, body: 'x'.repeat(70_000) } })).status, 413)

    const code = async (body) => {
      const r = await s.post(body)
      return [r.status, r.body.code]
    }
    assert.deepEqual(await code({ op: 'show', item }), [400, 'bad_request'])
    assert.deepEqual(await code({ bot_key: 'no key', op: 'show', item }), [400, 'bad_request'])
    assert.deepEqual(await code({ bot_key: BOT, op: 'wipe', item }), [400, 'bad_request'])
    assert.deepEqual(await code({ bot_key: BOT, op: 'clear', item }), [400, 'bad_request'])
    assert.deepEqual(await code({ bot_key: BOT, op: 'show', extra: 1, item }), [400, 'bad_request'])
    assert.deepEqual(await code({ bot_key: BOT, op: 'show' }), [400, 'bad_item'])
    assert.deepEqual(await code({ bot_key: BOT, op: 'show', item: { ...item, id: 'x' } }), [400, 'bad_id'])
    assert.deepEqual(await code({ bot_key: BOT, op: 'show', item: { ...item, kind: 'pdf' } }), [400, 'bad_kind'])
    assert.deepEqual(await code({ bot_key: BOT, op: 'show', item: { ...item, title: '' } }), [400, 'bad_title'])
    assert.deepEqual(await code({ bot_key: BOT, op: 'show', item: { ...item, body: 'x'.repeat(8001) } }), [400, 'bad_body'])
    assert.deepEqual(await code({ bot_key: BOT, op: 'show', item: { id: uuid(2), kind: 'url', title: 'T', url: 'http://example.com/' } }), [400, 'bad_url'])
    assert.deepEqual(await code({ bot_key: BOT, op: 'show', item: { id: uuid(2), kind: 'image', title: 'T', url: 'https://localhost/a.png' } }), [400, 'bad_url'])
    assert.deepEqual(await code({ bot_key: BOT, op: 'show', item }), [404, 'not_found'], 'valid but no live call')
    assert.deepEqual(await code({ bot_key: BOT, op: 'clear' }), [404, 'not_found'])

    const owner = fakeConn('devOwn001')
    s.app.hub.attach(owner)
    await s.app.hub.handleMessage(owner, { type: 'call.start', id: 's', bot_key: BOT, engine: 'free' })
    await settle()
    const callId = owner.last('call.started').call_id
    const ok = await s.post({ bot_key: BOT, op: 'show', item })
    assert.deepEqual([ok.status, ok.body], [200, { ok: true, call_id: callId }])
    assert.equal(owner.last('call.display').item.title, item.title)
    assert.equal((await s.post({ bot_key: BOT, op: 'clear' })).status, 200)
    assert.equal(owner.of('call.display.clear').length, 1)

    const journal = s.logs.join('\n')
    assert.ok(!journal.includes(TITLE) && !journal.includes(BODY) && !journal.includes(s.secret))
  } finally {
    await s.app.close()
  }
})
