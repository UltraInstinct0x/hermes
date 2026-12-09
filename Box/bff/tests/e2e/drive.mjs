/**
 * Phone-alerts end-to-end driver against isolated-bff.mjs (port E2E_PORT) and a real `hermes serve --isolated`.
 * Two surfaces share ONE session through the BFF's /api/ws proxy: "desktop" (owner identity) and "phone" (a paired
 * iOS device). Each step prints a PASS/FAIL line with the real evidence. Exit code = number of failures.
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

/** A JSON-RPC client over the BFF websocket that keeps every frame it saw. */
async function surface(name, headers) {
  const ws = await wsConnect(port, '/api/ws', headers)
  const frames = []
  const pending = new Map()
  let nextId = 1
  ;(async () => {
    for (;;) {
      const raw = await ws.nextMessage()
      let msg
      try { msg = JSON.parse(raw) } catch { continue }
      frames.push(msg)
      if (msg.id != null && pending.has(msg.id)) {
        pending.get(msg.id)(msg)
        pending.delete(msg.id)
      }
    }
  })()
  return {
    name,
    frames,
    call(method, params, timeoutMs = 30_000) {
      const id = nextId++
      ws.send(JSON.stringify({ jsonrpc: '2.0', id, method, params }))
      return new Promise((resolve, reject) => {
        pending.set(id, resolve)
        setTimeout(() => reject(new Error(`${name} ${method} timed out`)), timeoutMs)
      })
    },
    saw: (text) => frames.some((f) => JSON.stringify(f).includes(text)),
    close: () => ws.close(),
  }
}

async function waitFor(pred, ms = 120_000) {
  const end = Date.now() + ms
  while (Date.now() < end) {
    if (pred()) return true
    await sleep(500)
  }
  return false
}

// --- pair the phone (iOS client) and register its APNs token ---
const create = await post('/bff/pair/create', owner, {})
const token = JSON.parse(create.text).url.split('#')[1]
const redeem = JSON.parse((await post('/bff/pair/redeem', {}, { token, deviceLabel: 'e2e iPhone', client: 'ios' })).text)
const phoneAuth = { authorization: `Bearer ${redeem.deviceToken}` }
const myToken = hexToken()
const mine = (p) => p.token === myToken.slice(0, 6)
const reg = await post('/bff/push/apns/register', phoneAuth, { deviceToken: myToken, environment: 'sandbox', prefs: { approvals: true, notifications: true, alwaysOn: false, call: true } })
report(reg.status === 200, 'phone pairs and registers an APNs token', `register -> ${reg.status}`)

const desktop = await surface('desktop', owner)
const phone = await surface('phone', phoneAuth)

const created = await desktop.call('session.create', { title: 'e2e phone alerts' })
const sid = created.result?.session_id ?? created.result?.id
report(Boolean(sid), 'desktop creates a session through the BFF', `session.create -> ${JSON.stringify(created.result ?? created.error).slice(0, 160)}`)
const stored = created.result?.stored_session_id
const resumed = await phone.call('session.resume', { session_id: stored })
const phoneSid = resumed.result?.session_id
report(!resumed.error && Boolean(phoneSid), 'phone resumes the same stored session', `session.resume ${stored} -> ${resumed.error ? JSON.stringify(resumed.error) : `live ${phoneSid}`}`)
const sidOf = (s) => (s === phone ? phoneSid : sid)

async function turn(from, other, marker) {
  const before = apnsLines().length
  const r = await from.call('prompt.submit', { session_id: sidOf(from), text: `Reply with exactly the word ${marker}-OK and nothing else.` })
  if (r.error) return { error: r.error }
  const done = await waitFor(() => from.saw(`${marker}-OK`) && other.saw(`${marker}-OK`))
  await sleep(4000) // the plugin posts after the turn is written; let the intake land
  return { done, newApns: apnsLines().slice(before) }
}

// 1. desktop active -> both surfaces see the turn, NO phone alert (skip reason desktop_active)
await post('/bff/presence', owner, { surface: 'desktop', active: true })
const t1 = await turn(desktop, phone, 'ALPHA')
report(t1.done === true, 'sync desktop -> phone: the reply shows live on both surfaces', `desktop saw=${desktop.saw('ALPHA-OK')} phone saw=${phone.saw('ALPHA-OK')}`)
const alerts1 = (t1.newApns ?? []).filter((p) => p.pushType === 'alert' && mine(p))
const skip1 = logLines().filter((l) => /message\.alert skipped reason=desktop_active/.test(l))
report(alerts1.length === 0 && skip1.length >= 1, 'desktop active: no phone alert, log says desktop_active', `alerts=${alerts1.length} log="${(skip1.at(-1) ?? 'none').trim()}"`)

// 2. desktop away + phone beat fresh (the 22 Oct 17:03 case) -> phone alert with kind reply
await post('/bff/presence', owner, { surface: 'desktop', active: false })
await post('/bff/presence', phoneAuth, { surface: 'phone', active: true })
const t2 = await turn(phone, desktop, 'BRAVO')
report(t2.done === true, 'sync phone -> desktop: the reply shows live on both surfaces', `phone saw=${phone.saw('BRAVO-OK')} desktop saw=${desktop.saw('BRAVO-OK')}`)
const alerts2 = (t2.newApns ?? []).filter((p) => p.pushType === 'alert' && mine(p))
const sent2 = logLines().filter((l) => /message\.alert/.test(l) && !/skipped/.test(l))
report(alerts2.length === 1 && alerts2[0].body?.kind === 'reply', 'desktop away, fresh phone beat: exactly one phone alert, kind=reply', `alerts=${alerts2.length} kind=${alerts2[0]?.body?.kind} log="${(sent2.at(-1) ?? 'none').trim()}"`)

// 3. history agrees on both surfaces (what a reopened app reloads)
const h1 = await desktop.call('session.history', { session_id: sid })
const h2 = await phone.call('session.history', { session_id: phoneSid })
const rows = (h) => (h.result?.messages ?? []).map((m) => `${m.role}:${String(m.content ?? m.text ?? '').slice(0, 24)}`)
report(JSON.stringify(rows(h1)) === JSON.stringify(rows(h2)) && rows(h1).length >= 4, 'history is the same on both surfaces', `desktop=${rows(h1).length} rows phone=${rows(h2).length} rows`)

// 4. one event per reply: no duplicate alert for one messageId
const ids = apnsLines().filter((p) => p.pushType === 'alert' && mine(p)).map((p) => p.at.slice(0, 8) + JSON.stringify(p.body?.aps?.alert))
report(new Set(ids).size === ids.length, 'one alert per reply per device (no duplicates)', `alerts total=${ids.length} unique=${new Set(ids).size}`)

desktop.close()
phone.close()
console.log(`\n${failures === 0 ? 'ALL PASS' : `${failures} FAILED`}  session=${sid}`)
process.exit(failures)
