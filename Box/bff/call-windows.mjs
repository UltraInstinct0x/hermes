/**
 * Box/bff/call-windows.mjs: the hours the owner allows the bot to call (S27 R10, owner policy 2026-10-13).
 *
 * `<stateDir>/call-owner.json` (0600, written by the owner or by the later Settings route) is read at every
 * intake, so an edit applies without a restart. A missing file means the defaults; an invalid one means the
 * defaults and ONE log line until it is fixed. Windows are permission, not a promise to call. Dependency-free:
 * the local time comes from Intl, so daylight saving never needs a table.
 */

import fs from 'node:fs'
import path from 'node:path'

export const CALL_OWNER_FILE = 'call-owner.json'
export const DEFAULT_TIMEZONE = 'Europe/Istanbul'
const MAX_WINDOWS = 12
const HHMM = /^([01]\d|2[0-3]):([0-5]\d)$/

export const DEFAULT_WINDOW_CONFIG = Object.freeze({
  timezone: DEFAULT_TIMEZONE,
  windows: Object.freeze([Object.freeze({ start: '12:00', end: '13:00' }), Object.freeze({ start: '18:00', end: '20:00' })]),
  urgentBreaksWindows: true,
})

const minutesOf = (hhmm) => {
  const m = HHMM.exec(typeof hhmm === 'string' ? hhmm : '')
  return m ? Number(m[1]) * 60 + Number(m[2]) : null
}

function validTimezone(timezone) {
  try {
    new Intl.DateTimeFormat('en-GB', { timeZone: timezone })
    return true
  } catch {
    return false
  }
}

/** `{ ok: true, config }` for a usable document (missing fields take the defaults), else `{ ok: false }`. */
export function parseWindowConfig(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return { ok: false }
  const timezone = raw.timezone === undefined ? DEFAULT_TIMEZONE : raw.timezone
  if (typeof timezone !== 'string' || !validTimezone(timezone)) return { ok: false }
  const urgentBreaksWindows = raw.urgentBreaksWindows === undefined ? true : raw.urgentBreaksWindows
  if (typeof urgentBreaksWindows !== 'boolean') return { ok: false }
  let windows = DEFAULT_WINDOW_CONFIG.windows.map((w) => ({ ...w }))
  if (raw.windows !== undefined) {
    if (!Array.isArray(raw.windows) || raw.windows.length > MAX_WINDOWS) return { ok: false }
    windows = []
    for (const w of raw.windows) {
      const start = minutesOf(w?.start)
      const end = minutesOf(w?.end)
      if (start === null || end === null || start === end) return { ok: false }
      windows.push({ start: w.start, end: w.end })
    }
  }
  return { ok: true, config: { timezone, windows, urgentBreaksWindows } }
}

/** Minutes since local midnight in `timezone` at `nowMs`. */
export function localMinutes(timezone, nowMs) {
  const parts = new Intl.DateTimeFormat('en-GB', { timeZone: timezone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(new Date(nowMs))
  const get = (type) => Number(parts.find((p) => p.type === type)?.value)
  return (get('hour') % 24) * 60 + get('minute')
}

/** Is `nowMs` inside any window? A window with start after end runs overnight (22:00-02:00). */
export function isInsideWindows(config, nowMs) {
  const now = localMinutes(config.timezone, nowMs)
  return config.windows.some((w) => {
    const start = minutesOf(w.start)
    const end = minutesOf(w.end)
    return start < end ? now >= start && now < end : now >= start || now < end
  })
}

/** A loader that re-reads the file on every call and logs an invalid file once, until it is valid or gone. */
export function createWindowConfigLoader({ stateDir, log = () => {} }) {
  const file = path.join(stateDir, CALL_OWNER_FILE)
  let warned = false
  return () => {
    let text
    try {
      text = fs.readFileSync(file, 'utf8')
    } catch {
      warned = false
      return DEFAULT_WINDOW_CONFIG
    }
    let parsed = { ok: false }
    try {
      parsed = parseWindowConfig(JSON.parse(text))
    } catch {
      // not JSON: handled below
    }
    if (parsed.ok) {
      warned = false
      return parsed.config
    }
    if (!warned) log(`${CALL_OWNER_FILE} is not valid; the default call hours apply until it is fixed`)
    warned = true
    return DEFAULT_WINDOW_CONFIG
  }
}
