/**
 * tests/apns-harness.mjs: a FAKE APNs server (node:http2, cleartext h2c on loopback), a fake clock and a
 * throwaway signing key. Nothing here talks to Apple and no real key or token exists: the key is generated
 * per test run, the tokens are random hex.
 */

import crypto from 'node:crypto'
import fs from 'node:fs'
import http2 from 'node:http2'
import os from 'node:os'
import path from 'node:path'

export const TEAM_ID = 'ABCDE12345'
export const KEY_ID = 'KEYID12345'
export const TOPIC = 'dev.example.hermesbot'

export const hexToken = (n = 32) => crypto.randomBytes(n).toString('hex')

/** A fresh EC P-256 key as a `.p8` file in a temp dir; returns the file and the matching public key. */
export function makeKeyFile() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'apns-key-'))
  const { privateKey, publicKey } = crypto.generateKeyPairSync('ec', { namedCurve: 'P-256' })
  const file = path.join(dir, 'AuthKey_TEST.p8')
  fs.writeFileSync(file, privateKey.export({ type: 'pkcs8', format: 'pem' }), { mode: 0o600 })
  return { file, publicKey, dir }
}

/**
 * A fake APNs: records every request and answers with `respond({ token, headers, body })`, which returns
 * `{ status, reason, apnsId }` (default 200).
 */
export function createFakeApns({ respond = () => ({ status: 200 }) } = {}) {
  const seen = []
  const server = http2.createServer()
  server.on('stream', (stream, headers) => {
    const chunks = []
    stream.on('data', (c) => chunks.push(c))
    stream.on('end', () => {
      const bodyText = Buffer.concat(chunks).toString('utf8')
      const token = String(headers[':path']).replace('/3/device/', '')
      const record = { token, headers, body: bodyText ? JSON.parse(bodyText) : null }
      seen.push(record)
      const { status = 200, reason, apnsId } = respond(record) ?? {}
      stream.respond({ ':status': status, 'content-type': 'application/json', ...(apnsId ? { 'apns-id': apnsId } : {}) })
      stream.end(reason ? JSON.stringify({ reason }) : '')
    })
  })
  return {
    seen,
    async listen() {
      await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
      return `http://127.0.0.1:${server.address().port}`
    },
    close() {
      return new Promise((resolve) => {
        server.close(() => resolve())
        server.closeAllSessions?.()
      })
    },
  }
}

/** A manual clock and timer set. `advance(ms)` runs due timers in order and lets their promises settle. */
export function createFakeClock(startMs = Date.UTC(2026, 9, 12, 8, 0, 0)) {
  let t = startMs
  let nextId = 1
  const timers = new Map()
  const settle = () => new Promise((resolve) => setImmediate(resolve))
  return {
    now: () => t,
    setTimer(fn, ms) {
      const id = nextId++
      timers.set(id, { at: t + ms, fn })
      return id
    },
    clearTimer: (id) => timers.delete(id),
    pending: () => timers.size,
    async advance(ms) {
      const target = t + ms
      for (;;) {
        const due = [...timers.entries()].filter(([, v]) => v.at <= target).sort((a, b) => a[1].at - b[1].at)[0]
        if (!due) break
        timers.delete(due[0])
        t = Math.max(t, due[1].at)
        due[1].fn()
        await settle()
      }
      t = target
      await settle()
    },
  }
}

/** A recording stand-in for the APNs client. `respond(args)` may return `{ ok, status, reason, drop }`. */
export function createFakeClient(respond = () => ({})) {
  const sent = []
  return {
    sent,
    hasKey: true,
    async send(args) {
      sent.push(args)
      const r = respond(args) ?? {}
      return { ok: r.ok ?? true, status: r.status ?? 200, reason: r.reason ?? '', drop: r.drop ?? false }
    },
    reloadKey: () => true,
    close() {},
  }
}
