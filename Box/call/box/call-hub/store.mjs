// box/call-hub/store.mjs: file persistence for calls (S19 section 9). Node builtins only.
//
//   <dir>/calls/<call_id>.json     the call and its participants (the `calls` and `call_participants` rows)
//   <dir>/events/<call_id>.jsonl   append-only audit and replay (the `call_events` rows), one JSON per line
//
// Why files and not SQLite: node:sqlite is still flagged experimental on Node 22 (the pinned runtime),
// and the volume is tiny (a call is a few hundred events). Writes are atomic (temp file + rename) and
// 0600 inside a 0700 directory. The shape matches the analysis tables, so a move to SQLite later is a
// swap of this one module. Partial transcripts are never stored.
import fs from 'node:fs'
import path from 'node:path'

export const RETENTION_MS = 90 * 24 * 3_600_000
const CALL_ID = /^[0-9a-f-]{36}$/

export function createStore({ dir, now = Date.now, retentionMs = RETENTION_MS, fsImpl = fs } = {}) {
  if (!dir) throw new Error('createStore requires a dir')
  const callsDir = path.join(dir, 'calls')
  const eventsDir = path.join(dir, 'events')
  fsImpl.mkdirSync(callsDir, { recursive: true, mode: 0o700 })
  fsImpl.mkdirSync(eventsDir, { recursive: true, mode: 0o700 })

  const assertId = (callId) => {
    if (!CALL_ID.test(String(callId))) throw new Error('invalid call id')
    return callId
  }
  const callFile = (id) => path.join(callsDir, `${assertId(id)}.json`)
  const eventFile = (id) => path.join(eventsDir, `${assertId(id)}.jsonl`)

  function saveCall(record) {
    const file = callFile(record.call_id)
    const tmp = `${file}.${process.pid}.tmp`
    fsImpl.writeFileSync(tmp, JSON.stringify(record), { mode: 0o600 })
    fsImpl.renameSync(tmp, file)
  }

  function appendEvent(callId, event) {
    fsImpl.appendFileSync(eventFile(callId), `${JSON.stringify(event)}\n`, { mode: 0o600 })
  }

  function readEvents(callId, { since = 0, limit = 1000 } = {}) {
    let text
    try {
      text = fsImpl.readFileSync(eventFile(callId), 'utf8')
    } catch {
      return []
    }
    const out = []
    for (const line of text.split('\n')) {
      if (!line) continue
      try {
        const ev = JSON.parse(line)
        if (ev.seq > since) out.push(ev)
      } catch {
        // a torn last line (crash mid-append) is skipped, never fatal
      }
    }
    return out.slice(-limit)
  }

  function loadCalls() {
    const out = []
    for (const name of fsImpl.readdirSync(callsDir)) {
      if (!name.endsWith('.json')) continue
      try {
        out.push(JSON.parse(fsImpl.readFileSync(path.join(callsDir, name), 'utf8')))
      } catch {
        // an unreadable record is left alone for the owner to inspect
      }
    }
    return out
  }

  /** Delete calls (and their events) that ended more than `retentionMs` ago. Returns how many. */
  function prune() {
    const cutoff = now() - retentionMs
    let removed = 0
    for (const record of loadCalls()) {
      const endedAt = Number(record.ended_at)
      if (!Number.isFinite(endedAt) || endedAt <= 0 || endedAt >= cutoff || !CALL_ID.test(String(record.call_id))) continue
      for (const file of [callFile(record.call_id), eventFile(record.call_id)]) {
        try {
          fsImpl.rmSync(file, { force: true })
        } catch {
          // best effort; the next prune retries
        }
      }
      removed += 1
    }
    return removed
  }

  return { saveCall, appendEvent, readEvents, loadCalls, prune, dir }
}
