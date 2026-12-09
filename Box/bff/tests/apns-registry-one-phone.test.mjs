/**
 * One physical phone is one APNs record. A re-pair or reinstall registers a new device handle with the same device token;
 * the old record used to stay and the box then pushed a second always-on bubble to the same phone.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { createApnsRegistry } from '../apns-registry.mjs'

const tok = (c) => c.repeat(64)

function freshDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'apns-one-phone-'))
}

test('a new handle with the same device token replaces the old record of that phone', () => {
  const registry = createApnsRegistry({ stateDir: freshDir() })
  registry.register('old-handle', { deviceToken: tok('a'), pushToStartTokens: { base: tok('b'), requests: tok('b') }, environment: 'sandbox' })
  assert.deepEqual(registry.handles(), ['old-handle'])

  registry.register('new-handle', { deviceToken: tok('a'), environment: 'sandbox' })
  assert.deepEqual(registry.handles(), ['new-handle'])
})

test('the same push-to-start token also means the same phone', () => {
  const registry = createApnsRegistry({ stateDir: freshDir() })
  registry.register('old-handle', { pushToStartTokens: { base: tok('b'), requests: tok('b') } })
  registry.register('new-handle', { pushToStartTokens: { base: tok('b'), requests: tok('b') } })
  assert.deepEqual(registry.handles(), ['new-handle'])
})

test('two different phones stay two records', () => {
  const registry = createApnsRegistry({ stateDir: freshDir() })
  registry.register('phone', { deviceToken: tok('a'), pushToStartTokens: { base: tok('b'), requests: tok('b') } })
  registry.register('ipad', { deviceToken: tok('c'), pushToStartTokens: { base: tok('d'), requests: tok('d') } })
  assert.deepEqual(registry.handles().sort(), ['ipad', 'phone'])
})

test('duplicates left behind by earlier versions are pruned on load, keeping the newest registration', () => {
  const dir = freshDir()
  const record = (registeredAt) => ({
    environment: 'sandbox', prefs: { alwaysOn: true, approvals: true, call: true, notifications: true }, activities: {},
    registeredAt, deviceToken: tok('a'), pushToStart: { base: tok('b'), requests: tok('b') },
  })
  fs.writeFileSync(path.join(dir, 'apns.json'), JSON.stringify({ devices: { older: record(100), newer: record(200), other: { ...record(150), deviceToken: tok('e'), pushToStart: { base: tok('f'), requests: tok('f') } } } }))

  const registry = createApnsRegistry({ stateDir: dir })
  assert.deepEqual(registry.handles().sort(), ['newer', 'other'])
  const saved = JSON.parse(fs.readFileSync(path.join(dir, 'apns.json'), 'utf8'))
  assert.deepEqual(Object.keys(saved.devices).sort(), ['newer', 'other'])
})
