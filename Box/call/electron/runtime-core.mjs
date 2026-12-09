// runtime-core.mjs — pure, Electron-free protocol + mapping helpers.
//
// Everything here is importable by plain Node (`node --test`) so the offline
// fixture tests exercise the SAME code the Electron main process runs. No
// `electron` import, no keychain write, no log of secret values.

import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

/** The Keychain service of every serve token. `dev.supersaiyan` is the owner's reverse-DNS prefix. */
export const KEYCHAIN_SERVICE = 'dev.supersaiyan.hermesmac'
/** The pre-rename service name is not carried in this copy (the call hub never reads the Keychain). */
export const LEGACY_KEYCHAIN_SERVICE = ''
export const CANONICAL_PROFILE_KEY = 'hermesbot'
/** Stale keys/titles the primary Bot was listed under (`alan`) plus the legacy name (`hermes`). */
export const CANONICAL_PROFILE_ALIASES = ['alan', 'hermes']
export const CANONICAL_DISPLAY_NAME = 'Hermes Bot'

/**
 * The SEPARATOR for a Bot's composite identity `(gatewayId, id)`. Two gateways can each publish a
 * profile named `default`; selection, sessions, activity and tabs must therefore never key on the
 * profile name alone. This is THE stable key format — main, the renderer and the harness all build
 * it here so they cannot drift.
 */
export const BOT_KEY_SEP = '::'

/** Stable composite identity for a Bot: `gatewayId::profileId`. */
export function botKey(gatewayId, id) {
  const gw = String(gatewayId ?? '')
  const name = String(id ?? '')
  // An empty gateway (legacy fixture rows / offline tests) degrades to the bare profile name so the
  // key is still the same value the caller stored for selection; a real gateway always scopes it.
  return gw ? `${gw}${BOT_KEY_SEP}${name}` : name
}

/** Split a composite key back into `{ gatewayId, id }`. A bare key yields an empty gateway. */
export function splitBotKey(key) {
  const k = String(key ?? '')
  const i = k.indexOf(BOT_KEY_SEP)
  if (i < 0) return { gatewayId: '', id: k }
  return { gatewayId: k.slice(0, i), id: k.slice(i + BOT_KEY_SEP.length) }
}

/** Read a Keychain generic-password item. Returns null when absent. NEVER logs the value. */
export function readKeychainSecret(account, { service = KEYCHAIN_SERVICE, legacyService = LEGACY_KEYCHAIN_SERVICE, run = execFileSync } = {}) {
  const read = (from) => {
    try {
      // The timeout matters: a locked keychain after sleep can block `security` on a prompt, and
      // this call runs on the main thread, so an unbounded wait froze the whole app.
      const out = run('security', ['find-generic-password', '-s', from, '-a', account, '-w'], {
        timeout: 8000,
        encoding: 'utf8',
        stdio: ['ignore', 'pipe', 'ignore'],
      })
      const value = String(out).trim()
      return value.length > 0 ? value : null
    } catch {
      // intentional: an absent secret is a normal disconnected state
      return null
    }
  }
  // The new service first; the old one only for a token stored before the rename (never when the caller named its own service).
  return read(service) ?? (legacyService && legacyService !== service ? read(legacyService) : null)
}

/** Read the native Hermes desktop connections.json (read-only reference, no secrets). */
export function readNativeConnections(home = os.homedir()) {
  const out = { connectionId: null, connectionLabel: null, gatewayUrl: null, source: 'none' }
  try {
    const p = path.join(home, 'Library', 'Application Support', 'Hermes', 'connections.json')
    const cfg = JSON.parse(fs.readFileSync(p, 'utf8'))
    const id = cfg.lastUsed ?? cfg.primary
    const conn = (cfg.connections ?? []).find((c) => c.id === id) ?? (cfg.connections ?? [])[0]
    if (conn) {
      out.connectionId = conn.id ?? null
      out.connectionLabel = conn.label ?? null
      out.gatewayUrl = conn.kind === 'remote' ? conn.url ?? null : null
      out.source = 'connections.json'
    }
  } catch {
    // intentional: no persisted config means disconnected
  }
  return out
}

/** `ws://host/api/ws?token=…` derived from the http serve base (mirrors the Swift client). */
export function wsUrlFor(baseURL, token) {
  const u = new URL(baseURL)
  u.protocol = u.protocol === 'https:' ? 'wss:' : 'ws:'
  u.pathname = '/api/ws'
  u.search = token ? `?token=${encodeURIComponent(token)}` : ''
  return u.toString()
}

/** Strip credential-bearing query strings from a URL before it is displayed. */
export function scrubUrl(url) {
  try {
    const u = new URL(url)
    for (const k of [...u.searchParams.keys()]) {
      if (/token|key|secret|password|otp|code/i.test(k)) u.searchParams.set(k, '***')
    }
    return u.toString()
  } catch {
    // intentional: an unparseable URL is returned unchanged (display only)
    return url
  }
}

/** The visible name for one profile. Canonical `hermesbot` (and stale `alan`/`hermes`) is ALWAYS "Hermes Bot". */
export function displayNameFor(name, title, fallback) {
  if (isCanonicalKey(name)) return CANONICAL_DISPLAY_NAME
  const t = (title ?? '').trim()
  if (t) return isAliasedTitle(t) ? CANONICAL_DISPLAY_NAME : t
  const d = (fallback ?? '').trim()
  if (d) return isAliasedTitle(d) ? CANONICAL_DISPLAY_NAME : d
  return isAliasedTitle(name) ? CANONICAL_DISPLAY_NAME : name
}

/** True for the canonical routing key OR an accepted stale alias — both are the primary Bot. */
export function isCanonicalKey(name) {
  return isAliasedTitle(name)
}

