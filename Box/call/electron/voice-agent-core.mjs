// electron/voice-agent-core.mjs: the PURE part of the voice agent (constants, sanitizers, prompt and
// context builders, reply classification, seed and digest helpers). Extracted from voice-agent.mjs so the
// desktop (electron/voice-agent.mjs) and the server-held call hub (box/call-hub) import the SAME code and
// never fork it. Imports only Node builtins and sibling pure modules: it runs under plain Node, no Electron.
import { randomUUID } from 'node:crypto'
import { mapTranscriptRow, stripVoiceStyleTags } from './runtime-core.mjs'
import { DELEGATION_FILLER_KINDS, FILLER_LANGS } from './voice-fillers.mjs'

export const VOICE_DELEGATE_EVENT = 'voice.delegate'
export const MAX_PROMPT = 4000
export const MAX_CONTEXT = 300
/** The reply handed back to the voice agent for a summary is bounded: it only has to say the gist. */
export const MAX_RESULT = 1500
/** A reply up to this long (and plain) is spoken as it is, under `delivery: summarize`. */
export const SHORT_REPLY_MAX = 280
/** Every hand-back to the voice agent starts with this, so the persona can recognise it. */
export const RESULT_MARKER = '[your result]'
/** The title that makes a session the profile's canonical Bot Chat. */
export const CANONICAL_TITLE = 'Bot Chat'
/**
 * What the bot is told about its audience with every delegated request: the corrected prompt, (a
 * context line,) a blank line, then this. The chat strips both to match the bubble
 * (src/features/voice-turns/types.ts).
 */
export const AUDIENCE_NOTE =
  '[Voice call is live. Lead with the answer in one or two short speakable sentences, without markdown or links. If you put anything on screen, say so. This is about the Hermes app unless another app is named; do not launch other Mac apps or sites unless asked.]'
export const DEFAULT_SEED_TURNS = 6
/** A call that starts within this long of the previous one ending is a resume, not a new hello. */
export const DEFAULT_GREETING_COOLDOWN_MS = 10_000
/**
 * A voice chat is only CONTINUED when its last turn is this recent (a hang-up and a quick call back). Past it the
 * next call starts a fresh voice chat with the normal greeting, no "shall we continue?" and no seed. 20 minutes.
 */
export const DEFAULT_CONTEXT_MAX_AGE_MS = 20 * 60_000
/** Env override of that window, in milliseconds (`0` keeps a voice chat forever, as the first build did). */
export const CONTEXT_MAX_AGE_ENV = 'HERMES_VOICE_CONTEXT_MAX_AGE_MS'

/** The continuity window: the env value when it is a whole number of ms >= 0, else the default. */
export function contextMaxAgeFromEnv(env = typeof process === 'undefined' ? {} : process.env) {
  const raw = env?.[CONTEXT_MAX_AGE_ENV]
  if (typeof raw !== 'string' || !/^\d{1,12}$/.test(raw.trim())) return DEFAULT_CONTEXT_MAX_AGE_MS
  return Number(raw.trim())
}
/** The voice flow (the read-only transcript of the call) keeps this many rows. */
export const FLOW_MAX_ROWS = 200
export const DEFAULT_ROLLOVER_MESSAGES = 150
/** Tools the voice profile has now that an older voice chat may lack (`end_call`, added after the first calls). Bump when a tool is added. */
export const DEFAULT_EXPECTED_VOICE_TOOLS = Object.freeze(['end_call', 'go_standby'])
/** Finals this soon after a Stop belong to the interrupted turn and are not relayed. */
export const STOP_GRACE_MS = 5000
export const MAX_NOTE = 300
export const MAX_NOTES = 3
const SEED_LINE_MAX = 160
const DIGEST_MAX_ROWS = 3
const DIGEST_LINE_MAX = 200
const DIGEST_TOTAL_MAX = 600

/** bot key (`gatewayId::profile`) -> voice agent profile. Today: the Oracle bot has one. */
export const DEFAULT_VOICE_AGENTS = Object.freeze({ 'oracle::hermesbot': 'hermesvoice' })

