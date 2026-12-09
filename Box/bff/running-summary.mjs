/**
 * Box/bff/running-summary.mjs: the running-session summary of the always-on Hermes bubble (S25).
 *
 * Pure functions, no clock and no I/O. The box plugin (`Tools/hermes-bot-push`) reports what runs in each Hermes
 * process (`running.state`: a bot's own turn with its current tool, and one group per delegating turn with its
 * task counts); this module turns those rows into the bubble's `running` rows and its `+N more` count.
 *
 * The same words are built on the iPhone (`HermesActivityKit` `RunningSummary`) for the open chat while the app
 * is alive. Both sides are pinned by one table: `ios/Packages/HermesKit/Tests/HermesKitTests/Fixtures/running-summary-cases.json`.
 * Wording follows the chat (S23 `DelegationText`): a child's live line is "Using <tool words>", one delegation reads
 * "Working in a chat: <topic>", several read "3 chats: 1 done, 2 working". No em-dashes, nothing invented: a turn
 * without a known tool says "Working".
 */

/** At most this many rows are shown; the rest are counted in `runningMore`. */
export const RUNNING_LIMIT = 2
export const RUNNING_LINE_MAX = 60
export const RUNNING_TOPIC_MAX = 48
const BOT_NAME_MAX = 40

/** Collapse whitespace and cut on a word boundary with ONE ASCII ellipsis (the chat's `DelegationText.clip`). */
export function clipWords(text, limit) {
  const clean = String(text ?? '').split(/\s+/).filter(Boolean).join(' ')
  if (clean.length <= limit) return clean
  const cut = clean.slice(0, limit)
  const space = cut.lastIndexOf(' ')
  return `${(space > 0 ? cut.slice(0, space) : cut).replace(/^[ ,;:.\t]+|[ ,;:.\t]+$/g, '')}...`
}

/** `read_file` -> `read file` (the chat's `DelegationText.toolWords`). */
export function toolWords(name) {
  return String(name ?? '').split(/[_-]+/).filter(Boolean).join(' ').trim()
}

const LEADING_VERBS = new Set([
  'research', 'write', 'find', 'read', 'analyze', 'analyse', 'scan', 'build', 'create', 'update', 'review', 'summarize',
  'summarise', 'check', 'explore', 'investigate', 'implement', 'test', 'run', 'fix', 'refactor', 'draft', 'prepare',
  'gather', 'compile', 'produce', 'generate', 'look', 'report', 'verify', 'compare', 'inspect', 'audit', 'examine',
  'diagnose', 'monitor', 'search', 'collect', 'list', 'document',
])

/** A short subject for a delegated goal: first sentence, first clause, a leading common verb lower-cased (S23). */
export function taskTopic(goal) {
  const clean = String(goal ?? '').split(/\s+/).filter(Boolean).join(' ')
  if (!clean) return ''
  const sentence = clean.split(/(?<=[.!?])\s/)[0] ?? clean
  const clause = sentence.split(/[:;]\s/)[0] ?? sentence
  const word = /^[A-Za-z]+/.exec(clause)?.[0] ?? ''
  const lowered = word && LEADING_VERBS.has(word.toLowerCase()) ? word.toLowerCase() + clause.slice(word.length) : clause
  return clipWords(lowered, RUNNING_TOPIC_MAX)
}

/** "Opened 3 chats" (the app's `DelegationText.batchBubbleLabel`, no counts of done or working). */
export function tasksLabel({ done = 0, working = 0, failed = 0 }) {
  const total = done + working + failed
  return `Opened ${total} ${total === 1 ? 'chat' : 'chats'}`
}

/**
 * The one line of a running row.
 * - turn: "Using terminal" while a tool runs, else "Working".
 * - tasks: one delegation "Working in a chat: <topic>" (or "Working in a chat" without a goal), several the counts.
 */
export function runningLine(row) {
  if (row.kind === 'tasks') {
    const total = (row.done ?? 0) + (row.working ?? 0) + (row.failed ?? 0)
    if (total <= 1) {
      const topic = taskTopic(row.goal)
      return clipWords(topic ? `Working in a chat: ${topic}` : 'Working in a chat', RUNNING_LINE_MAX)
    }
    return clipWords(tasksLabel(row), RUNNING_LINE_MAX)
  }
  const words = toolWords(row.tool)
  return clipWords(words ? `Using ${words}` : 'Working', RUNNING_LINE_MAX)
}

/** Longest running first (its timer is the one worth reading), then a turn before a task group, then by bot. */
function order(a, b) {
  if (a.startedAt !== b.startedAt) return a.startedAt - b.startedAt
  if (a.kind !== b.kind) return a.kind === 'turn' ? -1 : 1
  return String(a.botKey).localeCompare(String(b.botKey))
}

/**
 * `{ running, runningMore }` for the content state, from every reported row. Empty input gives
 * `{ running: [], runningMore: 0 }` and the caller writes no key at all (an old widget's state stays identical).
 * @param {Array<{botKey:string, botName:string, kind:'turn'|'tasks', startedAt:number, tool?:string|null,
 *   goal?:string|null, working?:number, done?:number, failed?:number}>} rows  startedAt in epoch seconds
 */
/**
 * One bot can have TWO Hermes processes reporting the same turn: the desktop's attached `serve` session and the
 * profile's own gateway (a bot-to-bot delivery runs in the gateway while the app watches serve). Both send
 * `running.state` for the same profile, so the bubble and `/bff/running` must fold them back into one bot: one
 * turn row (the earliest, a turn starts once) and the fuller task row. Without this the bubble shows a bot twice
 * and the desktop's per-bot signal can be dragged by the process it is not watching.
 */
export function coalesceRunning(rows) {
  const byBot = new Map()
  for (const row of rows) {
    const key = row.botKey ?? ''
    const list = byBot.get(key) ?? []
    const same = list.findIndex((r) => r.kind === row.kind)
    if (same === -1) list.push({ ...row })
    else if (row.kind === 'turn') {
      const prev = list[same]
      const merged = (row.startedAt ?? 0) < (prev.startedAt ?? 0) ? { ...row } : { ...prev }
      // either process seeing the text stream makes the bot speak
      const speaker = [row, prev].find((r) => r.phase === 'speaking')
      if (speaker) Object.assign(merged, { phase: 'speaking', since: speaker.since })
      list[same] = merged
    } else if ((row.working ?? 0) > (list[same].working ?? 0)) list[same] = { ...row }
    byBot.set(key, list)
  }
  return [...byBot.values()].flat()
}

export function summarizeRunning(rows, { limit = RUNNING_LIMIT } = {}) {
  const live = rows.filter((r) => r.kind === 'turn' || (r.working ?? 0) > 0)
  const sorted = [...live].sort(order)
  const running = sorted.slice(0, limit).map((r) => ({
    botKey: r.botKey,
    botName: clipWords(r.botName, BOT_NAME_MAX),
    kind: r.kind,
    startedAt: Math.floor(r.startedAt),
    line: runningLine(r),
  }))
  return { running, runningMore: Math.max(0, sorted.length - running.length) }
}
