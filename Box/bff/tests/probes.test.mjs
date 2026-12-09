/**
 * S18 A11, A12: the two live probes are prepared, not run, in a cloud session. This only proves they
 * parse and refuse to start without a target (exit 2, before any network call), so a typo cannot hide
 * until the owner runs them on the Mac.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..')
const PROBES = ['Box/bff/probes/probe-live-bff-current.mjs', 'Box/bff/probes/probe-live-bff-contract.mjs']

for (const probe of PROBES) {
  test(`${probe} parses`, () => {
    const result = spawnSync(process.execPath, ['--check', path.join(ROOT, probe)], { encoding: 'utf8' })
    assert.equal(result.status, 0, result.stderr)
  })

  test(`${probe} without BFF_URL exits 2 and contacts nothing`, () => {
    const env = { ...process.env }
    delete env.BFF_URL
    const result = spawnSync(process.execPath, [path.join(ROOT, probe)], { encoding: 'utf8', env, timeout: 10_000 })
    assert.equal(result.status, 2)
    assert.match(result.stderr, /Set BFF_URL=/)
  })
}
