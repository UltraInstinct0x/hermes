// The live probe (scripts/probe-call-hub-live.mjs) is never run in CI against a real gateway, but its
// dry-run mode is: the same checks over in-memory fakes. These tests also prove the guards that keep the
// real run away from the live voice profile, the live gateway port and the real bot chat.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { guardEnvironment, guardGateway, parseArgs, resamplePcm16, runProbe } from '../../../scripts/probe-call-hub-live.mjs'

test('dry run: L1, L2 and L3 pass over fakes, with no network and no secret in the output', async () => {
  const realFetch = globalThis.fetch
  globalThis.fetch = () => {
    throw new Error('a dry run must not use the network')
  }
  const lines = []
  try {
    const { ok, results } = await runProbe({ argv: ['--dry-run'], env: {}, out: (l) => lines.push(l) })
    assert.equal(ok, true, lines.join('\n'))
    assert.equal(results.L1.botSubmits, 1, 'the delegation reached the faked bot chat once')
    assert.equal(results.L2.incremental, true)
    assert.ok(results.L2.chunks >= 2 && results.L2.bytes > 0)
    assert.match(results.L3.transcript, /merhaba/)
    assert.equal(typeof results.L3.finalMsAfterEos, 'number')
  } finally {
    globalThis.fetch = realFetch
  }
  assert.ok(lines.some((l) => l.startsWith('RESULT ')))
  assert.equal(lines.join('\n').includes('x-hermes-hub-secret'), false)
})

test('--only selects checks; L3 alone has no canned audio and says so instead of passing', async () => {
  const { results } = await runProbe({ argv: ['--dry-run', '--only', 'L3'], env: {}, out: () => {} })
  assert.deepEqual(Object.keys(results), ['L3'])
  assert.equal(results.L3.status, 'fail')
  assert.match(results.L3.reason, /canned audio/)
  assert.throws(() => parseArgs(['--only', 'L9']), /at least one/)
  assert.throws(() => parseArgs(['--wat']), /unknown argument/)
})

test('a real run refuses without a throwaway profile, for the live profile and for the live gateway port', async () => {
  const realFetch = globalThis.fetch
  globalThis.fetch = () => {
    throw new Error('a refused run must not reach the network')
  }
  try {
    await assert.rejects(() => runProbe({ argv: [], env: {}, out: () => {} }), /VOICE_PROBE_PROFILE/)
    await assert.rejects(() => runProbe({ argv: [], env: { VOICE_PROBE_PROFILE: 'hermesvoice' }, out: () => {} }), /live voice profile/)
    await assert.rejects(() => runProbe({ argv: [], env: { VOICE_PROBE_PROFILE: 'voice2' }, out: () => {} }), /test profile/)
    for (const port of ['9119', '19119']) {
      await assert.rejects(() => runProbe({ argv: [], env: { VOICE_PROBE_PROFILE: 'hermesvoice-test', VOICE_PROBE_PORT: port }, out: () => {} }), /live gateway/)
    }
  } finally {
    globalThis.fetch = realFetch
  }
  assert.deepEqual(guardEnvironment({ VOICE_PROBE_PROFILE: 'hermesvoice-test' }), { profile: 'hermesvoice-test', port: '19188' })
})

test('the gateway guard fakes the bot chat and refuses every profile but the copy', async () => {
  const seen = []
  const real = {
    async request(method, params) {
      seen.push({ method, params })
      if (method === 'profiles.list') return { profiles: [{ name: 'hermesvoice-test' }, { name: 'hermesvoice' }, { name: 'hermesbot' }] }
      return { ok: true }
    },
  }
  const submits = []
  const gw = guardGateway(real, { profile: 'hermesvoice-test', submits })
  const list = await gw.request('profiles.list', {})
  assert.deepEqual(list.profiles.map((p) => p.name), ['hermesvoice-test', 'probebot'], 'the live voice and bot profiles are hidden')
  const resumed = await gw.request('session.resume', { profile: 'probebot', session_id: 'probe-bot-chat' })
  assert.equal(resumed.session_id, 'probe-bot-runtime')
  await gw.request('prompt.submit', { profile: 'probebot', session_id: 'probe-bot-runtime', text: 'hello' })
  assert.equal(submits.length, 1)
  await assert.rejects(() => gw.request('prompt.submit', { profile: 'hermesvoice', session_id: 's', text: 'x' }), /probe guard/)
  await assert.rejects(() => gw.request('session.resume', { profile: 'hermesbot', session_id: 's' }), /probe guard/)
  await gw.request('prompt.submit', { profile: 'hermesvoice-test', session_id: 'rt', text: 'x' })
  assert.deepEqual(seen.map((s) => s.method), ['profiles.list', 'prompt.submit'], 'only the copy profile ever reaches the gateway')
})

test('resample: length follows the rate ratio and the signal is preserved', () => {
  const src = Buffer.alloc(2400 * 2)
  for (let i = 0; i < 2400; i += 1) src.writeInt16LE(Math.round(10_000 * Math.sin(i / 20)), i * 2)
  const out = resamplePcm16(src, 24_000, 16_000)
  assert.equal(out.length / 2, 1600)
  assert.ok(Math.abs(out.readInt16LE(2 * 800) - 10_000 * Math.sin((800 * 1.5) / 20)) < 400)
  assert.equal(resamplePcm16(src, 16_000, 16_000).length, src.length)
})