export function isAliasedTitle(value) {
  const v = (value ?? '').trim().toLowerCase()
  return v === CANONICAL_PROFILE_KEY || CANONICAL_PROFILE_ALIASES.includes(v)
}

/**
 * The display-only description for a Bot, or null.
 *
 * This NEVER returns the raw gateway `profile.description`: that field carries the profile's
 * persona/app-chrome prose (e.g. "…'s way companion…") which is not UI copy and must not be
 * rendered in the rail. Only curated `ui_meta['hermes-bots'].description` — the same metadata the
 * native app uses for chrome — is surfaced, bounded. The canonical Bot never gets one, so its rail
 * row falls through to its own real last-activity text instead of a persona tagline.
 */
export function displayDescriptionFor(name, botMeta, rawDescription) {
  void rawDescription // deliberately dropped: persona prose is never app chrome
  if (isCanonicalKey(name)) return null
  const curated = typeof botMeta?.description === 'string' ? botMeta.description.trim() : ''
  return curated ? curated.slice(0, 160) : null
}

function sessionRef(raw) {
  if (!raw || typeof raw !== 'object') return null
  const id = raw.id ?? raw.resolved_id
  if (!id) return null
  return {
    id: String(id),
    title: raw.title ?? null,
    preview: raw.preview ?? null,
    lastActive: typeof raw.last_active === 'number' ? raw.last_active : null,
    messageCount: typeof raw.message_count === 'number' ? raw.message_count : null,
  }
}

/**
 * Map one `profiles.list` / `GET /api/profiles` row to the stable BotDto.
 *
 * `gatewayId` is REQUIRED for a real gateway roster: a Bot's identity is the `(gatewayId, id)`
 * pair, never the profile name alone. It defaults to `''` only so offline fixtures keep working.
 */
export function mapProfileToBot(p, gatewayId = '') {
  const name = p?.name ?? ''
  const botMeta = p?.ui_meta?.['hermes-bots']
  // Name precedence (S03 R7): canonical alias, then a NON-EMPTY gateway bot_title, then the local
  // rename (ui_meta title), then display_name, then the profile id (see displayNameFor).
  const gatewayTitle = typeof p?.bot_title === 'string' && p.bot_title.trim() ? p.bot_title : null
  const title = gatewayTitle ?? botMeta?.title
  return {
    id: name,
    gatewayId: String(gatewayId ?? ''),
    displayName: displayNameFor(name, title, p?.display_name),
    subtitle: isCanonicalKey(name) ? null : name,
    description: displayDescriptionFor(name, botMeta, p?.description),
    model: p?.model ?? null,
    provider: p?.provider ?? null,
    isCanonical: isCanonicalKey(name),
    isDefault: p?.is_default === true,
    hasAvatar: p?.has_avatar === true,
    color: typeof botMeta?.color === 'string' ? botMeta.color : null,
    lastSession: sessionRef(p?.last_session),
    canonicalSession: sessionRef(p?.canonical_session),
  }
}

/** Deterministic roster order: canonical first, then display name, then gateway/profile for ties. */
export function sortBots(bots) {
  return [...bots].sort((a, b) => {
    if (a.isCanonical !== b.isCanonical) return a.isCanonical ? -1 : 1
    const an = a.displayName.toLowerCase()
    const bn = b.displayName.toLowerCase()
    if (an !== bn) return an < bn ? -1 : 1
    const ag = String(a.gatewayId ?? '')
    const bg = String(b.gatewayId ?? '')
    if (ag !== bg) return ag < bg ? -1 : 1
    return a.id < b.id ? -1 : a.id > b.id ? 1 : 0
  })
}

/**
 * Which profile rows are bots (rule shared with the iPhone app through ios/.../Fixtures/roster-bot-rule.json).
 * A profile is a bot when it HAS A NAME: a non-empty `bot_title`, or a non-empty title in `ui_meta['hermes-bots']`;
 * the canonical profile always is one. A profile that only carries avatar settings (a shape, a colour, no title) is a
 * worker, not a bot: it must not appear on one client and not on the other.
 */
export function isBotProfile(p) {
  const text = (value) => (typeof value === 'string' ? value.trim() : '')
  return Boolean(text(p?.bot_title) || text(p?.ui_meta?.['hermes-bots']?.title) || isCanonicalKey(p?.name))
}

/**
 * Extract BotDto[] from either a `profiles.list` result or a REST `{profiles:[]}` body.
 * `gatewayId` scopes every row so the same profile name on two gateways stays distinct.
 */
export function botsFromProfilesPayload(payload, gatewayId = '') {
  const list = Array.isArray(payload?.profiles) ? payload.profiles : []
  const bots = list.filter(isBotProfile).map((p) => mapProfileToBot(p, gatewayId))
  return sortBots(bots)
}

/** Fetch the roster over the serve REST door (same process as the ws door). */
export async function fetchRoster(baseURL, token, { fetchImpl = fetch, gatewayId = '' } = {}) {
  const url = new URL('/api/profiles', baseURL).toString()
  const res = await fetchImpl(url, {
    headers: token ? { 'X-Hermes-Session-Token': token } : {},
    signal: AbortSignal.timeout(12000),
  })
  if (!res.ok) throw new Error(`roster HTTP ${res.status}`)
  const body = await res.json()
  return botsFromProfilesPayload(body, gatewayId)
}

/**
 * Merge per-gateway roster results into ONE union roster. A gateway that is down contributes no
 * bots (its reason is surfaced per-gateway by the caller) and NEVER blanks another gateway's list.
 */
export function mergeRoster(results) {
  const bots = []
  for (const r of Array.isArray(results) ? results : []) {
    if (r && Array.isArray(r.bots)) bots.push(...r.bots)
  }
  return sortBots(bots)
}