/** Parse HERMES_BOT_VOICE_AGENTS (a JSON map). `{}` switches the feature off; junk keeps the default. */
export function parseVoiceAgents(raw) {
  if (typeof raw !== 'string' || !raw.trim()) return { ...DEFAULT_VOICE_AGENTS }
  let obj
  try {
    obj = JSON.parse(raw)
  } catch {
    return { ...DEFAULT_VOICE_AGENTS }
  }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return { ...DEFAULT_VOICE_AGENTS }
  const out = {}
  for (const [key, value] of Object.entries(obj)) {
    if (typeof value === 'string' && value.trim() && key.includes('::') && key.trim()) out[key.trim()] = value.trim()
  }
  return out
}

/** Hermes' own marker for a turn the app cut short (we interrupt right after voice.delegate): not a line of the call. */
export const INTERRUPT_MARKER = /^\s*Operation interrupted\b/i

const SILENT_TAIL = /\[(?:S(?:I(?:L(?:E(?:N(?:T\]?)?)?)?)?)?)?\s*$/

/**
 * What may be spoken of the voice agent's text so far. A stray [SILENT] marker (even half-arrived)
 * is cut as a precaution; nothing relies on the model producing one. Whitespace is NOT trimmed: the
 * call's reply streamer measures progress by length, so the text handed to it must only ever grow.
 */
export function speakableText(text) {
  let out = String(text ?? '')
  // a context block the model wrote out by imitation is plumbing: cut it, finished or still arriving
  out = out.replace(/\[voice context[^\]]*\][\s\S]*?\[end context\]/g, '')
  out = out.replace(/\[voice context[\s\S]*$/, '').replace(/\[v(?:o(?:i(?:c(?:e(?: (?:c(?:o(?:n(?:t(?:e(?:x(?:t)?)?)?)?)?)?)?)?)?)?)?)?$/, '')
  // a tool call the model wrote out as plain text instead of calling it (`[voice_delegate prompt=...]</parameter></invoke>`) is never
  // spoken: cut from its start to the end, finished or still arriving
  out = out.replace(/\[(?:voice_delegate|end_call|show_on_screen|clear_screen|app_layout|desktop_preview|drive_preview|tool_search|tool_call)\b[\s\S]*$/, '')
  out = out.replace(/<\/?(?:parameter|invoke|function_calls|antml:[a-z_]+)\b[\s\S]*$/, '').replace(/\[voice_[a-z]*$/, '')
  out = out.replace(SILENT_TAIL, '')
  return INTERRUPT_MARKER.test(out) ? '' : out
}

/** The corrected request out of a `voice.delegate` payload, or null when it is not usable. */
export function sanitizeDelegatePrompt(payload) {
  if (!payload || typeof payload !== 'object') return null
  const raw = payload.prompt
  if (typeof raw !== 'string') return null
  const prompt = raw.trim().slice(0, MAX_PROMPT)
  return prompt || null
}

/**
 * A whole `voice.delegate` payload: the prompt, how the bot's answer is to be delivered (`speak_full`
 * reads everything, anything else is `summarize`) and an optional context line that spells out what
 * the request refers back to. Brackets are neutralised so the line cannot break the message format.
 */
export function sanitizeDelegation(payload) {
  const prompt = sanitizeDelegatePrompt(payload)
  if (!prompt) return null
  const delivery = payload.delivery === 'speak_full' ? 'speak_full' : 'summarize'
  const context =
    typeof payload.context === 'string'
      ? payload.context.replace(/[\r\n]+/g, ' ').replace(/\]/g, ')').replace(/\[/g, '(').replace(/\s+/g, ' ').trim().slice(0, MAX_CONTEXT)
      : ''
  const kind = DELEGATION_FILLER_KINDS.includes(payload.kind) ? payload.kind : 'thinking'
  const lang = FILLER_LANGS.includes(payload.lang) ? payload.lang : 'tr'
  return { prompt, delivery, context, kind, lang }
}

export const MAX_SAID = 600

/** The owner's own words for a delegation line: one line, no `]` (so the bracket parse is unambiguous), cut at MAX_SAID. */
export function normalizeSaid(said) {
  const t = String(said ?? '').replace(/\s+/g, ' ').replace(/\]/g, ')').trim()
  return t.length > MAX_SAID ? `${t.slice(0, MAX_SAID - 1).trimEnd()}…` : t
}

/** The same words up to case, spacing and closing punctuation: a `said` like that adds nothing to the request. */
const sameWords = (a, b) => {
  const key = (t) => normalizeSaid(t).replace(/[.!?…\s]+$/, '').toLowerCase()
  return key(a) === key(b)
}

/**
 * What is submitted to the bot's chat for one delegation:
 * `<prompt>[\n\n[Context: <context>]][\n\n[Said: <said>]]\n\n<AUDIENCE_NOTE>`.
 * `said` is what the owner actually said (omitted when empty or the same as the prompt).
 */
export function buildDelegatedText({ prompt, context = '', said = '' }) {
  const words = normalizeSaid(said)
  const sameAsPrompt = sameWords(words, prompt)
  return `${prompt}${context ? `\n\n[Context: ${context}]` : ''}${words && !sameAsPrompt ? `\n\n[Said: ${words}]` : ''}\n\n${AUDIENCE_NOTE}`
}

/**
 * The inverse of buildDelegatedText: `{ request, context, said, hasNote: true }`, or null when the
 * text does not end with the exact AUDIENCE_NOTE. Rows without a [Said:] line (older builds) give
 * said = null. The ONE parser: the desktop renderer (src/features/voice-turns/types.ts) and the iOS
 * app mirror it, checked against the shared fixture table.
 */
export function parseDelegatedText(text) {
  const t = String(text ?? '')
  if (!t.endsWith(AUDIENCE_NOTE)) return null
  let rest = t.slice(0, t.length - AUDIENCE_NOTE.length).replace(/\s+$/, '')
  let said = null
  let context = null
  const s = /\n\n\[Said: ([^\]]*)\]$/.exec(rest)
  if (s) {
    said = s[1]
    rest = rest.slice(0, s.index)
  }
  const c = /\n\n\[Context: ([^\]]*)\]$/.exec(rest)
  if (c) {
    context = c[1]
    rest = rest.slice(0, c.index)
  }
  return { request: rest, context, said, hasNote: true }
}

