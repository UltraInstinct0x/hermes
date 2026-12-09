/**
 * Live Activity end-to-end against isolated-bff.mjs: a paired phone with an always-on base bubble, a real turn on the
 * isolated `hermes serve`, and the fake APNs log. It measures the seconds from the turn's end (`running.state rows=0`)
 * to the first base update that says idle, in two cases:
 *   A. the phone's last beat said "in front" and its away never arrived (22 Oct 19:02);
 *   B. the phone sent its away (what the background-time grant makes possible).
 */
import fs from 'node:fs'
import path from 'node:path'

import { request, wsConnect } from '../helpers.mjs'
import { hexToken } from '../apns-harness.mjs'

const dir = process.env.E2E_DIR
const port = Number(process.env.E2E_PORT || 8891)
const owner = { 'tailscale-user-login': 'owner@example.com' }
const json = { 'content-type': 'application/json' }
const apnsFile = path.join(dir, 'apns.jsonl')
const bffLog = path.join(dir, 'bff.log')
let failures = 0
const report = (ok, name, evidence) => {
  if (!ok) failures += 1
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}\n     ${evidence}`)
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const post = (p, headers, body) => request(port, p, { method: 'POST', headers: { ...json, ...headers }, body: JSON.stringify(body) })
const apnsLines = () => (fs.existsSync(apnsFile) ? fs.readFileSync(apnsFile, 'utf8').trim().split('\n').filter(Boolean).map((l) => JSON.parse(l)) : [])
const logLines = () => fs.readFileSync(bffLog, 'utf8').split('\n')

const create = await post('/bff/pair/create', owner, {})
const token = JSON.parse(create.text).url.split('#')[1]
const redeem = JSON.parse((await post('/bff/pair/redeem', {}, { token, deviceLabel: 'e2e iPhone LA', client: 'ios' })).text)
const phone = { authorization: `Bearer ${redeem.deviceToken}` }
const baseToken = hexToken()
const mine = (p) => p.token === baseToken.slice(0, 6)
await post('/bff/push/apns/register', phone, { deviceToken: hexToken(), environment: 'sandbox', prefs: { approvals: true, notifications: true, alwaysOn: true, call: true } })
const reg = await post('/bff/push/apns/register', phone, { activity: { id: 'e2e-base', kind: 'base', token: baseToken } })
report(reg.status === 200, 'phone registers an always-on base bubble', `register activity -> ${reg.status}`)

const ws = await wsConnect(port, '/api/ws', owner)
const pending = new Map()
let nextId = 1
;(async () => {
  for (;;) {
    let msg
    try { msg = JSON.parse(await ws.nextMessage()) } catch { continue }
    if (msg.id != null && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id) }
  }
})()
const call = (method, params) => new Promise((resolve) => { const id = nextId++; pending.set(id, resolve); ws.send(JSON.stringify({ jsonrpc: '2.0', id, method, params })) })
const sid = (await call('session.create', { title: 'e2e live activity' })).result.session_id

async function turnAndMeasure(label, beforeTurn, { budgetS }) {
  await sleep(7000) // the plugin posts running.state at most every 5 s: start from a quiet gap
  await beforeTurn()
  const mark = logLines().length
  const seenBefore = apnsLines().length
  const submitted = await Promise.race([call('prompt.submit', { session_id: sid, text: `Write the numbers one to forty in English words, comma separated, then the word ${label}-OK.` }), sleep(30_000).then(() => ({ error: 'no answer in 30 s' }))])
  if (submitted.error) return { error: `prompt.submit: ${JSON.stringify(submitted.error)}` }
  // the turn's end as the BFF saw it
  let endAt = null
  for (let i = 0; i < 240 && !endAt; i++) {
    await sleep(250)
    const line = logLines().slice(mark).find((l) => /running\.state .* rows=0/.test(l))
    if (line) endAt = Date.parse(`1970-01-01T${line.slice(0, 12)}Z`) // the BFF log stamp
  }
  if (!endAt) return { error: 'no rows=0 seen in 60 s' }
  let idleAt = null
  let idle = null
  for (let i = 0; i < (budgetS + 20) * 4 && !idleAt; i++) {
    await sleep(250)
    const stamp = (p) => Date.parse(`1970-01-01T${p.at}Z`)
    // the first push to THIS phone's bubble at or after the turn's end that says nothing is running
    idle = apnsLines().slice(seenBefore).find((p) => mine(p) && p.pushType === 'liveactivity' && stamp(p) >= endAt && (p.body?.aps?.['content-state']?.running ?? []).length === 0)
    if (idle) idleAt = Date.parse(`1970-01-01T${idle.at}Z`) // the fake APNs stamp (UTC time of day)
  }
  const deferred = logLines().slice(mark).filter((l) => /deferred reason=app_in_foreground/.test(l)).length
  return { seconds: idleAt ? (idleAt - endAt) / 1000 : null, deferred, event: idle?.body?.aps?.event }
}

// A. last beat "in front", the away never comes (the incident). Window 45 s + a 15 s pass + the 5 s urgent gap.
const a = await turnAndMeasure('ALPHA', () => post('/bff/presence', phone, { surface: 'phone', active: true }), { budgetS: 65 })
report(a.seconds !== null && a.seconds <= 65, 'A. away lost: the lock screen says idle within one 45 s window plus a pass', a.error ?? `idle after ${a.seconds} s (was up to ~105 s with the 90 s window and the 30 s gap), held back ${a.deferred}x with reason app_in_foreground, aps.event=${a.event}`)

// B. the phone says away as it locks (the background-time grant): the box takes over at once.
await post('/bff/presence', phone, { surface: 'phone', active: true })
await sleep(1000)
const b = await turnAndMeasure('BRAVO', async () => { await post('/bff/presence', phone, { surface: 'phone', active: false }) }, { budgetS: 10 })
report(b.seconds !== null && b.seconds <= 7, 'B. away delivered: the lock screen says idle within seconds of the turn end', b.error ?? `idle after ${b.seconds} s, aps.event=${b.event}`)

ws.close()
console.log(`\n${failures === 0 ? 'ALL PASS' : `${failures} FAILED`}  session=${sid}`)
process.exit(failures)
