/**
 * tests/presence.test.mjs — the frozen presence-file schema, atomic writes and
 * the 90 s idle rule shared with the Telegram bridge plugin lane.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import {
  freshSurfaces,
  isAnySurfaceFresh,
  normalizePresence,
  presencePath,
  readPresence,
  writePresence,
  PRESENCE_IDLE_SECONDS,
  isDesktopActive,
  DESKTOP_ACTIVE_SECONDS,
  DESKTOP_BEAT_SECONDS,
} from '../presence.mjs'

function home() {
  return mkdtempSync(join(tmpdir(), 'bff-presence-'))
}

test('empty file read -> exact frozen shape', () => {
  const h = home()
  assert.deepEqual(readPresence(h), { surfaces: {} })
})

test('active:true writes epoch SECONDS under the right surface', () => {
  const h = home()
  const now = 1_700_000_000_000
  const doc = writePresence(h, 'phone', true, now)
  assert.deepEqual(doc, { surfaces: { phone: 1_700_000_000 } })
  const onDisk = JSON.parse(fs.readFileSync(presencePath(h), 'utf8'))
  assert.deepEqual(Object.keys(onDisk), ['surfaces'])
  assert.deepEqual(onDisk, { surfaces: { phone: 1_700_000_000 } })
})

test('both surfaces coexist and active:false REMOVES (not zeroes)', () => {
  const h = home()
  writePresence(h, 'desktop', true, 1_700_000_000_000)
  writePresence(h, 'phone', true, 1_700_000_001_000)
  let doc = readPresence(h)
  assert.deepEqual(doc.surfaces, { desktop: 1_700_000_000, phone: 1_700_000_001 })

  doc = writePresence(h, 'desktop', false, 1_700_000_002_000)
  assert.deepEqual(doc, { surfaces: { phone: 1_700_000_001 } })
  assert.equal('desktop' in doc.surfaces, false)
})

test('write is atomic: no temp file survives and file is valid JSON', () => {
  const h = home()
  writePresence(h, 'desktop', true, 1_700_000_000_000)
  writePresence(h, 'phone', true, 1_700_000_001_000)
  const entries = fs.readdirSync(join(h, 'runtime'))
  assert.deepEqual(entries, ['presence.json'])
  assert.doesNotThrow(() => JSON.parse(fs.readFileSync(presencePath(h), 'utf8')))
})

test('idle rule: fresh vs stale at the 90 s boundary', () => {
  const now = 1_700_000_000_000
  const doc = { surfaces: { desktop: 1_700_000_000 - 10, phone: 1_700_000_000 - 100 } }
  assert.deepEqual(freshSurfaces(doc, now), ['desktop'])
  assert.equal(isAnySurfaceFresh(doc, now), true)
  assert.equal(PRESENCE_IDLE_SECONDS, 90)

  const stale = { surfaces: { desktop: 1_700_000_000 - 90 } }
  assert.equal(isAnySurfaceFresh(stale, now), false) // >= threshold is stale
  const justFresh = { surfaces: { desktop: 1_700_000_000 - 89 } }
  assert.equal(isAnySurfaceFresh(justFresh, now), true)
})

test('normalize drops unknown keys and junk', () => {
  assert.deepEqual(normalizePresence({ surfaces: { desktop: 5, bogus: 7, phone: 'x' } }), {
    surfaces: { desktop: 5 },
  })
  assert.deepEqual(normalizePresence(null), { surfaces: {} })
})

test('unknown surface rejected', () => {
  const h = home()
  assert.throws(() => writePresence(h, 'tablet', true), /unknown surface/)
})

test('server.mjs hands isDesktopActive milliseconds (seconds made every surface look fresh and muted the alert pushes)', async () => {
  const { readFile } = await import('node:fs/promises')
  const source = await readFile(new URL('../server.mjs', import.meta.url), 'utf8')
  assert.doesNotMatch(source, /isDesktopActive\([^)]*\)\(\)\s*\/\s*1000\)/)
  assert.match(source, /presenceFresh: \(\) => isDesktopActive\(readPresence\(config\.hermesHome\), \(config\.now \?\? Date\.now\)\(\)\)/)
})

test('phone alerts follow the desktop only: a fresh phone beat never silences them', () => {
  const now = 1_700_000_000_000
  const t = now / 1000
  assert.equal(DESKTOP_ACTIVE_SECONDS, DESKTOP_BEAT_SECONDS * 1.5)
  // 22 Oct 17:03:19: the phone beat 38 s earlier, the desktop was away -> alert goes now
  assert.equal(isDesktopActive({ surfaces: { phone: t - 38 } }, now), false)
  assert.equal(isDesktopActive({ surfaces: { phone: t - 1 } }, now), false)
  assert.equal(isDesktopActive({ surfaces: { desktop: t - 31 } }, now), true) // one late beat still counts
  assert.equal(isDesktopActive({ surfaces: { desktop: t - 45 } }, now), false)
  assert.equal(isDesktopActive({ surfaces: {} }, now), false) // AFK / blurred desktop removed itself
})
