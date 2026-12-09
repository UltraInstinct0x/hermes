/**
 * Box/bff/snapshot.mjs — the phone's ONE bootstrap read: `GET /bff/snapshot`.
 *
 * Why this exists: the browser runtime asks for a snapshot before it connects, and until now
 * `/bff/snapshot` was not a route — the SPA fallback answered with `index.html` (200 text/html), so
 * the phone drew an EMPTY snapshot and then had to re-derive the roster from `/api/profiles`. That
 * REST door carries no session refs, so the rail could never label the canonical chat and the client
 * had no stored id to resume — the phone showed the built-in demo transcript instead of the real
 * `Bot Chat` thread.
 *
 * This module builds the snapshot from the gateway's own REST doors (the same ones `/api/*` proxies):
 *   - `GET /api/profiles`  -> the roster rows;
 *   - `GET /api/sessions?profile=<name>` -> each Bot's stored threads, from which the canonical
 *     chat (titled `Bot Chat`) and the most recently active thread are derived.
 *
 * The rows are returned in their GATEWAY shape (`last_session` / `canonical_session` snake_case
 * refs), so the client reuses the SAME pure mapper (`botsFromProfilesPayload`) it already trusts for
 * `/api/profiles` — no second, drifting copy of the BotDto mapping lives on the box.
 */

import { GATEWAY_REASONS, modeForFetchError } from './gateways.mjs'

/** The canonical chat title the gateway itself uses for a Bot's primary thread. */
export const DEFAULT_CANONICAL_CHAT_TITLE = 'Bot Chat'

/** A ref the client's `sessionRef` understands (snake_case, gateway-native). */
function sessionRef(row) {
  if (!row || typeof row !== 'object') return null
  const id = row.id ?? row.session_id ?? row.resolved_id
  if (!id) return null
  return {
    id: String(id),
    title: typeof row.title === 'string' ? row.title : null,
    preview: typeof row.preview === 'string' ? row.preview : null,
    last_active:
      typeof row.last_activity_at === 'number'
        ? row.last_activity_at
        : typeof row.started_at === 'number'
          ? row.started_at
          : null,
    message_count: typeof row.message_count === 'number' ? row.message_count : null,
    started_at: typeof row.started_at === 'number' ? row.started_at : null,
  }
}

/**
 * Pick the canonical and last-session refs from one Bot's session rows.
 *
 * Canonical = the row titled exactly `canonicalTitle` (the gateway's own `Bot Chat`); scheduled
 * (`cron_*`) runs are never canonical and never the "last" chat the user opens — a scheduled run is
 * not a conversation the user had.
 */
export function deriveSessionRefs(rows, { canonicalTitle = DEFAULT_CANONICAL_CHAT_TITLE } = {}) {
  const list = (Array.isArray(rows) ? rows : []).filter((r) => r && typeof r === 'object')
  const canonical = list.find((r) => r.title === canonicalTitle) ?? null
  const conversational = list.filter((r) => !/^cron_/.test(String(r.id ?? '')))
  let last = null
  for (const r of conversational) {
    const at = typeof r.last_activity_at === 'number' ? r.last_activity_at : Number(r.started_at) || 0
    if (!last || at > last.at) last = { at, row: r }
  }
  return {
    canonicalSession: sessionRef(canonical),
    lastSession: sessionRef(last?.row ?? null),
  }
}

/** A profile is a Bot only when the owner published a bot title or hermes-bots ui_meta. */
export function isBotProfile(p) {
  return Boolean((p?.bot_title ?? '').trim() || p?.ui_meta?.['hermes-bots'])
}

async function getJson(fetchImpl, url, token, hostHeader, timeoutMs) {
  const headers = { accept: 'application/json' }
  if (token) headers['X-Hermes-Session-Token'] = token
  if (hostHeader) headers.host = hostHeader // S08: the descriptor's upstream Host override
  const init = { headers }
  if (timeoutMs) init.signal = AbortSignal.timeout(timeoutMs)
  const res = await fetchImpl(url, init)
  if (!res.ok) {
    const err = new Error(`${url} HTTP ${res.status}`)
    err.httpStatus = res.status
    throw err
  }
  return res.json()
}

