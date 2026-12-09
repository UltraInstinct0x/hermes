// The shared display frame samples: the iOS tests decode the same JSON (CallDisplayTests.swift), so the hub's
// validator and the phone's decoder are pinned to one set of frames.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { DISPLAY_MAX_ITEMS, validateDisplayFrame } from '../protocol.mjs'

const FIXTURE = fileURLToPath(new URL('../../../../../Packages/HermesBox/Tests/HermesBoxTests/Fixtures/call-display-frames.json', import.meta.url))
const { frames } = JSON.parse(readFileSync(FIXTURE, 'utf8'))

test('the shared call-display fixture has accepted and refused samples, and the cap matches the phone', () => {
  assert.ok(frames.length >= 8)
  assert.equal(DISPLAY_MAX_ITEMS, 5, 'the phone caps the list at the same number (CallDisplayList.limit)')
  assert.ok(frames.some((f) => f.valid) && frames.some((f) => !f.valid))
})

for (const sample of frames) {
  test(`validateDisplayFrame agrees with the fixture: ${sample.name}`, () => {
    assert.equal(validateDisplayFrame(sample.frame), sample.valid)
  })
}