/**
 * Redact credentials and host paths from a `display.status`/`display.lease` snapshot before it is
 * surfaced anywhere. The snapshot carries `profile_key` (a home path), `socket`, `display` and
 * possibly an `install_command`; none of that is UI copy. `profile` (the routing key) is kept
 * because main still needs it to scope the frame; the renderer never shows it.
 */
export function scrubDisplayStatus(raw) {
  if (!raw || typeof raw !== 'object') return {}
  const out = {}
  for (const [key, value] of Object.entries(raw)) {
    if (/token|secret|password|passwd|otp|api[-_]?key|viewer[_-]?id/i.test(key)) {
      out[key] = '***'
      continue
    }
    if (/profile_key|install_command|(^|_)(socket|path|dir|directory|home|root|cwd)$/i.test(key)) {
      out[key] = '<redacted>'
      continue
    }
    if (typeof value === 'string') {
      out[key] = value.replace(
        /(?:[A-Za-z]:\\[^\s"']+|\/(?:Users|home|tmp|var|opt|etc|private|root|run)\/[^\s"',}\]]+)/g,
        '<path>',
      )
      continue
    }
    out[key] = value
  }
  return out
}

/**
 * Normalize a `session.control.read` result / `session.control.update` payload into the stable,
 * frontend-safe snapshot shape. Source of truth: `tui_gateway/methods_session_control.py`
 * (`_snapshot_control`) and `tui_gateway/contracts/config_free_tier_control.py`
 * (`SessionControlSnapshot`). `revision` is the gateway's own hash of the visible state (``""``
 * when the session has no goal/loop/heartbeat) — clients must dedupe on it, never re-derive it.
 *
 * Returns null when the frame carries no control object at all (a malformed/partial update), so a
 * caller can never mistake "no snapshot" for "empty snapshot".
 */
export function normalizeSessionControl(raw) {
  if (!raw || typeof raw !== 'object') return null
  const goal = raw.goal && typeof raw.goal === 'object' ? raw.goal : null
  const loop = raw.loop && typeof raw.loop === 'object' ? raw.loop : null
  const heartbeat = raw.heartbeat && typeof raw.heartbeat === 'object' ? raw.heartbeat : null
  return {
    goal,
    loop,
    heartbeat,
    revision: typeof raw.revision === 'string' ? raw.revision : '',
    updatedAt: typeof raw.updated_at === 'number' ? raw.updated_at : 0,
  }
}

/**
 * Whether a normalized control snapshot carries any visible automation state (goal / loop /
 * heartbeat). An empty snapshot (revision ``""``, all three null) is a real, honest "nothing set"
 * read that must never be surfaced as a notification row.
 */
export function sessionControlHasState(control) {
  return Boolean(control && (control.goal || control.loop || control.heartbeat))
}

/** Map a decoded gateway `event` notification (params) to a RuntimeEvent, or null. */
export function mapGatewayEvent(params) {
  if (!params || typeof params !== 'object') return null
  const type = params.type
  const sessionId = params.session_id ?? ''
  const payload = params.payload ?? {}
  switch (type) {
    case 'preview.open': {
      const url = payload.url
      if (typeof url !== 'string') return null
      return { kind: 'preview.open', sessionId, url, label: typeof payload.label === 'string' ? payload.label : '' }
    }
    case 'preview.close':
      return { kind: 'preview.close', sessionId, url: typeof payload.url === 'string' ? payload.url : '' }
    case 'message.delta':
      return { kind: 'message.delta', sessionId, payload }
    case 'message.complete':
      return { kind: 'message.complete', sessionId, payload }
    case 'message.notice':
      // A notification row (a routine's output) was written into the Bot Chat WITHOUT a turn.
      return { kind: 'message.notice', sessionId, payload }
    case 'message.start':
      // A turn began streaming (gateway `message.start`, no payload). This — not `status.update` —
      // is the honest turn-start signal: it fires for a submitted turn AND an autonomous/background
      // turn, and never for a transient status line that arrives outside a turn.
      return { kind: 'message.start', sessionId }
    case 'status.update':
      return { kind: 'status', sessionId, payload }
    case 'display.status':
      // A global frame: this profile's screen started or stopped. Paths/routing key are scrubbed.
      return { kind: 'display.status', sessionId, status: scrubDisplayStatus(payload) }
    case 'display.lease':
      return { kind: 'display.lease', sessionId, lease: scrubDisplayStatus(payload.lease ?? {}) }
    case 'session.control.update':
      // A persisted goal / loop / heartbeat change for the OWNING session (gateway doc: "Persisted
      // goal / loop / heartbeat state changed."). Typed, never a raw JSON dump; main dedupes on the
      // gateway's own `revision` so a polling/refresh burst cannot repeat the notice.
      return { kind: 'session.control', sessionId, control: normalizeSessionControl(payload.control) }
    default:
      return { kind: 'other', sessionId, name: type, payload }
  }
}

/**
 * Map a raw gateway `event` notification into a typed activity frame
 * (`{ sessionId, name, payload, seq, at }`) for the activity lane's parser.
 *
 * The activity feature consumes structured NAMES + payload fields and never scans assistant/user
 * text, so this only forwards the wire name and its structured payload. `seq` is the core's
 * monotonic stream order (assigned in main), which the feed uses for chronological placement.
 */
export function mapActivityFrame(params, seq, at = Date.now()) {
  if (!params || typeof params !== 'object') return null
  const name = typeof params.type === 'string' ? params.type : ''
  if (!name) return null
  return {
    sessionId: typeof params.session_id === 'string' ? params.session_id : '',
    name,
    payload: params.payload ?? {},
    seq: typeof seq === 'number' ? seq : null,
    at: typeof at === 'number' ? at : null,
  }
}

/** Stable message identity from a transcript row (never an array index). */
export function messageIdFor(row, fallbackSeq) {
  if (typeof row?.row_id === 'number') return `r:${row.row_id}`
  if (typeof row?.seq === 'number') return `s:${row.seq}`
  return `s:${fallbackSeq}`
}

/** A row's wall-clock time in ms from whichever field the gateway used (0 when it carries none). */
function rowAtMs(row) {
  const raw = row?.created_at ?? row?.timestamp ?? row?.time ?? row?.at ?? row?.started_at
  const n = Number(raw)
  if (!Number.isFinite(n) || n <= 0) return 0
  // A session row's time is unix SECONDS (float); a large value is already ms.
  return n >= 1e11 ? Math.round(n) : Math.round(n * 1000)
}

/** Map one gateway transcript row (`session.history`/`session.resume` messages[]) to MessageDto. */
export function mapTranscriptRow(row, seq) {
  const role = ['user', 'assistant', 'tool', 'system', 'status'].includes(row?.role) ? row.role : 'assistant'
  const text = typeof row?.text === 'string' ? row.text : typeof row?.content === 'string' ? row.content : ''
  return {
    id: messageIdFor(row, seq),
    role,
    text,
    toolName: typeof row?.name === 'string' ? row.name : null,
    displayKind: typeof row?.display_kind === 'string' ? row.display_kind : null,
    rowId: typeof row?.row_id === 'number' ? row.row_id : null,
    canonicalId: typeof row?.message_id === 'string' ? row.message_id : null,
    streaming: false,
    // The row's own time when the gateway delivered one; 0 means none. Never invented.
    at: rowAtMs(row),
    // The few bounded facts a notification row carries (which routine, ok or a failure).
    displayMeta: noticeMeta(row?.display_metadata),
  }
}

// `source` is `cron` for a routine and `companion` for a line the Companion posted (the bot speaking).
const NOTICE_META_KEYS = ['cron_job_name', 'cron_job_id', 'cron_run_id', 'notification_category', 'source']

const CHECKIN_MARKER = /^\s*\[Proactive check-in\]/i
const SILENCE = new Set(['[SILENT]', 'NO_REPLY'])

/** A Companion line: a no-turn notice row the box Companion posted, drawn as the bot speaking. */
export function isCompanionNotice(m) {
  return m?.displayKind === 'cron_notice' && m?.displayMeta?.source === 'companion'
}

/**
 * The bot spoke on its own: rows of `next` that were not in `prev` and are either the reply to a
 * `[Proactive check-in]` turn or a Companion line. The first load of a chat (`prev` empty) is history,
 * never news. Used for the desktop notification; pure so it is tested without Electron.
 */
export function newProactiveMessages(prev, next) {
  if (!Array.isArray(prev) || prev.length === 0 || !Array.isArray(next)) return []
  const seen = new Set(prev.map((m) => m?.id))
  const out = []
  let afterCheckin = false
  for (const m of next) {
    if (m?.role === 'user') {
      afterCheckin = CHECKIN_MARKER.test(m.text ?? '')
      continue
    }
    const text = typeof m?.text === 'string' ? m.text.trim() : ''
    const reply = afterCheckin && m?.role === 'assistant' && !m.displayKind && text && !SILENCE.has(text)
    if ((reply || isCompanionNotice(m)) && !seen.has(m.id)) out.push(m)
  }
  return out
}

/** One calm notification line: whitespace collapsed, cut on a word boundary with one ASCII ellipsis. */
export function notificationBody(text, limit = 140) {
  const clean = String(text ?? '').split(/\s+/).filter(Boolean).join(' ')
  if (clean.length <= limit) return clean
  const cut = clean.slice(0, limit)
  const space = cut.lastIndexOf(' ')
  return `${space > 0 ? cut.slice(0, space) : cut}...`
}

/** Only the known string fields of a row's `display_metadata`, bounded; `null` when there are none. */
function noticeMeta(meta) {
  if (!meta || typeof meta !== 'object') return null
  const out = {}
  for (const key of NOTICE_META_KEYS) {
    const v = meta[key]
    if (typeof v === 'string' && v.trim()) out[key] = v.slice(0, 200)
  }
  return Object.keys(out).length ? out : null
}

export function mapTranscript(rows) {
  const arr = Array.isArray(rows) ? rows : []
  return arr
    .filter((r) => r?.display_kind !== 'hidden')
    .map((r, i) => mapTranscriptRow(r, i))
}

/** `display_metadata` as stored: an object, or the JSON text of one; anything else is none. */
function storedDisplayMeta(raw) {
  if (raw && typeof raw === 'object') return raw
  if (typeof raw !== 'string' || !raw.trim()) return null
  try {
    const parsed = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? parsed : null
  } catch {
    // intentional: an unreadable metadata blob only means the row carries no notice facts
    return null
  }
}

/**
 * The stored transcript from the gateway REST door (`GET /api/sessions/<id>/messages`, raw
 * state.db rows) as MessageDto rows: the read-only copy the chat shows while `session.resume` is
 * still pending or has failed. Only what a person reads survives (user and assistant text, notice
 * rows); tool rows, hidden rows and tool-call-only assistant rows are dropped, because the live
 * `session.history` re-read replaces this copy as soon as the attach lands. Row ids are the durable
 * `r:<row id>`, the same ids that re-read uses, so the swap does not jump.
 */
export function mapStoredMessages(payload) {
  const list = Array.isArray(payload?.messages) ? payload.messages : []
  const rows = []
  for (const m of list) {
    if (m?.display_kind === 'hidden') continue
    if (m?.role !== 'user' && m?.role !== 'assistant') continue
    const text = typeof m?.content === 'string' ? m.content : ''
    if (!text.trim()) continue
    rows.push(
      mapTranscriptRow(
        {
          role: m.role,
          content: text,
          display_kind: typeof m.display_kind === 'string' ? m.display_kind : undefined,
          row_id: typeof m.id === 'number' ? m.id : undefined,
          timestamp: m.timestamp,
          display_metadata: storedDisplayMeta(m.display_metadata),
        },
        rows.length,
      ),
    )
  }
  return rows
}

// --- paged Bot Chat history (the official desktop's contract: session.resume omit_messages + REST pages) -------

/** Raw stored rows one page asks for. Tool and hidden rows count, so a page shows fewer messages. The gateway caps a page at 500. */
export const HISTORY_PAGE_ROWS = 200
export const HISTORY_MAX_ROWS = 500

/**
 * `offset` counts raw rows back from the newest (`order=latest`); a page itself comes back in chronological order.
 * `include_compacted` is what makes the chat reach back past a compaction: without it the transcript silently ends at the
 * compaction boundary (this Bot Chat: 114 rows instead of about 3300). The official desktop asks for it on every page.
 */
export function storedPageParams(profile, offset = 0, limit = HISTORY_PAGE_ROWS) {
  return {
    profile: String(profile ?? ''),
    limit: String(Math.min(HISTORY_MAX_ROWS, Math.max(1, Math.floor(limit) || HISTORY_PAGE_ROWS))),
    offset: String(Math.max(0, Math.floor(offset) || 0)),
    order: 'latest',
    include_compacted: 'true',
  }
}

/**
 * A gateway built before the `order` parameter silently drops it and serves the OLDEST page while still answering with a
 * `pagination` object (FastAPI ignores unknown query params). Only a page that echoes `order: 'latest'` may be adopted.
 */
export function echoesLatestOrder(payload) {
  return payload?.pagination?.order === 'latest'
}

/** A re-read covers as many raw rows as the viewer has loaded (one page at least, the gateway cap at most). */
export function rereadLimit(loadedRows) {
  return Math.min(HISTORY_MAX_ROWS, Math.max(HISTORY_PAGE_ROWS, Math.floor(loadedRows) || 0))
}

/** `older` goes in front of `current`; a row already shown (same id) is kept once, as it is in `current`. */
export function prependOlderRows(current, older) {
  const now = Array.isArray(current) ? current : []
  const seen = new Set(now.map((m) => m?.id))
  const fresh = (Array.isArray(older) ? older : []).filter((m) => !seen.has(m?.id))
  return fresh.length ? [...fresh, ...now] : now
}

/** The id of the last row and nothing else, so pages of different sizes still compare equal. Null when there are no rows. */
export function lastRowSignature(rows) {
  const arr = Array.isArray(rows) ? rows : []
  if (!arr.length) return null
  return String(arr[arr.length - 1]?.id ?? '')
}

// --- server→client preview request answering (pure frame shaping) -----------

export const NOT_SHOWN_CODE = 4404

/** Build the `preview.read` ValueResult JSON string the tool documents. */
export function buildReadValue({ kind = 'dom', url = '', title = '', text = '', start = 0, count = 4000, total }) {
  const t = String(text ?? '')
  const begin = Math.max(0, Math.min(Number.isFinite(start) ? start : 0, t.length))
  const take = Math.max(0, Number.isFinite(count) ? count : 4000)
  const slice = t.slice(begin, begin + take)
  const totalChars = Number.isFinite(total) ? total : t.length
  return JSON.stringify({
    kind,
    url,
    title,
    text: slice,
    start: begin,
    end: begin + slice.length,
    total_chars: totalChars,
  })
}

/** Parse `preview.act` params into a bounded action request (fail-closed on unknown). */
export function parsePreviewAct(params) {
  const p = params ?? {}
  const action = String(p.action ?? '').trim().toLowerCase()
  const allowed = ['elements', 'click', 'hover', 'type', 'scroll', 'press', 'strobe', 'back', 'forward', 'reload']
  if (!allowed.includes(action)) return { ok: false, reason: `unsupported preview.act action: ${action || '(none)'}` }
  return {
    ok: true,
    action,
    ref: p.ref ?? null,
    selector: p.selector ?? null,
    text: typeof p.text === 'string' ? p.text : null,
    key: p.key ?? null,
    submit: p.submit === true,
    full: p.full === true,
    to: p.to ?? null,
    amount: typeof p.amount === 'number' ? p.amount : null,
    max: typeof p.max === 'number' ? p.max : null,
    allowShortcut: p.allow_shortcut === true,
  }
}

/** The 'elements' inventory DOM script (read-only; bounded). */
export const ELEMENTS_SCRIPT = `(() => {
  const sel = 'a,button,input,textarea,select,[role=button]'
  const nodes = Array.from(document.querySelectorAll(sel)).slice(0, 300)
  const items = nodes.map((el, i) => ({
    ref: 'e' + (i + 1),
    tag: el.tagName.toLowerCase(),
    text: (el.innerText || el.value || el.getAttribute('aria-label') || '').slice(0, 120).trim(),
    selector: el.id ? '#' + el.id : (el.name ? el.tagName.toLowerCase() + '[name="' + el.name + '"]' : null),
    disabled: el.disabled === true,
  }))
  return JSON.stringify({ url: location.href, title: document.title, elements: items })
})()`

/** Map a preview.act action to an executeJavaScript expression (same DOM). */
export function actScript(action) {
  switch (action.action) {
    case 'back':
      return 'history.back(); "ok"'
    case 'forward':
      return 'history.forward(); "ok"'
    case 'reload':
      return 'location.reload(); "ok"'
    case 'scroll':
      return `(() => { ${action.to === 'top' ? 'window.scrollTo(0,0)' : action.to === 'bottom' ? 'window.scrollTo(0,document.body.scrollHeight)' : `window.scrollBy(0, ${Number(action.amount) || 0})`}; return 'ok' })()`
    case 'elements':
      return ELEMENTS_SCRIPT
    case 'type': {
      const sel = action.selector ? `document.querySelector(${JSON.stringify(action.selector)})` : null
      const refExpr = sel ?? `document.querySelectorAll('a,button,input,textarea,select,[role=button]')[${refIndex(action.ref)}]`
      return `(() => { const el = ${refExpr}; if (!el) return JSON.stringify({ok:false,error:'no target'}); el.focus(); el.value = ${JSON.stringify(action.text ?? '')}; el.dispatchEvent(new Event('input',{bubbles:true})); ${action.submit ? "if(el.form) el.form.requestSubmit ? el.form.requestSubmit() : el.form.submit();" : ''} return JSON.stringify({ok:true,value:el.value}) })()`
    }
    case 'click': {
      const refExpr = action.selector ? `document.querySelector(${JSON.stringify(action.selector)})` : `document.querySelectorAll('a,button,input,textarea,select,[role=button]')[${refIndex(action.ref)}]`
      return `(() => { const el = ${refExpr}; if (!el) return JSON.stringify({ok:false,error:'no target'}); el.click(); return JSON.stringify({ok:true,clicked:(el.innerText||el.tagName||'').slice(0,60)}) })()`
    }
    case 'press': {
      return `(() => { const el = document.activeElement || document.body; const k=${JSON.stringify(action.key ?? 'Enter')}; el.dispatchEvent(new KeyboardEvent('keydown',{key:k,bubbles:true})); el.dispatchEvent(new KeyboardEvent('keyup',{key:k,bubbles:true})); return JSON.stringify({ok:true,key:k}) })()`
    }
    case 'hover':
      return `(() => { return JSON.stringify({ok:true,note:'hover is a no-op in the DOM bridge'}) })()`
    case 'strobe':
      return `(() => { return JSON.stringify({ok:true,note:'strobe is a no-op in the DOM bridge'}) })()`
    default:
      return null
  }
}

/** ref ids look like `e12`; convert to a 0-based index into the fixed selector list. */
export function refIndex(ref) {
  const m = /(\d+)/.exec(String(ref ?? ''))
  return m ? Math.max(0, Number(m[1]) - 1) : 0
}

// --- per-gateway reconnect supervision (pure; no sockets, no Electron) -------

/**
 * Exponential backoff delay for reconnect attempt `attempt` (0-based): 1 s, 2 s, 4 s, 8 s, 16 s,
 * 30 s, 30 s … Clamped so a long outage never sleeps longer than `maxMs`.
 */
export function backoffDelayMs(attempt, { baseMs = 1000, maxMs = 30000 } = {}) {
  const i = Math.max(0, Math.floor(Number.isFinite(attempt) ? attempt : 0))
  return Math.min(maxMs, baseMs * Math.pow(2, i))
}

/**
 * True for a transport/IPC failure that means the gateway link (not the request) is the problem.
 * Accepts an Error or a bare message. Kept in core so main and the renderer classify identically.
 */
export function isGatewayTransportError(error) {
  const message = error instanceof Error ? error.message : String(error ?? '')
  return /Error invoking remote method|gateway not attached|gateway not connected|not connected|websocket|econnrefused|econnreset|failed to fetch|network error|link (?:closed|error)|socket (?:closed|error|not)/i.test(
    message,
  )
}

/**
 * The configured gateways that still need a connect attempt: every one that is not already `live`,
 * or ALL of them when `force` is set. Pure decision so the explicit-connect path is testable without
 * an Electron process. `modeById` is a Map or a plain `{ id: mode }` record.
 */
export function pendingGatewayIds(configuredIds, modeById, { force = false } = {}) {
  const ids = Array.isArray(configuredIds) ? configuredIds.map(String) : []
  const modeOf = (id) => (modeById instanceof Map ? modeById.get(id) : modeById?.[id])
  return ids.filter((id) => force || modeOf(id) !== 'live')
}

/**
 * Per-gateway reconnect supervisor. `connect(key)` performs ONE real connect attempt and resolves
 * `true` only when that gateway is now live. On failure the supervisor retries the SAME gateway with
 * exponential backoff (1 s, 2 s, 4 s … max 30 s) — independently per key, so one gateway dropping
 * never touches another. Timers are injectable so the scheduler is unit-testable with no real waits.
 *
 * States reported through `onState(key, state, detail)`:
 *   - `'reconnecting'` — a connect attempt is in flight;
 *   - `'offline'` — the attempt failed and a retry is scheduled (`detail.delay` ms);
 *   - `'live'` — a connect attempt succeeded.
 */
export function createGatewayReconnector({
  connect,
  onState = () => {},
  baseMs = 1000,
  maxMs = 30000,
  maxAttempts = Infinity,
  attemptTimeoutMs = 60000,
  onAttemptTimeout = () => {},
  log = null,
  now = Date.now,
  timers = {},
} = {}) {
  if (typeof connect !== 'function') throw new Error('createGatewayReconnector requires a connect(key) function')
  const setT = timers.setTimeout ?? setTimeout
  const clearT = timers.clearTimeout ?? clearTimeout
  const entries = new Map()
  const note = (message, payload) => {
    try {
      log?.info?.('gateway', message, payload)
    } catch {
      // intentional: logging must never break supervision
    }
  }

  const entry = (key) => {
    let e = entries.get(key)
    if (!e) {
      e = { key, attempt: 0, timer: null, state: 'idle', connecting: false, lastReason: null, generation: 0, startedAt: 0 }
      entries.set(key, e)
    }
    return e
  }
  const cancelTimer = (e) => {
    if (e.timer !== null) {
      clearT(e.timer)
      e.timer = null
    }
  }

  /** Run ONE connect attempt under a hard timeout; resolves 'ok' | 'failed' | 'timeout' | 'stale'. */
  function runAttempt(e) {
    const generation = e.generation
    return new Promise((resolve) => {
      let settled = false
      let watchTimer = null
      const finish = (outcome) => {
        if (settled) return
        settled = true
        if (watchTimer !== null) clearT(watchTimer)
        resolve(e.generation === generation ? outcome : 'stale')
      }
      if (attemptTimeoutMs > 0) {
        watchTimer = setT(() => {
          watchTimer = null
          if (settled) return
          note('reconnect attempt timed out', { gateway: e.key, attempt: e.attempt, timeoutMs: attemptTimeoutMs })
          try {
            onAttemptTimeout(e.key)
          } catch {
            // intentional: a failing cleanup hook must not block the retry
          }
          finish('timeout')
        }, attemptTimeoutMs)
      }
      Promise.resolve()
        .then(() => connect(e.key))
        .then(
          (res) => finish(res === true ? 'ok' : 'failed'),
          (err) => {
            note('reconnect attempt threw', { gateway: e.key, error: err?.message ?? String(err) })
            finish('failed')
          },
        )
    })
  }

  async function tryConnect(key) {
    const e = entry(key)
    if (e.connecting) return e.state === 'live'
    e.connecting = true
    e.startedAt = now()
    e.state = 'reconnecting'
    const generation = ++e.generation
    note('reconnect attempt started', { gateway: key, attempt: e.attempt })
    onState(key, 'reconnecting', { attempt: e.attempt })
    const outcome = await runAttempt(e)
    if (outcome === 'stale' || e.generation !== generation) return false
    e.connecting = false
    if (outcome === 'ok') {
      cancelTimer(e)
      e.attempt = 0
      e.state = 'live'
      note('reconnect attempt succeeded', { gateway: key })
      onState(key, 'live', { attempt: 0 })
      return true
    }
    e.attempt += 1
    e.state = 'offline'
    if (e.attempt >= maxAttempts) {
      note('reconnect gave up', { gateway: key, attempt: e.attempt })
      onState(key, 'offline', { attempt: e.attempt, exhausted: true })
      return false
    }
    const delay = backoffDelayMs(e.attempt - 1, { baseMs, maxMs })
    note('reconnect attempt failed, retry scheduled', { gateway: key, attempt: e.attempt, outcome, delayMs: delay })
    onState(key, 'offline', { attempt: e.attempt, delay })
    cancelTimer(e)
    e.timer = setT(() => {
      e.timer = null
      void tryConnect(key)
    }, delay)
    return false
  }

  /** Abandon whatever is in flight or scheduled for `key` so a fresh attempt can start now. */
  function release(e) {
    cancelTimer(e)
    if (e.connecting) {
      e.generation += 1
      e.connecting = false
    }
  }

  return {
    /** A gateway transport dropped (or an explicit connect failed): schedule a backed-off retry. */
    drop(key, reason = null) {
      const e = entry(key)
      e.lastReason = reason
      // A retry is already in flight or scheduled — never disturb its backoff (an onState 'error'
      // fired from inside the in-flight connect attempt must not reset the growing delay).
      if (e.connecting || e.timer !== null) return
      e.attempt = 0
      void tryConnect(key)
    },
    /** Explicit connect for ONE gateway: abandon any in-flight/pending attempt, retry from zero now. */
    connectNow(key, reason = 'explicit') {
      const e = entry(key)
      note('reconnect forced', { gateway: key, reason, wasConnecting: e.connecting })
      release(e)
      e.attempt = 0
      return tryConnect(key)
    },
    /**
     * Safety net, called on a slow interval and after wake: a gateway that is not live and has
     * neither an attempt in flight nor a retry scheduled has lost its schedule, and an attempt in
     * flight for longer than `1.5 x attemptTimeoutMs` has lost its timeout. Both get a fresh attempt.
     */
    watchdog() {
      let restarted = 0
      for (const e of entries.values()) {
        if (e.state === 'live' || e.state === 'idle') continue
        if (e.state === 'offline' && e.attempt >= maxAttempts) continue
        const stuck = e.connecting && attemptTimeoutMs > 0 && now() - e.startedAt > attemptTimeoutMs * 1.5
        const orphaned = !e.connecting && e.timer === null
        if (!stuck && !orphaned) continue
        note('reconnect watchdog restarting', { gateway: e.key, state: e.state, stuck, orphaned })
        release(e)
        e.attempt = 0
        void tryConnect(e.key)
        restarted += 1
      }
      return restarted
    },
    /** The gateway reached live by another path; clear any pending retry. */
    online(key) {
      const e = entry(key)
      cancelTimer(e)
      e.attempt = 0
      e.state = 'live'
    },
    cancel(key) {
      const e = entry(key)
      cancelTimer(e)
      e.state = 'idle'
    },
    cancelAll() {
      for (const e of entries.values()) cancelTimer(e)
    },
    stateOf(key) {
      return entry(key).state
    },
    attemptOf(key) {
      return entry(key).attempt
    },
    /** Number of gateways with an in-flight attempt or a scheduled retry (diagnostics/tests). */
    get pending() {
      let n = 0
      for (const e of entries.values()) if (e.connecting || e.timer !== null) n += 1
      return n
    },
  }
}

/**
 * After the Mac woke, unlocked, or the network came back: make every gateway prove it is alive.
 * A gateway that is not live is retried from zero immediately (backoff reset). A gateway that still
 * claims `live` is pinged with a short deadline; a failed or hung ping means the socket died while
 * asleep (the heartbeat has not noticed yet) and forces a fresh connect. Never throws.
 */
export async function recoverGateways({ ids, modeOf, ping, reconnector, log = null, reason = 'resume', pingTimeoutMs = 5000, timers = {} }) {
  const setT = timers.setTimeout ?? setTimeout
  const clearT = timers.clearTimeout ?? clearTimeout
  const note = (message, payload) => {
    try {
      log?.info?.('gateway', message, payload)
    } catch {
      // intentional: logging must never break recovery
    }
  }
  note('gateway recovery started', { reason, gateways: ids })
  const results = await Promise.all(
    ids.map(async (id) => {
      if (modeOf(id) !== 'live') {
        void reconnector.connectNow(id, reason)
        return { id, action: 'reconnect' }
      }
      let timer
      const alive = await Promise.race([
        Promise.resolve()
          .then(() => ping(id))
          .then(
            () => true,
            () => false,
          ),
        new Promise((resolve) => {
          timer = setT(() => resolve(false), pingTimeoutMs)
        }),
      ])
      if (timer !== undefined) clearT(timer)
      if (alive) {
        note('gateway still alive after wake', { gateway: id, reason })
        return { id, action: 'keep' }
      }
      void reconnector.connectNow(id, `${reason}: ping failed`)
      return { id, action: 'reconnect' }
    }),
  )
  return results
}

// --- live sync for transcript rows written OUTSIDE the app ------------------

/**
 * Cheap change signature for a transcript tail: row count + the newest row's stable id. Two reads
 * with the same signature are the same conversation; a difference means rows were written from
 * OUTSIDE this app (a Telegram relay, a cron run, a CLI `hermes chat`) and the visible transcript
 * must be re-read.
 */
export function messageTailSignature(rows) {
  const arr = Array.isArray(rows) ? rows : []
  if (!arr.length) return '0:'
  const last = arr[arr.length - 1]
  const id = last?.id ?? last?.row_id ?? last?.seq ?? ''
  return `${arr.length}:${id}`
}

/**
 * Watches for transcript rows written by ANOTHER process while one Bot's stored session is attached
 * and visible. Each tick reads the cheapest available signal (`probe`), and only when it differs
 * from the rows the app currently shows (`currentRows` + `signature`) does it re-read them
 * (`reload`, the existing `loadHistory`). A streaming turn or a parked blocking-input request
 * (`isBlocked`) suppresses the reload, so a live turn is never clobbered. Cadence is
 * visible→`visibleMs`, hidden→`hiddenMs`; the loop STOPS while the gateway is detached and resumes
 * on the next `immediate()` (window focus / gateway reconnect).
 */
export function createExternalMessageSync({
  probe,
  signature,
  currentRows,
  reload,
  isVisible = () => true,
  isBlocked = () => false,
  isAttached = () => false,
  intervals = { visibleMs: 4000, hiddenMs: 15000 },
  timers = {},
} = {}) {
  if (typeof probe !== 'function' || typeof reload !== 'function') {
    throw new Error('createExternalMessageSync requires probe() and reload()')
  }
  const setT = timers.setTimeout ?? setTimeout
  const clearT = timers.clearTimeout ?? clearTimeout
  const sig = typeof signature === 'function' ? signature : messageTailSignature
  const rows = typeof currentRows === 'function' ? currentRows : () => []
  let timer = null
  let running = false
  let lastDelay = null

  const clearTimer = () => {
    if (timer !== null) {
      clearT(timer)
      timer = null
    }
  }

  function schedule(delayMs) {
    clearTimer()
    if (!isAttached()) return false // stopped entirely while the gateway is disconnected
    lastDelay = delayMs ?? (isVisible() ? intervals.visibleMs : intervals.hiddenMs)
    timer = setT(() => {
      timer = null
      void tick()
    }, lastDelay)
    return true
  }

  async function tick() {
    if (running) return
    running = true
    try {
      if (isAttached() && !isBlocked()) {
        let next = null
        try {
          next = await probe()
        } catch {
          next = null
        }
        if (next !== null && next !== sig(rows())) await reload()
      }
    } finally {
      running = false
    }
    schedule()
  }

  return {
    /** Run one tick NOW (window focus / post-reconnect), then resume the cadence. */
    immediate() {
      clearTimer()
      return tick()
    },
    /** Alias so callers can `start()` the loop from a connect. */
    start() {
      return this.immediate()
    },
    stop() {
      clearTimer()
    },
    /** The delay scheduled by the last tick (diagnostics/tests). */
    get delayMs() {
      return lastDelay
    },
    get scheduled() {
      return timer !== null
    },
  }
}

/**
 * The voice bot may drop one inline style tag (`<laugh>`, `<breath>`, `<sigh>`) into a spoken sentence. The tag is for the
 * speech engine; it must never show in written text. The speak path keeps it (`speakableText`), every written surface
 * strips it with this function. The Swift twin is `VoiceStyleTags.strip`; both are pinned by
 * `voice-style-tag-cases.json` (ios/Packages/HermesKit/Tests/HermesKitTests/Fixtures).
 */
const STYLE_TAG = '<(?:laugh|breath|sigh)>'
const STYLE_TAG_AT_LINE_START = new RegExp(`^[ \\t]*${STYLE_TAG}[ \\t]*`, 'gim')
const STYLE_TAG_BEFORE_PUNCTUATION_OR_EOL = new RegExp(`[ \\t]*${STYLE_TAG}[ \\t]*(?=[,.!?;:…)]|$)`, 'gim')
const STYLE_TAG_BETWEEN_WORDS = new RegExp(`[ \\t]*${STYLE_TAG}[ \\t]*`, 'gi')
/** An opening tag still arriving while the text streams (`<lau`); a lone `<` is left alone. */
const STYLE_TAG_PARTIAL_TAIL = /[ \t]*<(?:l(?:a(?:u(?:g(?:h)?)?)?)?|b(?:r(?:e(?:a(?:t(?:h)?)?)?)?)?|s(?:i(?:g(?:h)?)?)?)$/i

export function stripVoiceStyleTags(text) {
  const source = String(text ?? '')
  if (!source.includes('<')) return source
  return source
    .replace(STYLE_TAG_AT_LINE_START, '')
    .replace(STYLE_TAG_BEFORE_PUNCTUATION_OR_EOL, '')
    .replace(STYLE_TAG_BETWEEN_WORDS, ' ')
    .replace(STYLE_TAG_PARTIAL_TAIL, '')
}
