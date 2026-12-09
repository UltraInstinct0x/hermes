// Box/bff/phone-seal.mjs: the BFF seals a phone change exactly as hermes-app-push's crypto.py does, so Neo opens it
// with the same code (HermesPush `PushDeviceKey`). The vectors below are fixed and use a throwaway key; the Swift
// side opens a Node-sealed copy in Neo's `PhoneNoticeTests` (UltraInstinct0x/hermes, Packages/HermesBox).
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { openForTests, parsePhoneKey, publicKeyForTests, sealForPhone } from '../phone-seal.mjs'

const PRIVATE = Buffer.from(Array.from({ length: 32 }, (_, i) => i + 1))
const PUBLIC = 'B6N8vBQgk8i3VdwbEOhstCY3StFqqFPtC9/AsrhtHHw='

test('phone seal: the public half matches what CryptoKit and crypto.py derive from the same key', () => {
  assert.equal(publicKeyForTests(PRIVATE), PUBLIC)
})

test('phone seal: opens an envelope sealed by hermes-app-push crypto.py (fixed vector)', () => {
  const fromPython = {
    v: 1,
    epk: '6Om4TCZRA93sEUzSmpMlPR09RDzLXgjkgWMPDUiOzn0=',
    box: 'CPrHSX+spAiA7I0zzElXKNcJS6ccr1PN/WKi5zG6eeyuFwKVae/093+OBSjJAf7aq4JAS9ZrgCAxj/ZWEJgqZonL/CCkq/Z3Yugy2StEMALND04KGa7WEezIO+8/WMlY+LMt7XTUespXeUSuEmvzdynmJJrK8xnGQw7NeVD0hdctM09mdm7tfXVaFeEz98homaFQlJC6PjRMzwkiVl076U/serzlP+5zUJU=',
  }
  assert.deepEqual(openForTests(PRIVATE, fromPython), {
    changeId: 'ch_vector00000001', kind: 'add_event', title: 'Ada wants to add an event', body: 'Add “Dentist”, Thu 10 Dec, 09:00 to 09:30',
  })
})

test('phone seal: a fresh ephemeral key and nonce per push, the layout crypto.py and CryptoKit use, and no plaintext', () => {
  const content = { changeId: 'ch_roundtrip0001', kind: 'run_shortcut', title: 'Ada wants to run a shortcut', body: 'Run “Log Water” with “500 ml”' }
  const one = sealForPhone(PUBLIC, content)
  const two = sealForPhone(PUBLIC, content)
  assert.deepEqual(Object.keys(one), ['v', 'epk', 'box'])
  assert.equal(Buffer.from(one.epk, 'base64').length, 32)
  assert.equal(Buffer.from(one.box, 'base64').length, 12 + Buffer.byteLength(JSON.stringify(content)) + 16)
  assert.notEqual(one.epk, two.epk)
  assert.notEqual(one.box, two.box)
  assert.ok(!Buffer.from(one.box, 'base64').toString('utf8').includes('Log Water'))
  assert.deepEqual(openForTests(PRIVATE, one), content)
  const tampered = Buffer.from(one.box, 'base64')
  tampered[20] ^= 1
  assert.throws(() => openForTests(PRIVATE, { ...one, box: tampered.toString('base64') }))
  assert.throws(() => openForTests(Buffer.alloc(32, 7), one), 'another key opens nothing')
})

test('phone seal: only a base64 32-byte key seals', () => {
  for (const bad of [undefined, null, '', 'AAAA', Buffer.alloc(31).toString('base64'), Buffer.alloc(33).toString('base64'), `${PUBLIC} `, 42]) {
    assert.equal(parsePhoneKey(bad), null, String(bad))
    assert.equal(sealForPhone(bad, { a: 1 }), null)
  }
})