/**
 * Every request one Hermes user row holds. The gateway STEERS a second hand-over into the same row while the bot's turn runs
 * (`...unless asked.]\nsecond request`), so a row may hold several texts that end with the note and a follow-up after the last
 * note (`isSteer`). Null when the row has no note. Mirrored by `parseDelegatedSegments` in src/features/voice-turns/types.ts and
 * `VoiceRequestText.segments` on the iPhone, all pinned by the `merged` table of voice-request-cases.json.
 */
export function parseDelegatedSegments(text) {
  const t = String(text ?? '')
  if (!t.includes(AUDIENCE_NOTE)) return null
  const parts = t.split(AUDIENCE_NOTE)
  const out = []
  parts.forEach((raw, index) => {
    let rest = raw.trim()
    if (index < parts.length - 1) {
      let said = null
      let context = null
      const s = /\n\n\[Said: ([^\]]*)\]$/.exec(rest)
      if (s) {
        said = s[1]
        rest = rest.slice(0, s.index).trim()
      }
      const c = /\n\n\[Context: ([^\]]*)\]$/.exec(rest)
      if (c) {
        context = c[1]
        rest = rest.slice(0, c.index).trim()
      }
      if (rest) out.push({ request: rest, context, said, isSteer: false })
    } else if (rest) {
      out.push({ request: rest, context: null, said: null, isSteer: true })
    }
  })
  // a note followed by text but with no request before it is not a hand-over: the row stays as it is
  return out.some((segment) => !segment.isSteer) ? out : null
}

const STRUCTURED = [
  /```/,
  /`[^`\n]+`/,
  /https?:\/\//i,
  /\*\*|__/,
  /^\s{0,3}#{1,6}\s/m,
  /^\s*[-*+]\s+\S/m,
  /^\s*\d+[.)]\s+\S/m,
  /\|.*\|/,
  /(?:^|\s)~?\/[\w.-]+\/[\w./-]*/,
]

