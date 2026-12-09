#!/usr/bin/env node
/**
 * S07 live probe (LIVE items A20-A22). NOT run in cloud sessions: it needs the
 * deployed box on the tailnet. The owner runs it from a tailnet device.
 *
 *   BFF_URL=https://<box>.<tailnet>.ts.net:9443 \
 *   BFF_DEVICE_COOKIE=<value of the bff_device cookie from a paired phone> \
 *   node Box/bff/probes/probe-live-bff-security.mjs [ssrf|error-hygiene|revoke|all]
 *
 * The cookie is read from the environment at run time and never printed. Tailnet
 * identity is injected by `tailscale serve`, so run this from the owner's laptop
 * for the "desktop" calls; the phone calls use the cookie header explicitly.
 */

const base = (process.env.BFF_URL || '').replace(/\/$/, '')
const cookie = process.env.BFF_DEVICE_COOKIE ? `bff_device=${process.env.BFF_DEVICE_COOKIE}` : ''
const scenario = process.argv[2] || 'all'

if (!base) {
  console.error('Set BFF_URL=https://<box>.<tailnet>.ts.net:9443 first.')
  process.exit(2)
}

let failures = 0
const check = (name, ok, detail = '') => {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : `  ${detail}`}`)
  if (!ok) failures++
}

async function call(path, { method = 'GET', phone = false, body } = {}) {
  const headers = { 'content-type': 'application/json' }
  if (phone && cookie) headers.cookie = cookie
  const res = await fetch(`${base}${path}`, { method, headers, body: body ? JSON.stringify(body) : undefined })
  const text = await res.text()
  let json = null
  try {
    json = JSON.parse(text)
  } catch {
    /* not json */
  }
  return { status: res.status, text, json }
}

async function ssrf() {
  const targets = [
    'https://169.254.169.254/',
    'https://100.64.0.1/',
    'http://127.0.0.1/',
    'https://printer.local/',
    'https://metadata.google.internal/',
  ]
  for (const target of targets) {
    const res = await call(`/bff/link-preview?url=${encodeURIComponent(target)}`)
    const plain = res.status === 200 && res.json?.kind === 'plain' && res.json?.url === target
    const clean = !/Error|ENOTFOUND|ECONN|\sat\s/.test(res.text)
    check(`ssrf ${target} -> plain, no error text`, plain && clean, res.text.slice(0, 120))
  }
  console.log('Now run: journalctl -u hermes-bff --since "2 minutes ago"   (expect no fetch line for these targets)')
}

async function errorHygiene() {
  // Point the BFF at a dead gateway (HERMES_GATEWAY_URL) before running this scenario.
  const snap = await call('/bff/snapshot')
  check(
    'snapshot failure is the generic envelope',
    snap.status === 502 && snap.json?.error?.code === 'snapshot_unavailable' && !/ECONN|connect/.test(snap.text),
    snap.text.slice(0, 120),
  )
  const anon = await fetch(`${base}/bff/devices`, { headers: { 'tailscale-user-login': 'nobody@example.com' } })
  const text = await anon.text()
  check('wrong identity is generic', !/allowlist|loopback/.test(text), text.slice(0, 120))
  console.log('Now run: journalctl -u hermes-bff --since "2 minutes ago"   (expect lines starting "error <code>:")')
}

async function revoke() {
  if (!cookie) {
    console.log('SKIP  revoke: set BFF_DEVICE_COOKIE (a paired phone cookie)')
    return
  }
  const list = await call('/bff/devices')
  const ids = (list.json?.devices || []).map((d) => d.id)
  const phoneList = await call('/bff/devices', { phone: true })
  check('phone sees only its own row', (phoneList.json?.devices || []).length === 1, `rows=${phoneList.json?.devices?.length}`)
  const sibling = ids.find((id) => id !== phoneList.json?.devices?.[0]?.id)
  if (sibling) {
    const res = await call(`/bff/devices/${encodeURIComponent(sibling)}`, { method: 'DELETE', phone: true })
    check('phone cannot revoke a sibling', res.status === 403 && res.json?.error?.code === 'forbidden', res.text.slice(0, 120))
  } else {
    console.log('SKIP  sibling revoke: pair a second device first')
  }
  const push = await call('/bff/push/test', { method: 'POST', phone: true, body: { title: 'x', body: 'y' } })
  check('phone cannot trigger push test', push.status === 403, `status=${push.status}`)
}

const scenarios = { ssrf, 'error-hygiene': errorHygiene, revoke }
const run = scenario === 'all' ? Object.values(scenarios) : [scenarios[scenario]]
if (run.some((fn) => !fn)) {
  console.error('Unknown scenario. Use ssrf, error-hygiene, revoke or all.')
  process.exit(2)
}
for (const fn of run) await fn()
process.exit(failures ? 1 : 0)
