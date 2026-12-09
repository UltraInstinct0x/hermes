/**
 * tests/s07-harness.mjs — a real BFF on an ephemeral port with a temp state dir
 * and fakes only (no network, no real DNS), shared by the S07 security tests.
 */

import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { createServer } from '../server.mjs'
import { request } from './helpers.mjs'

export const OWNER_LOGIN = 'owner@example.com'
export const ownerHeaders = { 'tailscale-user-login': OWNER_LOGIN }
export const jsonHeaders = { 'content-type': 'application/json' }

/** Start a BFF. `logs` collects every log line the server writes. */
export async function startBff(overrides = {}) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'bff-s07-'))
  const stateDir = path.join(home, 'runtime', 'bff')
  const logs = []
  const bff = createServer({
    hermesHome: home,
    stateDir,
    gatewayUrl: 'http://127.0.0.1:9',
    gatewayToken: 'sk-test-0000',
    allowedLogin: OWNER_LOGIN,
    log: (line) => logs.push(String(line)),
    ...overrides,
  })
  const addr = await bff.listen(0)
  return { bff, port: addr.port, home, logs, stateDir }
}

/** Pair one device through the real create + redeem routes. */
export async function pairDevice(port, label = 'phone') {
  const create = await request(port, '/bff/pair/create', { method: 'POST', headers: ownerHeaders })
  const token = JSON.parse(create.text).url.split('#')[1]
  const redeem = await request(port, '/bff/pair/redeem', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ token, deviceLabel: label }),
  })
  const secret = redeem.headers['set-cookie'][0].split(';')[0].split('=')[1]
  // `id` is the public handle (list, DELETE url, audit); the cookie value is the separate secret.
  return { id: JSON.parse(redeem.text).device.id, secret, cookie: `bff_device=${secret}`, token, setCookie: redeem.headers['set-cookie'][0] }
}

export function envelope(code, message) {
  return { ok: false, error: { code, message } }
}