/** Code, a link, a list, a table, a path or markdown: not something to read out as it is. */
export function isStructured(text) {
  return STRUCTURED.some((re) => re.test(String(text ?? '')))
}

/** `verbatim` (short and plain: say it as it is), `summarize` (long or structured), `empty`. */
export function classifyReply(text) {
  const t = String(text ?? '').trim()
  if (!t) return 'empty'
  if (t.length > SHORT_REPLY_MAX) return 'summarize'
  return isStructured(t) ? 'summarize' : 'verbatim'
}

/** The part of `text` up to its last finished sentence ('' when there is none). */
export function leadOf(text) {
  let end = 0
  const re = /[.!?…]+(?=\s|$)|\n+/g
  for (let m = re.exec(text); m; m = re.exec(text)) end = m.index + m[0].length
  return text.slice(0, end)
}

/**
 * The message that hands the bot's reply (or a delivery failure) to the voice agent. With no
 * `request` it is something the bot finished on its own, which the voice agent mentions in passing.
 * `heard` is the start of the reply the person already heard read out.
 */
export function buildResultPrompt({ request, reply = '', failure = null, heard = '' }) {
  if (failure) {
    const asked = `What you were working on: "${String(request ?? '').slice(0, 300)}"`
    return `${RESULT_MARKER} You could not get that started (${String(failure).slice(0, 120)}). ${asked}\nTell the person in one short spoken sentence that it did not work out and offer to try again.`
  }
  const text = String(reply ?? '').trim()
  const body = text ? text.slice(0, MAX_RESULT) : '(you finished without any text to read out; the details are in the chat)'
  const opener = request === undefined || request === null
    ? `${RESULT_MARKER} You worked something out on your own (nobody asked you for it just now).`
    : `${RESULT_MARKER} What you were working on: "${String(request).slice(0, 300)}"`
  if (heard.trim()) {
    // part of it was already read out: only the rest comes, and it may earn one closing sentence or nothing
    return `${opener}\nYou already said this aloud: "${heard.trim().slice(0, 300)}". Do not repeat anything you already said.\nWhat is left that you did not say:\n${body}\n---\nSay at most ONE short closing sentence about what is left (for example that the details are in the chat), in your own voice. If what you already said covers it, answer exactly [SILENT].`
  }
  if (request === undefined || request === null) {
    return `${opener}\nWhat you worked out:\n${body}\n---\nTell the person in one short by-the-way sentence, as your own result. If the details are long, say they are in the chat.`
  }
  return `${opener}\nWhat you worked out:\n${body}\n---\nTell the person the outcome in one or two short spoken sentences, not the process, as your own result in your own words. If the details are long or on screen, say they are in the chat.`
}

/** Where a piece of work stands, from the live frames of its session: a short phrase, or null when nothing is known. */
export function describeActivity(a) {
  if (!a || (!a.tool && !a.summary && !a.tail)) return null
  const parts = []
  if (a.tool) parts.push(`using ${a.tool}${a.preview ? ` on "${cut(String(a.preview).replace(/\s+/g, ' '), 80)}"` : ''}${a.count ? ` (${a.count} steps so far)` : ''}`)
  const note = a.summary || a.tail
  if (note) parts.push(`latest: "${cut(String(note).replace(/\s+/g, ' ').trim(), 120)}"`)
  return parts.join('; ')
}

/** The nudge for a status sentence while work runs. */
export function buildProgressPrompt({ request, seconds, activity }) {
  const where = describeActivity(activity)
  const state = where ? `Where you are: ${where}.` : 'You have nothing concrete to report yet; you are still on it.'
  return `[your progress] You have been working on "${String(request ?? '').slice(0, 200)}" for about ${Math.max(1, Math.round(seconds))} seconds and the person has heard nothing since. ${state}\nSay ONE short, natural sentence about how it is going, in your own words and different from any earlier update. No questions, and never mention anyone else.`
}

/**
 * A correction the person made to a name ("brime agent değil prime agent", "not brime, I said prime"),
 * or null. Cheap and conservative: the wrong and the right term are at most four words each.
 */
