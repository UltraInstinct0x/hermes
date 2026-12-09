/**
 * tests/server.test.mjs — static PWA serving (SPA fallback + manifest/SW
 * headers), health and the push endpoints, plus the "no token in served HTML"
 * guarantee.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'

import { createServer } from '../server.mjs'
import { request } from './helpers.mjs'

const HERE = dirname(fileURLToPath(import.meta.url))
const STATIC_DIR = join(HERE, 'fixtures', 'static')
const TOKEN = 'SECRET-GATEWAY-TOKEN'
const LOGIN = 'owner@example.com'
const auth = { 'tailscale-user-login': LOGIN }

async function harness(overrides = {}) {
  const home = mkdtempSync(join(tmpdir(), 'bff-server-'))
  const bff = createServer({
    hermesHome: home,
    stateDir: join(home, 'runtime', 'bff'),
    gatewayUrl: 'http://127.0.0.1:9',
    gatewayToken: TOKEN,
    allowedLogin: LOGIN,
    staticDir: STATIC_DIR,
    ...overrides,
  })
  const addr = await bff.listen(0)
  return { bff, port: addr.port, home }
}

test('serves index.html at / with no token leaked', async () => {
  const { bff, port } = await harness()
  try {
    const res = await request(port, '/', { headers: auth })
    assert.equal(res.status, 200)
    assert.match(res.headers['content-type'], /text\/html/)
    assert.match(res.text, /SHELL/)
    assert.equal(res.text.includes(TOKEN), false)
  } finally {
    await bff.close()
  }
})

test('SPA fallback serves the shell for a client route', async () => {
  const { bff, port } = await harness()
  try {
    const res = await request(port, '/bots/hermesbot/chat', { headers: auth })
    assert.equal(res.status, 200)
    assert.match(res.text, /SHELL/)
  } finally {
    await bff.close()
  }
})

test('a file-looking miss is 404, not the SPA shell', async () => {
  const { bff, port } = await harness()
  try {
    const res = await request(port, '/nope.png', { headers: auth })
    assert.equal(res.status, 404)
  } finally {
    await bff.close()
  }
})

test('manifest and service-worker headers are correct', async () => {
  const { bff, port } = await harness()
  try {
    const manifest = await request(port, '/manifest.webmanifest', { headers: auth })
    assert.match(manifest.headers['content-type'], /application\/manifest\+json/)
    const sw = await request(port, '/sw.js', { headers: auth })
    assert.match(sw.headers['content-type'], /text\/javascript/)
    assert.equal(sw.headers['cache-control'], 'no-cache')
    const asset = await request(port, '/assets/app.abc12345.js', { headers: auth })
    assert.match(asset.headers['cache-control'], /immutable/)
  } finally {
    await bff.close()
  }
})

test('path traversal is refused', async () => {
  const { bff, port } = await harness()
  try {
    const res = await request(port, '/../../package.json', { headers: auth })
    assert.ok(res.status === 403 || res.status === 404)
    assert.equal(res.text.includes('"name"'), false)
  } finally {
    await bff.close()
  }
})

test('health is reachable from loopback and reports presence + subs', async () => {
  const { bff, port } = await harness()
  try {
    const res = await request(port, '/bff/health')
    assert.equal(res.status, 200)
    const body = JSON.parse(res.text)
    assert.equal(body.ok, true)
    assert.equal(typeof body.uptime, 'number')
    assert.deepEqual(body.presence, { surfaces: {} })
    assert.equal(body.pushSubscriptions, 0)
    // never leaks the gateway token
    assert.equal(res.text.includes(TOKEN), false)
  } finally {
    await bff.close()
  }
})

test('push endpoints: vapid key, subscribe, test send', async () => {
  const sent = []
  const { bff, port } = await harness({
    sendImpl: async (args) => {
      sent.push(args)
      return { ok: true, status: 201 }
    },
  })
  try {
    const vapid = await request(port, '/bff/push/vapid', { headers: auth })
    assert.equal(vapid.status, 200)
    assert.ok(JSON.parse(vapid.text).publicKey.length > 20)

    const sub = {
      endpoint: 'https://fcm.googleapis.com/fcm/send/abc',
      keys: {
        p256dh: 'BBcQk1 |'.replace(' |', ''),
        auth: 'AAAA',
      },
    }
    const bad = await request(port, '/bff/push/subscribe', {
      method: 'POST',
      headers: { ...auth, 'content-type': 'application/json' },
      body: JSON.stringify(sub),
    })
    assert.equal(bad.status, 400) // malformed p256dh, not a real key

    // A syntactically valid subscription with real keys is stored.
    const crypto = await import('node:crypto')
    const ecdh = crypto.createECDH('prime256v1')
    ecdh.generateKeys()
    const good = {
      endpoint: 'https://fcm.googleapis.com/fcm/send/abc',
      keys: {
        p256dh: ecdh.getPublicKey().toString('base64url'),
        auth: crypto.randomBytes(16).toString('base64url'),
      },
    }
    const ok = await request(port, '/bff/push/subscribe', {
      method: 'POST',
      headers: { ...auth, 'content-type': 'application/json' },
      body: JSON.stringify(good),
    })
    assert.equal(ok.status, 200)
    assert.equal(JSON.parse(ok.text).count, 1)

    const test_push = await request(port, '/bff/push/test', {
      method: 'POST',
      headers: { ...auth, 'content-type': 'application/json' },
      body: JSON.stringify({ title: 'hi', body: 'there' }),
    })
    assert.equal(test_push.status, 200)
    assert.equal(JSON.parse(test_push.text).sent, 1)
    assert.equal(sent.length, 1)
  } finally {
    await bff.close()
  }
})

test('presence endpoint writes the shared file', async () => {
  const { bff, port, home } = await harness()
  try {
    const res = await request(port, '/bff/presence', {
      method: 'POST',
      headers: { ...auth, 'content-type': 'application/json' },
      body: JSON.stringify({ surface: 'desktop', active: true }),
    })
    assert.equal(res.status, 200)
    const body = JSON.parse(res.text)
    assert.equal(typeof body.presence.surfaces.desktop, 'number')
    const fs = await import('node:fs')
    const onDisk = JSON.parse(fs.readFileSync(join(home, 'runtime', 'presence.json'), 'utf8'))
    assert.deepEqual(Object.keys(onDisk), ['surfaces'])
  } finally {
    await bff.close()
  }
})
