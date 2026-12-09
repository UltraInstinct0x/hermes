// 2026-10-13: the owner's clarify in the iOS chat was cancelled the moment it appeared. The call hub is attached to the bot's chat while a call
// delegates to it; it answered the clarify with an ERROR (-32601, "no handler"), and the gateway withdraws a request for good when any client
// errors (`cancel_reason client_error`). The hub must DECLINE what is not its own, so the owner's window can still answer.
import assert from 'node:assert/strict'
import test from 'node:test'
import { answerOrDecline } from '../server.mjs'

const requestWith = (log) => ({
  id: 'srq-1',
  method: 'clarify',
  params: { session_id: 'bot-chat' },
  respond: (r) => log.push(['respond', r]),
  fail: (code) => log.push(['fail', code]),
  decline: (message) => log.push(['decline', message]),
})

test('a request the hub does not own is declined, never failed', () => {
  const log = []
  assert.equal(answerOrDecline(() => false, requestWith(log)), true, 'accepted, so the shared client sends no -32601')
  assert.deepEqual(
    log.map(([kind]) => kind),
    ['decline'],
  )
})

test('a request the hub owns is left to its handler and not declined', () => {
  const log = []
  assert.equal(answerOrDecline(() => true, requestWith(log)), true)
  assert.deepEqual(log, [])
})

test('a handler that throws is declined too, never left to the shared client error answer', () => {
  const log = []
  const boom = () => {
    throw new Error('handler crashed')
  }
  assert.equal(answerOrDecline(boom, requestWith(log)), true)
  assert.deepEqual(
    log.map(([kind]) => kind),
    ['decline'],
  )
})

test('a secret request the hub does not own is declined, never failed (the hub shows no masked field)', () => {
  const log = []
  const secret = { ...requestWith(log), method: 'secret', params: { session_id: 'bot-chat', env_var: 'X', prompt: 'p' } }
  assert.equal(answerOrDecline(() => false, secret), true)
  assert.deepEqual(
    log.map(([kind]) => kind),
    ['decline'],
  )
})

test('an old client without decline() does not crash', () => {
  assert.equal(answerOrDecline(() => false, { id: 'x', method: 'clarify', params: {} }), true)
})
