// The shared standby frame samples: the iOS tests decode the same JSON (CallStandbyTests.swift), so the hub's
// validator and the phone's decoder are pinned to one set of frames.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { validateStandbyFrame } from '../protocol.mjs'

const FIXTURE = fileURLToPath(new URL('../../../../../Packages/HermesBox/Tests/HermesBoxTests/Fixtures/call-standby-frames.json', import.meta.url))
const { frames } = JSON.parse(readFileSync(FIXTURE, 'utf8'))

test('the shared call-standby fixture has accepted and refused samples', () => {
  assert.ok(frames.some((f) => f.valid) && frames.some((f) => !f.valid))
})

for (const sample of frames) {
  test(`validateStandbyFrame agrees with the fixture: ${sample.name}`, () => {
    assert.equal(validateStandbyFrame(sample.frame), sample.valid)
  })
}