export function extractCorrection(raw) {
  const text = String(raw ?? '').trim()
  const fold = (t) => t.replace(/İ/g, 'i').toLowerCase().replace(/[çğıöşü]/g, (c) => ({ ç: 'c', ğ: 'g', ı: 'i', ö: 'o', ş: 's', ü: 'u' })[c])
  const f = fold(text)
  const words = (t) => t.trim().split(/\s+/).filter(Boolean).length
  const ok = (t) => t.length >= 2 && words(t) <= 4
  const slice = (m, g) => text.slice(m.index + m[0].indexOf(m[g]), m.index + m[0].indexOf(m[g]) + m[g].length).replace(/^[,.\s]+|[,.\s]+$/g, '')
  let m = /^(.{2,40}?)\s+degil[,\s]+(.{2,40})$/.exec(f)
  if (m) {
    const wrong = slice(m, 1)
    const right = slice(m, 2)
    return ok(wrong) && ok(right) ? { wrong, right } : null
  }
  m = /^degil[,\s]+(.{2,40})$/.exec(f)
  if (m) {
    const right = slice(m, 1)
    return ok(right) ? { wrong: null, right } : null
  }
  m = /\bnot\s+(.{2,30}?),?\s+(?:i said|i meant|it'?s|it is)\s+(.{2,40})$/.exec(f)
  if (m) {
    const wrong = slice(m, 1)
    const right = slice(m, 2)
    return ok(wrong) && ok(right) ? { wrong, right } : null
  }
  return null
}

// --- context blocks and continuity -------------------------------------------

const CONTEXT_BLOCK = /\[voice context[^\]]*\][\s\S]*?\[end context\]\n?/g

/** Remove every context block (notes the app put in front of a message) from a row's text. */
export function stripContextBlocks(text) {
  return String(text ?? '').replace(CONTEXT_BLOCK, '')
}

/** A session id as the marker carries it: nothing that could break the bracket. */
const markerId = (id) => String(id ?? '').replace(/[^\w.:-]/g, '').slice(0, 80)

/**
 * The block in front of a call's first message. Its head is the session's birth certificate:
 * `persona=vN` (the persona deployed then) and `bot=<id>` (the bot's chat tip then: a compaction moves it).
 */
export function contextBlock({ persona = null, bot = null, lines = [] }) {
  const botId = bot ? markerId(bot) : ''
  if (persona == null && !botId && lines.length === 0) return ''
  const marks = [persona == null ? '' : `persona=v${persona}`, botId ? `bot=${botId}` : ''].filter(Boolean)
  const head = marks.length ? `[voice context ${marks.join(' ')}]` : '[voice context]'
  return `${head}\n${lines.map((l) => `${l}\n`).join('')}[end context]\n`
}

/** `persona v4` in the profile's description: the version of the persona deployed on the gateway. */
export function personaVersionOf(description) {
  const m = /persona v(\d+)/i.exec(String(description ?? ''))
  return m ? Number(m[1]) : null
}

const rowText = (row) => (typeof row?.text === 'string' ? row.text : typeof row?.content === 'string' ? row.content : '')

/** The persona version a session was created under: marked in its first user row, else null. */
export function sessionPersonaVersion(rows) {
  const first = (Array.isArray(rows) ? rows : []).find((r) => r?.role === 'user')
  const m = first ? /\[voice context[^\]]*persona=v(\d+)/.exec(rowText(first)) : null
  return m ? Number(m[1]) : null
}

/** The bot's chat tip a session was created against (`bot=<id>` in its first user row), or null when it predates the marker. */
export function sessionBotMarker(rows) {
  const first = (Array.isArray(rows) ? rows : []).find((r) => r?.role === 'user')
  const m = first ? /\[voice context[^\]]*\sbot=([\w.:-]+)/.exec(rowText(first)) : null
  return m ? m[1] : null
}

/** The bot's current chat tip from a `profiles.list` row: `canonical_session.resolved_id` (moves when the chat is compacted), else its id. */
export function botChatTip(profileRow) {
  const c = profileRow?.canonical_session
  const id = c?.resolved_id || c?.id
  return typeof id === 'string' && id ? markerId(id) : null
}

