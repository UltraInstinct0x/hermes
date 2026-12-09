/**
 * S07 R9: /bff/push/test is desktop-only and always carries fixed text.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import crypto from 'node:crypto'

import { decryptPayload } from '../webpush.mjs'
import { request } from './helpers.mjs'
import { envelope, jsonHeaders, ownerHeaders, pairDevice, startBff } from './s07-harness.mjs'

function validSubscription() {
  const ecdh = crypto.createECDH('prime256v1')
  ecdh.generateKeys()
  return {
    private: ecdh.getPrivateKey(),
    subscription: {
      endpoint: 'https://push.example/send/abc',
      keys: {
        p256dh: ecdh.getPublicKey().toString('base64url'),
        auth: crypto.randomBytes(16).toString('base64url'),
      },
    },
  }
}

test('push test needs desktop and fixed text', async () => {
  const sent = []
  const recipient = validSubscription()
  const { bff, port } = await startBff({
    sendImpl: async (args) => {
      sent.push(args)
      return { ok: true, status: 201 }
    },
  })
  try {
    const sub = await request(port, '/bff/push/subscribe', {
      method: 'POST',
      headers: { ...ownerHeaders, ...jsonHeaders },
      body: JSON.stringify(recipient.subscription),
    })
    assert.equal(sub.status, 200)
    const phone = await pairDevice(port, 'phone')
    const attack = JSON.stringify({ title: 'pwn', body: 'click' })

    // E25: a device cookie is refused and nothing is sent.
    const refused = await request(port, '/bff/push/test', {
      method: 'POST',
      headers: { cookie: phone.cookie, ...jsonHeaders },
      body: attack,
    })
    assert.equal(refused.status, 403)
    assert.deepEqual(JSON.parse(refused.text), envelope('forbidden', 'This action needs the desktop.'))
    assert.equal(sent.length, 0)

    // E26: the desktop can, and the caller's strings never reach the subscriber.
    const ok = await request(port, '/bff/push/test', {
      method: 'POST',
      headers: { ...ownerHeaders, ...jsonHeaders },
      body: attack,
    })
    assert.equal(ok.status, 200)
    const body = JSON.parse(ok.text)
    assert.equal(body.ok, true)
    assert.equal(body.sent, 1)
    assert.equal(sent.length, 1)
    const payload = decryptPayload(sent[0].body, recipient.private, recipient.subscription.keys.auth)
    assert.deepEqual(JSON.parse(payload), { title: 'Hermes Bot', body: 'Test notification', kind: 'test' })
    assert.ok(payload.includes('Hermes Bot'))
    assert.ok(payload.includes('Test notification'))
    assert.equal(payload.includes('pwn'), false)
    assert.equal(payload.includes('click'), false)
  } finally {
    await bff.close()
  }
})