/**
 * The Bot rows of ONE gateway, in the gateway's own shape, each enriched with its canonical and last
 * session refs. Throws when the roster door fails; a failing sessions door only degrades that one row.
 */
async function readBotRows({ base, fetchImpl, token, hostHeader, canonicalTitle, timeoutMs }) {
  const body = await getJson(fetchImpl, `${base}/api/profiles`, token, hostHeader, timeoutMs)
  const profiles = Array.isArray(body?.profiles) ? body.profiles.filter(isBotProfile) : []
  return Promise.all(
    profiles.map(async (p) => {
      try {
        const url = `${base}/api/sessions?profile=${encodeURIComponent(p.name)}`
        const sessions = await getJson(fetchImpl, url, token, hostHeader, timeoutMs)
        const refs = deriveSessionRefs(sessions?.sessions, { canonicalTitle })
        return { ...p, last_session: p.last_session ?? refs.lastSession, canonical_session: p.canonical_session ?? refs.canonicalSession }
      } catch {
        return p
      }
    }),
  )
}

/**
 * One non-default gateway's roster entry for `/bff/snapshot`. Never throws: a gateway with no token or
 * a rejected read is `error`, a refused, reset or timed-out one is `offline`, and either way its entry
 * is listed with an empty row list so it can never fail the snapshot. The read is bounded by
 * `timeoutMs` so a sleeping machine cannot stall it. Rows keep the gateway shape plus `gatewayId`.
 */
export async function buildGatewayRoster(entry, { fetchImpl, timeoutMs = 3000, canonicalTitle = DEFAULT_CANONICAL_CHAT_TITLE } = {}) {
  const info = (mode, profiles = []) => ({
    id: entry.id,
    label: entry.label,
    mode,
    reason: GATEWAY_REASONS[mode],
    botCount: profiles.length,
    profiles,
  })
  if (!entry.token) return info('error')
  try {
    const rows = await readBotRows({
      base: String(entry.url).replace(/\/+$/, ''),
      fetchImpl,
      token: entry.token,
      hostHeader: entry.host,
      canonicalTitle,
      timeoutMs,
    })
    return info('live', rows.map((row) => ({ ...row, gatewayId: entry.id })))
  } catch (err) {
    return info(err?.httpStatus ? 'error' : modeForFetchError(err))
  }
}

/**
 * Build the phone snapshot. Throws when the gateway roster door fails (the caller answers 502 and
 * the client falls back to `/api/profiles`). A failure to read one Bot's sessions degrades to "no
 * stored thread" for THAT Bot only — it never blanks the roster.
 */
export async function buildSnapshot({
  gatewayUrl,
  hostHeader = null,
  token,
  fetchImpl = fetch,
  gatewayId = 'oracle',
  gatewayLabel = 'Oracle',
  serveBaseURL = null,
  canonicalTitle = DEFAULT_CANONICAL_CHAT_TITLE,
} = {}) {
  const base = String(gatewayUrl ?? '').replace(/\/+$/, '')
  if (!base) throw new Error('no gateway url')
  const enriched = await readBotRows({ base, fetchImpl, token, hostHeader, canonicalTitle })

  return {
    connection: {
      mode: 'live',
      gateway: { id: gatewayId, label: gatewayLabel, serveBaseURL, isDefault: true },
      gateways: [{ id: gatewayId, label: gatewayLabel, mode: 'live', reason: 'Connected to the box BFF.', botCount: enriched.length, verified: true }],
      connectionId: 'bff',
      connectionLabel: `Hermes BFF (${gatewayLabel})`,
      reason: 'Connected to the box BFF.',
      sharedProtocolVersion: null,
      verified: true,
    },
    profiles: enriched,
    selectedBotId: null,
    sessions: {},
    messages: {},
    previewTabs: {},
    browserState: {},
    activity: {},
    sessionControl: {},
  }
}