/** Every tool name a session reports in `info.tools` (`{ toolset: [names] }`); empty when it reports none (a lazily built session). */
export function reportedToolNames(info) {
  const tools = info?.tools
  if (!tools || typeof tools !== 'object') return []
  const groups = Array.isArray(tools) ? [tools] : Object.values(tools)
  return groups.flat().filter((n) => typeof n === 'string')
}

/**
 * Why the chat must start over, or null to resume it as it is:
 *  `size`      the chat is past its row cap;
 *  `persona`   the profile declares a newer `persona vN` than the session was born under;
 *  `tools`     the session reports its tools and lacks one the profile is expected to have (created before the tool existed);
 *  `compacted` the bot's chat was compacted since the voice session was born: its chat tip moved, OR its visible
 *              history now starts after the voice session was born (see `compactedSince`);
 * Each signal needs both sides to be known: an unknown value never forces a rollover.
 */
export function needsRollover({ declared, has, messageCount, cap, reportedTools = [], expectedTools = [], botTip = null, hasBot = null, botHeadAt = 0, voiceBornAt = 0 }) {
  if (Number.isFinite(messageCount) && messageCount > cap) return 'size'
  if (declared != null && (has == null || has < declared)) return 'persona'
  if (reportedTools.length > 0 && expectedTools.some((t) => !reportedTools.includes(t))) return 'tools'
  if (botTip && hasBot && botTip !== hasBot) return 'compacted'
  if (compactedSince(botHeadAt, voiceBornAt)) return 'compacted'
  return null
}

/**
 * Did the bot's chat get compacted after the voice session was born? MEASURED on the box (2026-10-13, the owner's
 * /compact): compaction rewrites the SAME chat in place. `profiles.list` `canonical_session` keeps `id` and
 * `resolved_id`, the old rows are flagged compacted, one hidden summary row is added, and the history the gateway
 * serves (`session.resume`) now starts at the kept tail, minutes before the compaction instead of days. So the
 * tip never moves; what moves is where the visible history BEGINS. If it begins after the voice session was
 * born, whatever the voice agent was told at birth about the bot's chat is gone from it. Both times in ms, 0 = unknown.
 */
export function compactedSince(botHeadAt, voiceBornAt) {
  return Number.isFinite(botHeadAt) && Number.isFinite(voiceBornAt) && botHeadAt > 0 && voiceBornAt > 0 && botHeadAt > voiceBornAt
}

/**
 * Retire the voice profile's canonical chat so the next open creates a new one. Archiving is how hermes-agent retires a
 * canonical Bot Chat: the same write drops its `Bot Chat` title, the messages are kept, and the title is then free for a
 * new session. A rename is refused for the hidden canonical chat (`CanonicalTitleLocked`, hermes-agent
 * persistence/sqlite/conversation/_store/titles.py), which is why this no longer renames it aside.
 * `sessionId` is a live runtime id, or a stored id resolved in `profile`'s own database; `profile` is always sent so a
 * stored id can never resolve in the gateway's default profile (that would retire the owner's real Bot Chat).
 */
export async function retireVoiceChat({ client, sessionId, profile, revision }) {
  if (!sessionId || !profile) throw new Error('retiring a voice chat needs its session and its voice profile')
  if (revision !== undefined && (!Number.isSafeInteger(revision) || revision < 0)) throw new Error('the old voice chat could not be retired: invalid session revision')
  const result = revision === undefined
    ? await client.request('session.archive', { session_id: sessionId, profile, archived: true }, 30000)
    : await client.request('session.mutate', {
      session_id: sessionId,
      profile,
      request_id: randomUUID(),
      expected_revision: revision,
      operation: 'archive',
      payload: { archived: true },
    }, 30000)
  if (result?.archived !== true) throw new Error('the old voice chat could not be retired')
}

