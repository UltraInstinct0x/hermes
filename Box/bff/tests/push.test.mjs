/**
 * tests/push.test.mjs — subscription store, VAPID first-run key file and the
 * presence-gated send (fresh surface => silence, stale/absent => push).
 *
 * The sender is a fake: nothing here touches a real push service.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import crypto from 'node:crypto'
import fs from 'node:fs'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { createPusher } from '../push.mjs'
import { writePresence } from '../presence.mjs'

function subscription() {
  const ecdh = crypto.createECDH('prime256v1')
  ecdh.generateKeys()
  return {
    endpoint: 'https://fcm.googleapis.com/fcm/send/sub-1',
    keys: { p256dh: ecdh.getPublicKey().toString('base64url'), auth: crypto.randomBytes(16).toString('base64url') },
  }
}

function setup() {
  const home = mkdtempSync(join(tmpdir(), 'bff-push-'))
  const stateDir = join(home, 'runtime', 'bff')
  const sent = []
  const pusher = createPusher({
    stateDir,
    hermesHome: home,
    sendImpl: async (args) => {
      sent.push(args)
      return { ok: true, status: 201, endpoint: args.endpoint }
    },
  })
  return { home, stateDir, pusher, sent }
}

test('VAPID keys generated on first run, 0600, stable across reload', () => {
  const { stateDir } = setup()
  const file = join(stateDir, 'vapid.json')
  assert.equal(fs.existsSync(file), true)
  const mode = fs.statSync(file).mode & 0o777
  assert.equal(mode, 0o600)
  const first = JSON.parse(fs.readFileSync(file, 'utf8'))
  assert.ok(first.publicKey && first.privateKeyJwk)

  const second = createPusher({ stateDir, hermesHome: stateDir, sendImpl: async () => ({ ok: true }) })
  assert.equal(second.publicKey, first.publicKey)
})

test('subscribe stores, unsubscribe removes, invalid rejected', () => {
  const { pusher } = setup()
  const sub = subscription()
  assert.equal(pusher.subscribe(sub).ok, true)
  assert.equal(pusher.list().length, 1)
  assert.equal(pusher.subscribe({ endpoint: 'http://insecure' }).ok, false)
  assert.equal(pusher.unsubscribe(sub.endpoint).removed, 1)
  assert.equal(pusher.list().length, 0)
})

test('notifyIfAbsent: SILENT when a surface is fresh', async () => {
  const { home, pusher, sent } = setup()
  pusher.subscribe(subscription())
  writePresence(home, 'desktop', true) // fresh now
  const result = await pusher.notifyIfAbsent('Hermes Bot', 'new turn')
  assert.equal(result.sent, 0)
  assert.equal(result.skipped, 'fresh-surface')
  assert.equal(sent.length, 0)
})

test('notifyIfAbsent: PUSHES when presence is stale', async () => {
  const { home, pusher, sent } = setup()
  pusher.subscribe(subscription())
  const now = Date.now()
  writePresence(home, 'phone', true, now - 10 * 60 * 1000) // 10 min ago
  const result = await pusher.notifyIfAbsent('Hermes Bot', 'new turn')
  assert.equal(result.sent, 1)
  assert.equal(sent.length, 1)
  assert.equal(sent[0].headers['content-encoding'], 'aes128gcm')
  assert.match(sent[0].headers.authorization, /^vapid t=/)
  assert.ok(Buffer.isBuffer(sent[0].body))
})

test('notifyIfAbsent: PUSHES when no surface present at all', async () => {
  const { pusher, sent } = setup()
  pusher.subscribe(subscription())
  const result = await pusher.notifyIfAbsent('Hermes Bot', 'new turn')
  assert.equal(result.sent, 1)
  assert.equal(sent.length, 1)
})

test('notifyIfAbsent: no subscriptions -> nothing sent', async () => {
  const { pusher, sent } = setup()
  const result = await pusher.notifyIfAbsent('Hermes Bot', 'x')
  assert.equal(result.sent, 0)
  assert.equal(result.skipped, 'no-subscriptions')
  assert.equal(sent.length, 0)
})

test('sendTest reaches every stored subscription', async () => {
  const { pusher, sent } = setup()
  const sub = subscription()
  pusher.subscribe(sub)
  pusher.subscribe({ ...sub, endpoint: 'https://updates.push.example/sub-2' })
  const result = await pusher.sendTest('t', 'b')
  assert.equal(result.attempted, 2)
  assert.equal(result.sent, 2)
  assert.equal(sent.length, 2)
})
