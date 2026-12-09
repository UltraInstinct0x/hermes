/**
 * S07 R12: the append-only, bounded, secret-free audit log.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { createAuditLog } from '../audit.mjs'
import { request } from './helpers.mjs'
import { jsonHeaders, ownerHeaders, pairDevice, startBff } from './s07-harness.mjs'

test('audit events and rotation', async () => {
  const { bff, port, stateDir } = await startBff({
    sendImpl: async () => ({ ok: true, status: 201 }),
  })
  try {
    // E33 + E34: create and a successful redeem.
    const a = await pairDevice(port, 'A')
    // E35: a failed redeem.
    const fail = await request(port, '/bff/pair/redeem', {
      method: 'POST',
      headers: jsonHeaders,
      body: JSON.stringify({ token: 'not-a-real-token-value' }),
    })
    assert.equal(fail.status, 403)
    // E36: a cookie caller revokes itself.
    const b = await pairDevice(port, 'B')
    await request(port, `/bff/devices/${b.id}`, { method: 'DELETE', headers: { cookie: b.cookie } })
    // E37: the desktop sends a push test with one subscription.
    const crypto = await import('node:crypto')
    const ecdh = crypto.createECDH('prime256v1')
    ecdh.generateKeys()
    await request(port, '/bff/push/subscribe', {
      method: 'POST',
      headers: { ...ownerHeaders, ...jsonHeaders },
      body: JSON.stringify({
        endpoint: 'https://push.example/x',
        keys: {
          p256dh: ecdh.getPublicKey().toString('base64url'),
          auth: crypto.randomBytes(16).toString('base64url'),
        },
      }),
    })
    await request(port, '/bff/push/test', { method: 'POST', headers: { ...ownerHeaders, ...jsonHeaders }, body: '{}' })

    const raw = fs.readFileSync(path.join(stateDir, 'audit.log'), 'utf8')
    const records = raw.trim().split('\n').map((l) => JSON.parse(l))
    const by = (event) => records.filter((r) => r.event === event)

    const create = by('pair.create')[0]
    assert.equal(create.actor, 'desktop')
    assert.equal(Number.isInteger(create.detail.expiresAt), true)
    assert.equal(typeof create.ts, 'number')

    const ok = by('pair.redeem.ok')[0]
    assert.equal(ok.actor, 'anon')
    assert.deepEqual(ok.detail, { deviceId6: a.id.slice(0, 6) })

    assert.deepEqual(
      { actor: by('pair.redeem.fail')[0].actor, detail: by('pair.redeem.fail')[0].detail },
      { actor: 'anon', detail: { reason: 'invalid_or_expired' } },
    )

    const revoke = by('device.revoke')[0]
    assert.equal(revoke.actor, `device:${b.id.slice(0, 6)}`)
    assert.deepEqual(revoke.detail, { target6: b.id.slice(0, 6), revoked: 1 })

    const push = by('push.test')[0]
    assert.equal(push.actor, 'desktop')
    assert.deepEqual(push.detail, { attempted: 1, sent: 1 })

    // No secrets: pairing tokens, cookie values, full device ids, the gateway token, message text.
    for (const secret of [a.token, a.secret, b.secret, b.token, 'not-a-real-token-value', 'sk-test-0000', 'bff_device']) {
      assert.equal(raw.includes(secret), false, secret)
    }
    assert.equal(fs.statSync(path.join(stateDir, 'audit.log')).mode & 0o777, 0o600)
  } finally {
    await bff.close()
  }

  // E38: rotation keeps one backup and bounded size; a write failure never throws.
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bff-audit-'))
  let at = 1_700_000_000_000
  const log = createAuditLog({ stateDir: dir, now: () => (at += 1000), maxBytes: 200 })
  for (let i = 0; i < 12; i++) log.record('pair.create', { expiresAt: i })
  assert.equal(fs.existsSync(path.join(dir, 'audit.log.1')), true)
  const total = fs.statSync(log.path).size + fs.statSync(`${log.path}.1`).size
  assert.ok(total < 2 * 200 + 120, `total ${total}`)
  const newest = log.read().at(-1)
  assert.equal(newest.detail.expiresAt, 11)

  const blocked = createAuditLog({ stateDir: path.join(dir, 'audit.log', 'nope') })
  assert.equal(blocked.record('pair.create', {}), false)
})