/**
 * `/voice-new`: the profile's current voice chat is retired, so EVERY client that opens the voice chat afterwards
 * (the desktop, the call hub) finds no canonical one and makes a new one. The gateway is the one marker both read.
 * Resolves `{ ok: true, reset: boolean }` (false: there was no voice chat yet) or `{ ok: false, reason }`.
 */
export async function resetVoiceChat({ client, profile }) {
  try {
    const list = await client.request('profiles.list', {}, 30000)
    const row = (Array.isArray(list?.profiles) ? list.profiles : []).find((p) => p?.name === profile)
    if (!row) return { ok: false, reason: `the voice agent profile "${profile}" does not exist on this gateway` }
    const canonical = row.canonical_session
    if (!canonical?.id || /^old-/i.test(String(canonical.title ?? canonical.root_title ?? ''))) return { ok: true, reset: false }
    const resumed = await client.request('session.resume', { session_id: canonical.id, profile, source: 'desktop', omit_messages: true }, 60000)
    await retireVoiceChat({ client, sessionId: resumed?.session_id, profile, revision: resumed?.revision })
    return { ok: true, reset: true }
  } catch (err) {
    return { ok: false, reason: err?.message ?? String(err) }
  }
}

const cut = (text, max) => (text.length > max ? `${text.slice(0, max)}…` : text)

const ACK_WORDS = new Set(['tamam', 'tamamdir', 'tesekkurler', 'tesekkur', 'sagol', 'evet', 'hayir', 'ok', 'okay', 'peki', 'hmm', 'anladim', 'thanks', 'thank', 'yes', 'no', 'sure', 'alright', 'bir', 'bi', 'dur'])

function foldWords(text) {
  return String(text ?? '')
    .toLowerCase()
    .replace(/[çğıöşü]/g, (c) => ({ ç: 'c', ğ: 'g', ı: 'i', ö: 'o', ş: 's', ü: 'u' })[c])
    .replace(/[^a-z0-9\s]/g, ' ')
    .split(/\s+/)
    .filter(Boolean)
}

/** A turn that is only "tamam", "bir saniye", "thanks": not worth carrying into a new call. */
function isAcknowledgement(text) {
  const words = foldWords(text)
  if (words.length === 0) return true
  return ACK_WORDS.has(words[0]) && (words.length <= 2 || (words.length <= 3 && text.length <= 24))
}

/** A row's words without the notes the app put in front of them (context blocks, interruption and transcript notes). */
function plainWords(text) {
  let t = stripContextBlocks(text)
  for (let i = 0; i < 4; i += 1) t = t.replace(/^\s*\[[^\]]*\]\s*/, '')
  return t.replace(/\s+/g, ' ').trim()
}

/**
 * The framing of a seed: an ENDED earlier call, background only. The person has started a new call,
 * so a greeting is answered as a greeting and old topics are not resumed on their own.
 */
export const SEED_HEADER =
  'Earlier call (it has ENDED; for reference only). The person has now started a NEW call: answer what they say now, and answer a greeting as a greeting. What was said then:'

/** Heads the background from the bot's text chat in the call-start context: ended activity, not news. */
export const TEXT_CHAT_HEADER = 'Text chat context (earlier activity, for context only; nothing here is happening now):'

/**
 * The last `n` real turns of a chat, one bounded line each. Tool rows, hand-back plumbing, notes,
 * context blocks and bare acknowledgements are left out, so nothing but content can dominate a new call.
 */
export function buildSeedLines(rows, n) {
  const turns = []
  for (const row of Array.isArray(rows) ? rows : []) {
    if (row?.role !== 'user' && row?.role !== 'assistant') continue
    const raw = stripContextBlocks(rowText(row)).trim()
    if (!raw || raw.startsWith('[your ')) continue
    const text = plainWords(raw)
    if (!text || INTERRUPT_MARKER.test(text) || isAcknowledgement(text)) continue
    turns.push(`- ${row.role === 'user' ? 'person' : 'you'}: ${cut(text, SEED_LINE_MAX)}`)
  }
  return n > 0 ? turns.slice(-n) : []
}

/**
 * The voice chat as a plain running transcript: what the person said and what the voice said, with
 * no tool rows, context blocks, notes, hand-back messages or silent turns. `{ id, speaker, text, final, at }`.
 */
