/**
 * S27 slice 3: the plugin intake `POST /bff/internal/call-owner` on a real BFF with a FAKE APNs server and a FAKE
 * call hub (HTTP, loopback). Off (404) without call-owner; loopback + intake secret, never via `tailscale serve`;
 * `call_owner` rings every device with a VoIP token under the S27 5.1 limits; `end_call` asks the hub to hang up;
 * the reason never reaches a log line, the audit log or a push payload.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'

import { INTAKE_SECRET_HEADER } from '../apns-push.mjs'
import { BRIEFING_CONTEXT_MAX, CALLS_PER_DAY, CALL_OWNER_INTAKE_PATH, OPENER_MAX, VOIP_REGISTER_PATH, briefingFromBody, createCallLimiter, openerFromReason } from '../call-owner.mjs'
import { DEFAULT_WINDOW_CONFIG, isInsideWindows, parseWindowConfig } from '../call-windows.mjs'
import { writePresence } from '../presence.mjs'
import { request } from './helpers.mjs'
import { jsonHeaders, ownerHeaders, startBff } from './s07-harness.mjs'
import { KEY_ID, TEAM_ID, TOPIC, createFakeApns, hexToken, makeKeyFile } from './apns-harness.mjs'

const HUB_SECRET = 'h'.repeat(48)
const BOT = 'oracle::hermesbot'
const REASON = 'Sunucu diski yüzde 98 dolu, onay lazım'

/** A fake hub: ring answers a fresh call id, end answers 200 for a live call and 404 otherwise. */
function createFakeHub() {
  const seen = []
  const live = new Set()
  const liveIds = new Set()
  let n = 0
  const state = { ringStatus: 200, ringCode: 'call_exists' }
  const server = http.createServer((req, res) => {
    const chunks = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', () => {
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8') || 'null')
      seen.push({ url: req.url, secret: req.headers['x-hermes-hub-secret'], body })
      const reply = (status, out) => {
        res.writeHead(status, { 'content-type': 'application/json' })
        res.end(JSON.stringify(out))
      }
      if (req.headers['x-hermes-hub-secret'] !== HUB_SECRET) return reply(403, { ok: false, code: 'unauthorized' })
      if (req.url === '/call/internal/ring') {
        if (state.ringStatus !== 200) return reply(state.ringStatus, { ok: false, code: state.ringCode })
        n += 1
        const id = `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
        live.add(body.bot_key)
        liveIds.add(id)
        return reply(200, { ok: true, call_id: id, expires_at: (state.clock ?? Date.now)() + 90_000 })
      }
      if (req.url === '/call/internal/end') {
        if (body.call_id) {
          if (!liveIds.delete(body.call_id)) return reply(404, { ok: false, code: 'not_found' })
          return reply(200, { ok: true, call_id: body.call_id })
        }
        if (!live.delete(body.bot_key)) return reply(404, { ok: false, code: 'not_found' })
        return reply(200, { ok: true, call_id: 'c1' })
      }
      if (req.url === '/call/internal/standby') {
        if (!live.has(body.bot_key)) return reply(404, { ok: false, code: 'not_found' })
        return reply(200, { ok: true, call_id: 'c1' })
      }
      return reply(404, { ok: false })
    })
  })
  return {
    seen,
    state,
    listen: () => new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(server.address().port))),
    close: () => new Promise((resolve) => server.close(resolve)),
  }
}

async function pairIos(port, label = 'My iPhone') {
  const create = await request(port, '/bff/pair/create', { method: 'POST', headers: ownerHeaders })
  const token = JSON.parse(create.text).url.split('#')[1]
  const redeem = await request(port, '/bff/pair/redeem', { method: 'POST', headers: jsonHeaders, body: JSON.stringify({ token, deviceLabel: label, client: 'ios' }) })
  const body = JSON.parse(redeem.text)
  return { handle: body.device.id, bearer: { authorization: `Bearer ${body.deviceToken}`, connection: 'close', ...jsonHeaders } }
}

/** Every minute of the day is inside a window (tests that are not about the hours). */
const ALL_DAY = { windows: [{ start: '00:00', end: '23:59' }, { start: '23:59', end: '00:00' }] }

async function start({ callOwner = { enabled: true, defaultBotKey: BOT }, clock, hours = ALL_DAY } = {}) {
  const key = makeKeyFile()
  const fake = createFakeApns()
  const authority = await fake.listen()
  const hub = createFakeHub()
  if (clock) hub.state.clock = clock
  const hubPort = await hub.listen()
  const secretFile = path.join(key.dir, 'intake-secret')
  const started = await startBff({
    apns: { enabled: true, keyFile: key.file, keyId: KEY_ID, teamId: TEAM_ID, topic: TOPIC, environment: 'sandbox', intakeSecretFile: secretFile },
    apnsAuthorityFor: () => authority,
    callHub: { enabled: true, host: '127.0.0.1', port: hubPort, gatewayId: 'oracle', secret: HUB_SECRET, secretFile: '/nonexistent' },
    callOwner,
    ...(clock ? { now: clock } : {}),
  })
  const secret = fs.readFileSync(secretFile, 'utf8').trim()
  if (hours) fs.writeFileSync(path.join(started.stateDir, 'call-owner.json'), JSON.stringify(hours), { mode: 0o600 })
  return {
    ...started,
    fake,
    hub,
    secret,
    async close() {
      await started.bff.close()
      await fake.close()
      await hub.close()
    },
  }
}

const intake = async (s, body, headers = {}) => {
  const res = await request(s.port, CALL_OWNER_INTAKE_PATH, { method: 'POST', headers: { ...jsonHeaders, [INTAKE_SECRET_HEADER]: s.secret, ...headers }, body: JSON.stringify(body) })
  return { status: res.status, body: res.text ? JSON.parse(res.text) : null }
}
const callOwner = (s, extra = {}) => intake(s, { kind: 'call_owner', bot_key: BOT, reason: REASON, ...extra })

async function withVoipDevices(s, count = 1) {
  const tokens = []
  for (let i = 0; i < count; i += 1) {
    const device = await pairIos(s.port, `phone ${i}`)
    const token = hexToken()
    await request(s.port, VOIP_REGISTER_PATH, { method: 'POST', headers: device.bearer, body: JSON.stringify({ token, environment: 'sandbox' }) })
    tokens.push(token)
  }
  return tokens
}

test('off without BFF_CALL_OWNER: the intake is 404 and the hub is never asked', async () => {
  const s = await start({ callOwner: { enabled: false } })
  try {
    assert.equal((await callOwner(s)).status, 404)
    assert.equal(s.hub.seen.length, 0)
  } finally {
    await s.close()
  }
})

test('auth: no secret, a wrong secret and a request that came through tailscale serve are refused; only POST', async () => {
  const s = await start()
  try {
    await withVoipDevices(s)
    const bad = { kind: 'call_owner', bot_key: BOT, reason: REASON }
    const noSecret = await request(s.port, CALL_OWNER_INTAKE_PATH, { method: 'POST', headers: jsonHeaders, body: JSON.stringify(bad) })
    assert.equal(noSecret.status, 403)
    assert.equal((await intake(s, bad, { [INTAKE_SECRET_HEADER]: 'x'.repeat(40) })).status, 403)
    assert.equal((await intake(s, bad, { 'tailscale-user-login': 'owner@example.com' })).status, 403, 'proxied')
    assert.equal((await intake(s, bad, { 'x-forwarded-for': '1.2.3.4' })).status, 403, 'proxied')
    assert.equal((await request(s.port, CALL_OWNER_INTAKE_PATH, { method: 'GET', headers: { [INTAKE_SECRET_HEADER]: s.secret } })).status, 405)
    assert.equal(s.hub.seen.length, 0)
    assert.equal(s.fake.seen.length, 0)
  } finally {
    await s.close()
  }
})

test('call_owner rings the hub first, then every device with a VoIP token; the opener is the reason; urgency rides in the push; answer is ringing', async () => {
  const s = await start()
  try {
    const tokens = await withVoipDevices(s, 2)
    await pairIos(s.port, 'no voip token')
    const res = await callOwner(s, { urgency: 'urgent' })
    assert.deepEqual([res.status, res.body], [200, { ok: true, decision: 'ringing' }])
    assert.equal(s.hub.seen.length, 1)
    assert.equal(s.hub.seen[0].url, '/call/internal/ring')
    assert.equal(s.hub.seen[0].body.bot_key, BOT)
    assert.equal(s.hub.seen[0].body.opener, REASON)
    assert.equal(s.fake.seen.length, 2)
    assert.deepEqual(s.fake.seen.map((p) => p.token).sort(), [...tokens].sort())
    assert.ok(s.fake.seen.every((p) => p.body.hermes.kind === 'ring' && p.body.hermes.urgency === 'urgent' && p.body.hermes.bot_key === BOT))
  } finally {
    await s.close()
  }
})

test('a briefing rides to the hub as briefing_context, cleaned and capped, and is never logged, audited or pushed', async () => {
  const s = await start()
  try {
    await withVoipDevices(s)
    const briefing = `Cumartesi\u0007, Ankara yağmurlu — on beş görev gecikmiş. ${'x'.repeat(2000)}`
    const res = await callOwner(s, { briefing })
    assert.deepEqual([res.status, res.body], [200, { ok: true, decision: 'ringing' }])
    const sent = s.hub.seen[0].body
    assert.equal(sent.briefing_context, briefingFromBody(briefing))
    assert.equal(sent.briefing_context.length, BRIEFING_CONTEXT_MAX)
    assert.ok(sent.briefing_context.startsWith('Cumartesi , Ankara yağmurlu, on beş'), 'control character and dash cleaned')
    const audit = fs.readFileSync(path.join(s.stateDir, 'audit.log'), 'utf8')
    const everything = [...s.logs, audit, ...s.fake.seen.map((p) => JSON.stringify(p.body))].join('\n')
    assert.ok(!everything.includes('yağmurlu') && !everything.includes('gecikmiş'))
  } finally {
    await s.close()
  }
})

test('without a briefing the hub request carries none; a briefing of only control characters is dropped', async () => {
  const s = await start()
  try {
    await withVoipDevices(s)
    await callOwner(s)
    assert.equal('briefing_context' in s.hub.seen[0].body, false)
    assert.equal(briefingFromBody(undefined), '')
    assert.equal(briefingFromBody('\u0007\n\t  '), '')
    assert.equal(briefingFromBody('a – b'), 'a, b')
  } finally {
    await s.close()
  }
})

test('the reason never reaches a log line, the audit log or a push payload', async () => {
  const s = await start()
  try {
    await withVoipDevices(s)
    await callOwner(s)
    const audit = fs.readFileSync(path.join(s.stateDir, 'audit.log'), 'utf8')
    const records = audit.split('\n').filter(Boolean).map((l) => JSON.parse(l))
    assert.ok(records.some((r) => r.event === 'call_owner.request' && r.detail.decision === 'ringing'))
    const everything = [...s.logs, audit, ...s.fake.seen.map((p) => JSON.stringify(p.body))].join('\n')
    assert.ok(!everything.includes('Sunucu') && !everything.includes(REASON) && !everything.includes(s.secret) && !everything.includes(HUB_SECRET))
  } finally {
    await s.close()
  }
})

test('limits: a second check-in inside 10 minutes is refused with no ring; urgent skips the spacing; the 9th call in a day is refused even when urgent', async () => {
  let t = 1_800_000_000_000
  const s = await start({ clock: () => t })
  try {
    await withVoipDevices(s)
    assert.equal((await callOwner(s)).body.decision, 'ringing')
    const second = await callOwner(s)
    assert.match(second.body.decision, /^refused: called too recently/)
    assert.equal(s.hub.seen.length, 1, 'a refused request never reaches the hub')
    t += 10 * 60_000 + 1
    assert.equal((await callOwner(s)).body.decision, 'ringing', 'spacing over')
    assert.equal((await callOwner(s, { urgency: 'urgent' })).body.decision, 'ringing', 'urgent is not spaced')
    for (let i = 3; i < CALLS_PER_DAY; i += 1) assert.equal((await callOwner(s, { urgency: 'urgent' })).body.decision, 'ringing')
    const ninth = await callOwner(s, { urgency: 'urgent' })
    assert.match(ninth.body.decision, /^refused: daily call limit/)
    t += 24 * 3_600_000 + 1
    assert.equal((await callOwner(s)).body.decision, 'ringing', 'the day window rolls')
  } finally {
    await s.close()
  }
})

test('refusals are calm and spend no slot: no phone set up, the owner already in a call, a hub that is down, a bad request', async () => {
  const s = await start()
  try {
    assert.match((await callOwner(s)).body.decision, /^refused: no phone/)
    await withVoipDevices(s)
    assert.match((await callOwner(s, { reason: '   ' })).body.decision, /^refused: a reason is needed/)
    assert.match((await intake(s, { kind: 'call_owner', bot_key: 'nope', reason: 'x' })).body.decision, /^refused: unknown bot/)
    assert.match((await intake(s, { kind: 'dance', bot_key: BOT })).body.decision, /^refused: unknown request/)
    s.hub.state.ringStatus = 409
    assert.match((await callOwner(s)).body.decision, /^refused: the owner is already in a call/)
    s.hub.state.ringStatus = 503
    s.hub.state.ringCode = 'unavailable'
    assert.match((await callOwner(s)).body.decision, /^refused: the call could not be started/)
    s.hub.state.ringStatus = 200
    assert.equal((await callOwner(s)).body.decision, 'ringing', 'failed attempts did not use the 10 minute slot')
    assert.equal(s.fake.seen.length, 1, 'nothing was pushed for a refused ring')
  } finally {
    await s.close()
  }
})

test('end_call asks the hub to end that bot call: ended, then refused when there is none', async () => {
  const s = await start()
  try {
    await withVoipDevices(s)
    await callOwner(s)
    const ended = await intake(s, { kind: 'end_call', bot_key: BOT })
    assert.deepEqual([ended.status, ended.body], [200, { ok: true, decision: 'ended' }])
    assert.deepEqual(s.hub.seen.at(-1), { url: '/call/internal/end', secret: HUB_SECRET, body: { bot_key: BOT } })
    assert.match((await intake(s, { kind: 'end_call', bot_key: BOT })).body.decision, /^refused: there is no call to end/)
  } finally {
    await s.close()
  }
})

test('standby asks the hub to put that bot call in standby: standby, then refused when there is no call', async () => {
  const s = await start()
  try {
    await withVoipDevices(s)
    assert.match((await intake(s, { kind: 'standby', bot_key: BOT })).body.decision, /^refused: there is no call/)
    await callOwner(s)
    const done = await intake(s, { kind: 'standby', bot_key: BOT })
    assert.deepEqual([done.status, done.body], [200, { ok: true, decision: 'standby' }])
    assert.deepEqual(s.hub.seen.at(-1), { url: '/call/internal/standby', secret: HUB_SECRET, body: { bot_key: BOT, on: true } })
    assert.equal((await intake(s, { kind: 'standby', bot_key: 'nope' })).body.decision, 'refused: unknown bot')
  } finally {
    await s.close()
  }
})

test('openerFromReason: one line, no dashes or control characters, at most 200 characters; the limiter is a pure window', () => {
  assert.equal(openerFromReason('Disk dolu — onay lazım\n\tlütfen'), 'Disk dolu, onay lazım lütfen')
  assert.equal(openerFromReason(' \n '), null)
  assert.equal(openerFromReason(undefined), null)
  assert.ok(openerFromReason('a'.repeat(500)).length <= OPENER_MAX)
  const limiter = createCallLimiter({ now: () => 0 })
  const first = limiter.reserve('checkin')
  assert.equal(limiter.reserve('checkin').ok, false)
  limiter.release(first.slot)
  assert.equal(limiter.reserve('checkin').ok, true)
})

// ---- owner policy 2026-10-13: allowed hours, and the phone-first channel order -------------------------------

const ISTANBUL_NOON = Date.UTC(2027, 0, 15, 9, 0) // 12:00 in Istanbul (UTC+3)
const ISTANBUL_15H = Date.UTC(2027, 0, 15, 12, 0)
const PUSH_EVENT_PATH = '/bff/internal/push-event'
const PENDING = '/bff/call-owner/pending'

const hubEvent = (s, event) =>
  request(s.port, PUSH_EVENT_PATH, { method: 'POST', headers: { ...jsonHeaders, [INTAKE_SECRET_HEADER]: s.secret }, body: JSON.stringify({ type: 'call.state', botKey: BOT, startedAt: 1, ...event }) })
const ringIds = (s) => s.hub.seen.filter((h) => h.url === '/call/internal/ring')
const callIdOfRing = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const desktopHere = (s, at) => writePresence(s.home, 'desktop', true, at)

test('hours: outside every window a check-in is refused with no hub call and no slot spent; inside it rings', async () => {
  let t = ISTANBUL_15H
  const s = await start({ clock: () => t, hours: null })
  try {
    await withVoipDevices(s)
    const refused = await callOwner(s)
    assert.equal(refused.body.decision, 'refused: outside the hours you allow calls')
    assert.equal(s.hub.seen.length, 0)
    assert.equal(s.fake.seen.length, 0)
    t = ISTANBUL_NOON
    assert.equal((await callOwner(s)).body.decision, 'ringing', 'the refusal did not spend the 10 minute slot')
  } finally {
    await s.close()
  }
})

test('hours: urgent ignores the windows by default but still obeys the day cap; urgentBreaksWindows=false stops it', async () => {
  const t = ISTANBUL_15H
  const s = await start({ clock: () => t, hours: null })
  try {
    await withVoipDevices(s)
    for (let i = 0; i < CALLS_PER_DAY; i += 1) assert.equal((await callOwner(s, { urgency: 'urgent' })).body.decision, 'ringing')
    assert.match((await callOwner(s, { urgency: 'urgent' })).body.decision, /^refused: daily call limit/)
    fs.writeFileSync(path.join(s.stateDir, 'call-owner.json'), JSON.stringify({ urgentBreaksWindows: false }), { mode: 0o600 })
    assert.equal((await callOwner(s, { urgency: 'urgent' })).body.decision, 'refused: outside the hours you allow calls', 'edits apply without a restart')
  } finally {
    await s.close()
  }
})

test('hours: an invalid call-owner.json means the defaults and one log line', async () => {
  const s = await start({ clock: () => ISTANBUL_15H, hours: null })
  try {
    await withVoipDevices(s)
    fs.writeFileSync(path.join(s.stateDir, 'call-owner.json'), '{"windows":[{"start":"25:00","end":"x"}]}', { mode: 0o600 })
    assert.equal((await callOwner(s)).body.decision, 'refused: outside the hours you allow calls')
    await callOwner(s)
    assert.equal(s.logs.filter((l) => l.includes('call-owner.json is not valid')).length, 1)
  } finally {
    await s.close()
  }
})

test('isInsideWindows: defaults, edges, overnight windows and daylight saving', () => {
  const at = (iso) => Date.parse(iso)
  assert.equal(isInsideWindows(DEFAULT_WINDOW_CONFIG, at('2027-01-15T09:00:00Z')), true, '12:00 Istanbul')
  assert.equal(isInsideWindows(DEFAULT_WINDOW_CONFIG, at('2027-01-15T09:59:00Z')), true)
  assert.equal(isInsideWindows(DEFAULT_WINDOW_CONFIG, at('2027-01-15T10:00:00Z')), false, 'end is exclusive')
  assert.equal(isInsideWindows(DEFAULT_WINDOW_CONFIG, at('2027-01-15T15:00:00Z')), true, '18:00')
  assert.equal(isInsideWindows(DEFAULT_WINDOW_CONFIG, at('2027-01-15T17:00:00Z')), false, '20:00')
  const night = { timezone: 'Europe/Istanbul', windows: [{ start: '22:00', end: '02:00' }], urgentBreaksWindows: true }
  assert.equal(isInsideWindows(night, at('2027-01-15T20:00:00Z')), true, '23:00')
  assert.equal(isInsideWindows(night, at('2027-01-15T22:30:00Z')), true, '01:30')
  assert.equal(isInsideWindows(night, at('2027-01-15T23:00:00Z')), false, '02:00')
  // Berlin is UTC+1 in winter and UTC+2 in summer: 12:30 local is a different UTC hour in each season
  const berlin = { timezone: 'Europe/Berlin', windows: [{ start: '12:00', end: '13:00' }], urgentBreaksWindows: true }
  assert.equal(isInsideWindows(berlin, at('2027-01-15T11:30:00Z')), true)
  assert.equal(isInsideWindows(berlin, at('2027-07-15T11:30:00Z')), false, '13:30 in summer')
  assert.equal(isInsideWindows(berlin, at('2027-07-15T10:30:00Z')), true, '12:30 in summer')
  assert.equal(isInsideWindows(berlin, at('2027-03-28T10:30:00Z')), true, 'the day the clocks change: 12:30 local is UTC+2')
})

test('parseWindowConfig: defaults for missing fields; bad time, zone, equal bounds and non-objects are invalid', () => {
  assert.deepEqual(parseWindowConfig({}).config, { timezone: 'Europe/Istanbul', windows: DEFAULT_WINDOW_CONFIG.windows, urgentBreaksWindows: true })
  assert.equal(parseWindowConfig({ timezone: 'Mars/Base' }).ok, false)
  assert.equal(parseWindowConfig({ windows: [{ start: '10:00', end: '10:00' }] }).ok, false)
  assert.equal(parseWindowConfig({ windows: [{ start: '9:00', end: '10:00' }] }).ok, false)
  assert.equal(parseWindowConfig({ urgentBreaksWindows: 'yes' }).ok, false)
  assert.equal(parseWindowConfig([]).ok, false)
  assert.equal(parseWindowConfig({ windows: [] }).ok, true, 'no windows: only urgent calls get through')
})

test('fallback: a phone ring that ends no_answer with a fresh desktop creates ONE fresh hub ring, no VoIP push, no new slot', async () => {
  const t = ISTANBUL_NOON
  const s = await start({ clock: () => t })
  try {
    await withVoipDevices(s)
    await callOwner(s)
    desktopHere(s, t - 30_000)
    await hubEvent(s, { callId: callIdOfRing(1), state: 'ended', endedReason: 'no_answer', origin: 'ring' })
    assert.equal(ringIds(s).length, 2)
    assert.equal(ringIds(s)[1].body.opener, REASON, 'same opener, never logged')
    assert.equal(s.fake.seen.length, 1, 'the desktop ring sends no second push')
    const pending = JSON.parse((await request(s.port, PENDING, { headers: ownerHeaders })).text)
    assert.deepEqual(pending.rings.map((r) => r.call_id), [callIdOfRing(2)])
    // the desktop ring ending unanswered is the end of the series
    await hubEvent(s, { callId: callIdOfRing(2), state: 'ended', endedReason: 'no_answer', origin: 'ring' })
    assert.equal(ringIds(s).length, 2)
    assert.deepEqual(JSON.parse((await request(s.port, PENDING, { headers: ownerHeaders })).text).rings, [])
    assert.ok(!s.logs.join('\n').includes('Sunucu'))
  } finally {
    await s.close()
  }
})

test('fallback: a stale or absent desktop, an answered ring, a declined ring and a call the owner started never ring the desktop', async () => {
  const t = ISTANBUL_NOON
  const s = await start({ clock: () => t })
  try {
    await withVoipDevices(s)
    await callOwner(s)
    await hubEvent(s, { callId: callIdOfRing(1), state: 'ended', endedReason: 'no_answer' })
    assert.equal(ringIds(s).length, 1, 'no desktop presence')
    await callOwner(s, { urgency: 'urgent' })
    desktopHere(s, t - 91_000)
    await hubEvent(s, { callId: callIdOfRing(2), state: 'ended', endedReason: 'no_answer' })
    assert.equal(ringIds(s).length, 2, 'stale desktop (91 s)')
    desktopHere(s, t - 5_000)
    await callOwner(s, { urgency: 'urgent' })
    await hubEvent(s, { callId: callIdOfRing(3), state: 'active', ownerHandle: 'devA00001' })
    await hubEvent(s, { callId: callIdOfRing(3), state: 'ended', endedReason: 'ended_by_owner' })
    assert.equal(ringIds(s).length, 3, 'answered')
    await callOwner(s, { urgency: 'urgent' })
    await hubEvent(s, { callId: callIdOfRing(4), state: 'ended', endedReason: 'declined' })
    assert.equal(ringIds(s).length, 4, 'declined ends the series')
    await hubEvent(s, { callId: callIdOfRing(99), state: 'ended', endedReason: 'no_answer' })
    assert.equal(ringIds(s).length, 4, 'a call this BFF never rang')
  } finally {
    await s.close()
  }
})

test('pending: needs authentication, lists only live unanswered rings with the push facts and no text', async () => {
  const t = ISTANBUL_NOON
  const s = await start({ clock: () => t })
  try {
    assert.equal((await request(s.port, PENDING, { headers: {} })).status, 403, 'no credential at all')
    await withVoipDevices(s)
    await callOwner(s, { urgency: 'urgent' })
    const device = await pairIos(s.port)
    const res = await request(s.port, PENDING, { headers: device.bearer })
    assert.equal(res.status, 200)
    const body = JSON.parse(res.text)
    assert.equal(body.rings.length, 1)
    assert.deepEqual(Object.keys(body.rings[0]).sort(), ['bot_key', 'bot_name', 'call_id', 'channel', 'expires_at', 'urgency'])
    assert.deepEqual([body.rings[0].bot_key, body.rings[0].bot_name, body.rings[0].urgency], [BOT, 'Hermes Bot', 'urgent'])
    assert.ok(!res.text.includes('Sunucu'))
    await hubEvent(s, { callId: callIdOfRing(1), state: 'active', ownerHandle: 'devA00001' })
    assert.deepEqual(JSON.parse((await request(s.port, PENDING, { headers: device.bearer })).text).rings, [], 'answered rings leave the list')
  } finally {
    await s.close()
  }
})

test('pending: 404 while call-owner is off', async () => {
  const s = await start({ callOwner: { enabled: false } })
  try {
    assert.equal((await request(s.port, PENDING, { headers: ownerHeaders })).status, 404)
  } finally {
    await s.close()
  }
})

// ---- desktop ring panel: answer / decline a pending ring, the opener, the desktop heartbeat ------------------

const ANSWER = (n) => `/bff/call-owner/pending/${callIdOfRing(n)}/answer`
const DECLINE = (n) => `/bff/call-owner/pending/${callIdOfRing(n)}/decline`
const DESKTOP = '/bff/call-owner/desktop'
const post = (s, route, headers = ownerHeaders, body = '{}') => request(s.port, route, { method: 'POST', headers: { ...jsonHeaders, ...headers }, body })

/** A phone ring that ended no_answer with the desktop present: the live ring is call 2 (channel desktop). */
async function desktopRinging(s, t) {
  await withVoipDevices(s)
  await callOwner(s)
  desktopHere(s, t - 30_000)
  await hubEvent(s, { callId: callIdOfRing(1), state: 'ended', endedReason: 'no_answer', origin: 'ring' })
}

test('pending: the opener is listed for the desktop only, never for a paired phone, and only for a desktop ring', async () => {
  const t = ISTANBUL_NOON
  const s = await start({ clock: () => t })
  try {
    await withVoipDevices(s)
    await callOwner(s)
    const phoneRing = JSON.parse((await request(s.port, PENDING, { headers: ownerHeaders })).text).rings[0]
    assert.equal(phoneRing.channel, 'phone')
    assert.equal('opener' in phoneRing, false, 'a phone ring carries no opener')
    desktopHere(s, t - 30_000)
    await hubEvent(s, { callId: callIdOfRing(1), state: 'ended', endedReason: 'no_answer', origin: 'ring' })
    const desktop = JSON.parse((await request(s.port, PENDING, { headers: ownerHeaders })).text).rings[0]
    assert.deepEqual([desktop.channel, desktop.opener], ['desktop', REASON])
    const phone = await pairIos(s.port)
    assert.equal('opener' in JSON.parse((await request(s.port, PENDING, { headers: phone.bearer })).text).rings[0], false, 'a paired phone never sees the opener')
  } finally {
    await s.close()
  }
})

test('answer: ends the hub ring as answered_elsewhere, returns the bot and the opener, and the ring is gone', async () => {
  const t = ISTANBUL_NOON
  const s = await start({ clock: () => t })
  try {
    await desktopRinging(s, t)
    assert.equal((await post(s, ANSWER(2), {})).status, 403, 'needs authentication')
    const res = await post(s, ANSWER(2))
    assert.equal(res.status, 200)
    assert.deepEqual(JSON.parse(res.text), { ok: true, bot_key: BOT, bot_name: 'Hermes Bot', opener: REASON })
    assert.deepEqual(s.hub.seen.at(-1), { url: '/call/internal/end', secret: HUB_SECRET, body: { call_id: callIdOfRing(2), reason: 'answered_elsewhere' } })
    assert.deepEqual(JSON.parse((await request(s.port, PENDING, { headers: ownerHeaders })).text).rings, [])
    assert.equal((await post(s, ANSWER(2))).status, 404, 'a second answer finds nothing')
    assert.ok(!s.logs.join('\n').includes('Sunucu'))
  } finally {
    await s.close()
  }
})

test('decline: ends the hub ring as declined and returns no opener; unknown ring is 404; GET is refused', async () => {
  const t = ISTANBUL_NOON
  const s = await start({ clock: () => t })
  try {
    await desktopRinging(s, t)
    assert.equal((await post(s, DECLINE(9))).status, 404)
    assert.equal((await request(s.port, ANSWER(2), { headers: ownerHeaders })).status, 405)
    const res = await post(s, DECLINE(2))
    assert.deepEqual(JSON.parse(res.text), { ok: true, bot_key: BOT, bot_name: 'Hermes Bot' })
    assert.equal(s.hub.seen.at(-1).body.reason, 'declined')
  } finally {
    await s.close()
  }
})

test('desktop heartbeat: POST {active:true} lets the fallback ring without touching presence.json; active:false clears it', async () => {
  const t = ISTANBUL_NOON
  const s = await start({ clock: () => t })
  try {
    await withVoipDevices(s)
    assert.equal((await post(s, DESKTOP, ownerHeaders, '{"active":"yes"}')).status, 400)
    assert.equal((await post(s, DESKTOP, {}, '{"active":true}')).status, 403)
    assert.equal((await post(s, DESKTOP, ownerHeaders, '{"active":false}')).status, 200)
    await callOwner(s)
    await hubEvent(s, { callId: callIdOfRing(1), state: 'ended', endedReason: 'no_answer', origin: 'ring' })
    assert.equal(ringIds(s).length, 1, 'no heartbeat: no desktop ring')
    assert.equal((await post(s, DESKTOP, ownerHeaders, '{"active":true}')).status, 200)
    assert.equal(fs.existsSync(path.join(s.home, 'runtime', 'presence.json')), false, 'the Telegram presence file stays untouched')
    await callOwner(s, { urgency: 'urgent' })
    await hubEvent(s, { callId: callIdOfRing(2), state: 'ended', endedReason: 'no_answer', origin: 'ring' })
    assert.equal(ringIds(s).length, 3, 'the heartbeat is enough for the fallback ring')
  } finally {
    await s.close()
  }
})
