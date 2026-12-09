/**
 * Box/bff/presence.mjs — the shared foreground-presence file.
 *
 * The phone PWA and the desktop app both POST /bff/presence; the BFF writes
 * `$HERMES_HOME/runtime/presence.json` atomically. The Telegram bridge plugin
 * lane reads the SAME file, so the on-disk schema is frozen:
 *
 *   {"surfaces": {"desktop": <epoch seconds>, "phone": <epoch seconds>}}
 *
 * An inactive surface is REMOVED (not zeroed) — absence means "not here".
 * Freshness (the 90 s idle rule) is the only thing that decides push-vs-silence.
 */

import fs from 'node:fs'
import path from 'node:path'

export const PRESENCE_IDLE_SECONDS = 90
/** The desktop re-posts active:true every 30 s (src/features/layout/presence-heartbeat.ts PRESENCE_INTERVAL_MS). */
export const DESKTOP_BEAT_SECONDS = 30
/**
 * Phone alerts follow ONE server signal: is the desktop active right now. One late beat is tolerated (1.5 beats);
 * past that the desktop counts as away and the phone is alerted. The phone decides its own foreground (iOS
 * willPresent), so the phone's beat never silences an alert (22 Oct: 'skipped reason=surface_fresh' on a locked phone).
 */
export const DESKTOP_ACTIVE_SECONDS = DESKTOP_BEAT_SECONDS * 1.5

/** True while the desktop's last active:true beat is younger than {@link DESKTOP_ACTIVE_SECONDS}. */
export function isDesktopActive(doc, now = Date.now()) {
  return freshSurfaces(doc, now, DESKTOP_ACTIVE_SECONDS).includes('desktop')
}
export const PRESENCE_SURFACES = ['desktop', 'phone']

export function presencePath(hermesHome) {
  return path.join(hermesHome, 'runtime', 'presence.json')
}

export function emptyPresence() {
  return { surfaces: {} }
}

/** Coerce anything read off disk into the exact frozen shape. */
export function normalizePresence(raw) {
  const doc = emptyPresence()
  if (raw && typeof raw === 'object' && raw.surfaces && typeof raw.surfaces === 'object') {
    for (const surface of PRESENCE_SURFACES) {
      const value = raw.surfaces[surface]
      if (typeof value === 'number' && Number.isFinite(value)) doc.surfaces[surface] = value
    }
  }
  return doc
}

export function readPresence(hermesHome) {
  try {
    return normalizePresence(JSON.parse(fs.readFileSync(presencePath(hermesHome), 'utf8')))
  } catch {
    return emptyPresence()
  }
}

/**
 * Record a heartbeat (active:true sets the surface to now) or a clear
 * (active:false removes it). Atomic: write a temp file, fsync-free rename.
 */
export function writePresence(hermesHome, surface, active, now = Date.now()) {
  if (!PRESENCE_SURFACES.includes(surface)) {
    throw new Error(`unknown surface: ${String(surface)}`)
  }
  const doc = readPresence(hermesHome)
  if (active) doc.surfaces[surface] = Math.floor(now / 1000)
  else delete doc.surfaces[surface]

  const file = presencePath(hermesHome)
  fs.mkdirSync(path.dirname(file), { recursive: true })
  const tmp = `${file}.${process.pid}.${cryptoRandomSuffix()}.tmp`
  fs.writeFileSync(tmp, JSON.stringify(doc), { mode: 0o600 })
  fs.renameSync(tmp, file)
  return doc
}

function cryptoRandomSuffix() {
  return Math.random().toString(36).slice(2, 10)
}

/** Surfaces whose heartbeat is younger than the idle threshold. */
export function freshSurfaces(doc, now = Date.now(), idleSeconds = PRESENCE_IDLE_SECONDS) {
  const nowSeconds = now / 1000
  return Object.entries(normalizePresence(doc).surfaces)
    .filter(([, at]) => nowSeconds - at < idleSeconds)
    .map(([surface]) => surface)
}

export function isAnySurfaceFresh(doc, now = Date.now(), idleSeconds = PRESENCE_IDLE_SECONDS) {
  return freshSurfaces(doc, now, idleSeconds).length > 0
}