export function flowRowsFromHistory(rows) {
  const out = []
  ;(Array.isArray(rows) ? rows : []).forEach((row, i) => {
    if (row?.role !== 'user' && row?.role !== 'assistant') return
    const raw = stripContextBlocks(rowText(row)).trim()
    if (!raw || raw.startsWith('[your ')) return
    const text = row.role === 'user' ? plainWords(raw) : stripVoiceStyleTags(speakableText(raw)).replace(/\s+/g, ' ').trim()
    if (!text || text.startsWith('[SILENT]')) return
    out.push({ id: `h${i}`, speaker: row.role === 'user' ? 'person' : 'voice', text, final: true, at: mapTranscriptRow(row, i).at || 0 })
  })
  return out.slice(-FLOW_MAX_ROWS)
}

/**
 * Only what the person really typed or said: a plain user row. Routine output, check-ins, skill
 * invocations, delegation batches, silent turns, notes, bot-to-bot messages and slash commands are
 * all injected as user rows by the harness and are NOT the person's words.
 */
export function isRealUserRow(row) {
  if (row?.role !== 'user' || typeof row.text !== 'string') return false
  if (row.displayKind && row.displayKind !== 'voice') return false
  const text = withoutDelegationSuffix(row.text).trim()
  return Boolean(text) && !/^[[/]/.test(text) && !/^Message\s+from\b/.test(text)
}

/** A routine's result posted into the Bot Chat (`cron_notice`, not a failure): system output, but bot content. */
function isRoutineResultRow(row) {
  return row?.displayKind === 'cron_notice' && row.displayMeta?.notification_category !== 'diagnostic'
}

/** The routine's name without its bot tag, one line, bounded (empty when the row names none). */
function routineName(row) {
  const name = String(row?.displayMeta?.cron_job_name ?? '').replace(/^\s*\[bot:[^\]]*\]\s*/i, '').replace(/\s+/g, ' ').trim()
  return name.length > 60 ? `${name.slice(0, 57).trimEnd()}...` : name
}

/**
 * What the bot wrote since `since` (ms) that the voice session never heard: a few bounded excerpts,
 * oldest dropped first when over the total cap. `skip` holds excerpts already relayed this run.
 */
export function buildDigestLines(botRows, since, skip = new Set()) {
  if (!Number.isFinite(since) || since <= 0) return []
  const fresh = (Array.isArray(botRows) ? botRows : [])
    .filter((r) => r?.role === 'assistant' && (!r.displayKind || isRoutineResultRow(r)) && typeof r.text === 'string' && r.text.trim() && !r.text.trim().startsWith('[SILENT]') && !INTERRUPT_MARKER.test(r.text) && Number(r.at) > since)
    .map((r) => ({ text: r.text.replace(/\s+/g, ' ').trim(), routine: isRoutineResultRow(r) ? routineName(r) : null }))
    .filter((e) => !skip.has(e.text.slice(0, 200)))
    .slice(-DIGEST_MAX_ROWS)
    .map((e) => (e.routine === null
      ? `While no call was open you also worked out: "${cut(e.text, DIGEST_LINE_MAX)}"`
      : `While no call was open a routine${e.routine ? ` (${e.routine})` : ''} posted into the chat: "${cut(e.text, DIGEST_LINE_MAX)}"`))
  while (fresh.length > 1 && fresh.join('').length > DIGEST_TOTAL_MAX) fresh.shift()
  return fresh
}

/** A delegated row's text without what the app appended (the context line and the audience note). */
function withoutDelegationSuffix(text) {
  return parseDelegatedText(text)?.request ?? String(text ?? '')
}

/** The last couple of things the person typed or asked in the bot's chat, so "that page" has a referent. */
export function buildRecentAskLines(botRows, n = 2) {
  return (Array.isArray(botRows) ? botRows : [])
    .filter(isRealUserRow)
    .map((r) => withoutDelegationSuffix(r.text).replace(/\s+/g, ' ').trim())
    .slice(-n)
    .map((t) => `In the text chat the person recently asked you: "${cut(t, 160)}"`)
}
