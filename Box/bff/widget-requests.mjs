/**
 * Box/bff/widget-requests.mjs: widget questions in the request Live Activity (docs/neo-requests.md,
 * Widget questions).
 *
 * A Bot can ask with a widget (an approval, a `choice` question or a form) instead of a native prompt. Those
 * never reach the ledger, so the push plugin sends no `request.opened` for them. This reads the widget store
 * (`<hermes root>/widgets/w_*.json`, the hermes-app-widgets plugin's) every few seconds, as `/app-widgets
 * open` lists it, and turns each question that starts or stops waiting into the same intake events the
 * planner already handles. They always open the app (`needsApp`, no choices): the Lock Screen answer path
 * is the ledger's, and a widget's answer is its own claimed message. A private widget says only
 * "Private request". Nothing here logs a title, a question or an answer.
 */

import fs from 'node:fs'
import path from 'node:path'

export const WIDGET_POLL_MS = 10_000
const ASKING_TYPES = new Set(['approval', 'choice', 'form'])
const ID = /^w_[A-Za-z0-9]{6,40}$/

function epochSeconds(value) {
  if (typeof value !== 'string') return null
  const ms = Date.parse(value)
  return Number.isFinite(ms) ? ms / 1000 : null
}

/** Each stored widget record by id; unreadable files are left out. */
export function readWidgetStore(dir) {
  const records = new Map()
  let names = []
  try {
    names = fs.readdirSync(dir)
  } catch {
    return records
  }
  for (const name of names) {
    const id = name.endsWith('.json') ? name.slice(0, -5) : ''
    if (!ID.test(id)) continue
    try {
      const record = JSON.parse(fs.readFileSync(path.join(dir, name), 'utf8'))
      if (record && typeof record === 'object') records.set(id, { ...record, id })
    } catch {
      // A file mid-write reads again next time.
    }
  }
  return records
}

/**
 * The questions still waiting, as `/app-widgets open` decides it: top level, an asking type, not
 * suggestions, its newest revision unanswered, unresolved, unexpired and not replaced in its own chat.
 * Returns `request.opened` events by request id.
 */
export function waitingWidgetEvents(records, nowS) {
  const superseded = new Set()
  for (const record of records.values()) {
    const latest = Array.isArray(record.revisions) ? record.revisions.at(-1) : null
    const older = latest && typeof latest === 'object' ? records.get(latest.supersedes) : null
    if (older && older.session_id && older.session_id === record.session_id) superseded.add(older.id)
  }
  const events = new Map()
  for (const record of records.values()) {
    const latest = Array.isArray(record.revisions) ? record.revisions.at(-1) : null
    if (record.parent || !latest || typeof latest !== 'object') continue
    if (!ASKING_TYPES.has(latest.type) || latest.style === 'suggestions') continue
    if (latest.resolution || record.answered?.[String(latest.rev)] || superseded.has(record.id)) continue
    const expires = epochSeconds(latest.expires_at)
    if (expires !== null && nowS >= expires) continue
    const producer = record.producer ?? latest.producer ?? {}
    const bot = typeof producer.bot === 'string' && producer.bot ? producer.bot : 'hermes'
    const isPrivate = latest.sensitivity === 'private'
    const words = latest.type === 'approval' ? latest.subject?.summary : latest.type === 'form' ? latest.intro : latest.question
    const title = typeof latest.title === 'string' ? latest.title.trim() : ''
    const question = typeof words === 'string' ? words.trim() : ''
    const prompt = isPrivate ? 'Private request' : [title, question].filter(Boolean).join(': ') || 'Question'
    const requestId = `widget-${record.id}-${latest.rev}`
    events.set(requestId, {
      type: 'request.opened',
      requestId,
      kind: 'clarify',
      profile: bot === 'hermes' ? 'default' : bot,
      ...(typeof producer.name === 'string' ? { botName: producer.name } : {}),
      prompt,
      choices: [],
      needsApp: true,
      ...(typeof record.session_id === 'string' && record.session_id ? { sessionId: record.session_id } : {}),
      createdAt: Number.isFinite(record.created_at) ? record.created_at : nowS,
      ...(expires !== null ? { expiresAt: expires } : {}),
    })
  }
  return events
}

/** How a question that stopped waiting ended, for the activity's final line. */
export function widgetOutcome(records, requestId, nowS) {
  const match = /^widget-(w_[A-Za-z0-9]{6,40})-(\d+)$/.exec(requestId)
  const record = match ? records.get(match[1]) : null
  const latest = Array.isArray(record?.revisions) ? record.revisions.at(-1) : null
  if (!latest || String(latest.rev) !== match[2]) return 'noLongerWaiting'
  if (latest.resolution?.state === 'expired') return 'expired'
  if (latest.resolution || record.answered?.[match[2]]) return 'answeredElsewhere'
  const expires = epochSeconds(latest.expires_at)
  return expires !== null && nowS >= expires ? 'expired' : 'noLongerWaiting'
}

/**
 * The widget store's folder. The plugin keeps it in the Hermes root (`get_default_hermes_root()`), while the
 * BFF may run with `HERMES_HOME` set to a profile (`<root>/profiles/<name>`), whose own home has none.
 */
export function widgetStoreDir(hermesHome) {
  const home = path.resolve(hermesHome)
  const parent = path.dirname(home)
  return path.basename(parent) === 'profiles' ? path.join(path.dirname(parent), 'widgets') : path.join(home, 'widgets')
}

/**
 * Polls the store and sends the differences to `intake` (the APNs push's). The first read after a start
 * announces everything waiting, as the planner keeps no requests across a restart.
 */
export function createWidgetRequests({ hermesHome, intake, now = Date.now, log = () => {}, pollMs = WIDGET_POLL_MS }) {
  const dir = widgetStoreDir(hermesHome)
  let known = new Set()
  let timer = null
  let busy = false

  async function poll() {
    if (busy) return
    busy = true
    try {
      const nowS = now() / 1000
      const records = readWidgetStore(dir)
      const waiting = waitingWidgetEvents(records, nowS)
      for (const [requestId, event] of waiting) {
        if (known.has(requestId)) continue
        const result = await intake(event)
        if (!result?.ok) log(`widget request not announced: ${result?.reason ?? 'unknown'}`)
      }
      for (const requestId of known) {
        if (waiting.has(requestId)) continue
        await intake({ type: 'request.resolved', requestId, outcome: widgetOutcome(records, requestId, nowS) })
      }
      known = new Set(waiting.keys())
    } catch (error) {
      log(`widget requests: ${error?.code ?? error?.name ?? 'error'}`)
    } finally {
      busy = false
    }
  }

  return {
    poll,
    start() {
      void poll()
      timer = setInterval(() => void poll(), pollMs)
      timer.unref?.()
    },
    close() {
      if (timer) clearInterval(timer)
      timer = null
    },
  }
}
