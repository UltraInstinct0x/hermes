/**
 * S18 R1 (A11, the cloud half): `GET /bff/health` publishes `build {sha, builtAt}` from the file the
 * deploy step writes, and `build: null` when that file is absent or not a plausible commit sha.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { loadConfig, readBuildInfo } from '../server.mjs'
import { request } from './helpers.mjs'
import { startBff } from './s07-harness.mjs'

const SHA = 'cb030639edc16a0ef4e847ba046e0eb4ea3d5746'

function buildFile(content) {
  const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'bff-build-')), 'build.json')
  if (content !== undefined) fs.writeFileSync(file, content)
  return file
}

test('readBuildInfo: a valid file gives {sha, builtAt}; anything else is null', () => {
  assert.deepEqual(readBuildInfo(buildFile(JSON.stringify({ sha: SHA, builtAt: '2026-10-10T12:00:00Z' }))), {
    sha: SHA,
    builtAt: '2026-10-10T12:00:00Z',
  })
  assert.deepEqual(readBuildInfo(buildFile(JSON.stringify({ sha: SHA.toUpperCase() }))), { sha: SHA, builtAt: null })
  assert.equal(readBuildInfo(buildFile()), null) // absent
  assert.equal(readBuildInfo(buildFile('not json')), null)
  assert.equal(readBuildInfo(buildFile(JSON.stringify({ sha: 'not a sha; rm -rf' }))), null)
  assert.equal(readBuildInfo(buildFile(JSON.stringify({ builtAt: 'x' }))), null)
})

test('health reports the build from the deploy file, and null without one', async () => {
  const withBuild = await startBff({ buildFile: buildFile(JSON.stringify({ sha: SHA, builtAt: '2026-10-10T12:00:00Z' })) })
  try {
    const body = JSON.parse((await request(withBuild.port, '/bff/health')).text)
    assert.deepEqual(body.build, { sha: SHA, builtAt: '2026-10-10T12:00:00Z' })
    assert.equal(body.ok, true) // the rest of the health body is unchanged
    assert.equal(body.gatewayToken, 'present')
  } finally {
    await withBuild.bff.close()
  }

  const without = await startBff({ buildFile: buildFile() })
  try {
    assert.equal(JSON.parse((await request(without.port, '/bff/health')).text).build, null)
  } finally {
    await without.bff.close()
  }
})

test('loadConfig: BFF_BUILD_FILE overrides the default build file next to the code', () => {
  assert.equal(loadConfig({ HERMES_GATEWAY_TOKEN: 'x', BFF_BUILD_FILE: '/srv/bff/build.json' }, { log: () => {} }).buildFile, '/srv/bff/build.json')
  assert.match(loadConfig({ HERMES_GATEWAY_TOKEN: 'x' }, { log: () => {} }).buildFile, /Box[\\/]bff[\\/]build\.json$/)
})
