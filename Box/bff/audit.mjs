/**
 * Box/bff/audit.mjs — append-only, bounded, secret-free audit log (S07 R12).
 *
 * One NDJSON line per event in `<stateDir>/audit.log` (0600). When the next
 * line would push the file past `maxBytes` it is renamed to `audit.log.1` (one
 * backup, overwritten) and a fresh file starts, so disk use stays bounded.
 * Callers pass ids already shortened to 6 chars; this module also clamps any
 * `*6` field and never accepts a free-form actor.
 */

import fs from 'node:fs'
import path from 'node:path'

export const AUDIT_EVENTS = ['pair.create', 'pair.redeem.ok', 'pair.redeem.fail', 'device.revoke', 'device.token.issue', 'push.test', 'call.ws.open', 'call.ws.refuse', 'apns.register', 'apns.unregister', 'apns.test', 'push.intake.refuse', 'voip.register', 'voip.unregister', 'call_owner.test_ring', 'call_owner.request', 'call_owner.intake.refuse']

const DEFAULT_ACTOR = {
  'pair.create': 'desktop',
  'pair.redeem.ok': 'anon',
  'pair.redeem.fail': 'anon',
  'push.test': 'desktop',
}

function cleanActor(actor, event) {
  if (actor === 'desktop' || actor === 'anon') return actor
  if (typeof actor === 'string' && /^device:[A-Za-z0-9_-]{1,6}$/.test(actor)) return actor
  return DEFAULT_ACTOR[event] ?? 'anon'
}

function cleanDetail(detail) {
  const out = {}
  for (const [key, value] of Object.entries(detail ?? {})) {
    if (key === 'actor') continue
    out[key] = key.endsWith('6') && typeof value === 'string' ? value.slice(0, 6) : value
  }
  return out
}

export function createAuditLog({ stateDir, now = () => Date.now(), maxBytes = 1_048_576 } = {}) {
  const file = path.join(stateDir, 'audit.log')
  const backup = `${file}.1`

  function sizeOf(target) {
    try {
      return fs.statSync(target).size
    } catch {
      return 0
    }
  }

  function parseLines(target) {
    try {
      return fs
        .readFileSync(target, 'utf8')
        .split('\n')
        .filter(Boolean)
        .map((line) => JSON.parse(line))
    } catch {
      return []
    }
  }

  return {
    path: file,

    /** Append one event. Never throws: a write failure must not break the request. */
    record(event, detail = {}) {
      try {
        const line =
          JSON.stringify({
            ts: Math.floor(now() / 1000),
            event,
            actor: cleanActor(detail?.actor, event),
            detail: cleanDetail(detail),
          }) + '\n'
        fs.mkdirSync(stateDir, { recursive: true })
        const current = sizeOf(file)
        if (current > 0 && current + Buffer.byteLength(line) > maxBytes) fs.renameSync(file, backup)
        fs.appendFileSync(file, line, { mode: 0o600 })
        fs.chmodSync(file, 0o600)
        return true
      } catch {
        return false
      }
    },

    /** Records oldest first: the backup file, then the current one. */
    read() {
      return [...parseLines(backup), ...parseLines(file)]
    },
  }
}
