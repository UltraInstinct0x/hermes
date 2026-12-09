import { createHash } from 'node:crypto'

import { GATEWAY_HEALTH_TIMEOUT_MS, modeForFetchError } from './gateways.mjs'
import { readLedgerRpc } from './ledger-rpc.mjs'

const MAX_CURSOR_LENGTH = 2048
const PROFILE_ID = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/
const MAX_REQUEST_ID = 128
const AFTER_REQUEST_IDS = '\u{10FFFF}'
const HISTORY_LIMIT = 50
const RECENT_LIMIT = 20

export function ledgerPageParams(query) {
  const limit = Number(query.get('limit') ?? HISTORY_LIMIT)
  const encoded = query.get('before')
  if (!Number.isInteger(limit) || limit < 1 || limit > 200) return null
  if (encoded === null) return { limit, cursor: null }
  if (!encoded || encoded.length > MAX_CURSOR_LENGTH || !/^[A-Za-z0-9_-]+$/.test(encoded)) return null
  try {
    const cursor = JSON.parse(Buffer.from(encoded, 'base64url'))
    if (!Array.isArray(cursor) || cursor.length !== 3) return null
    const [at, source, id] = cursor
    if (!validTimestamp(at) || typeof source !== 'string' || !validRequestId(id)) return null
    return { limit, cursor }
  } catch {
    return null
  }
}

async function readJson(entry, path, fetchImpl, signal) {
  let response
  try {
    response = await fetchImpl(`${entry.url.replace(/\/+$/, '')}${path}`, {
      headers: { host: entry.host, 'X-Hermes-Session-Token': entry.token, accept: 'application/json' },
      redirect: 'manual', signal,
    })
  } catch (err) {
    return { status: modeForFetchError(err) }
  }
  if (response.status === 401 || response.status === 403) return { status: 'not_authorized' }
  if (response.status === 404) return { status: 'unsupported' }
  if (!response.ok) return { status: 'error' }
  try {
    return { status: 'live', body: await response.json() }
  } catch {
    return { status: signal.aborted ? 'offline' : 'error' }
  }
}

function validTimestamp(at) {
  return Number.isFinite(at) && at >= 0
}

function validRequestId(id) {
  return typeof id === 'string' && id.length <= MAX_REQUEST_ID
}

function sourceKey(gatewayId, profileId) {
  const gatewayKey = gatewayId.length <= 128 ? gatewayId : `~${createHash('sha256').update(gatewayId).digest('hex')}`
  return JSON.stringify([gatewayKey, profileId])
}

function source(entry, profileId, status) {
  return { gateway_id: entry.id, profile_id: profileId, status }
}

function profileCall(entry, profile, page) {
  const key = sourceKey(entry.id, profile)
  const params = { profile }
  if (page) {
    params.limit = page.limit
    if (page.cursor) {
      const [before, boundaryKey, id] = page.cursor
      params.before = before
      if (key === boundaryKey) params.before_id = id
      if (key > boundaryKey) params.before_id = AFTER_REQUEST_IDS
    }
  }
  return { method: `plugin.hermes-bot-ledger.${page ? 'history' : 'list'}`, params }
}

function profileRows(entry, profile, { status, body }, page) {
  if (status !== 'live') return { source: source(entry, profile, status) }
  const fields = page ? ['requests'] : ['open', 'recent']
  const valid = fields.every((field) => Array.isArray(body?.[field]) && body[field].every((row) =>
    validRequestId(row?.request_id) && validTimestamp(row.created_at)
      && typeof row.ledger_id === 'string' && row.ledger_id.length > 0))
  if (!valid) return { source: source(entry, profile, 'error') }
  const tagged = Object.fromEntries(fields.map((field) => [field, body[field].map((row) => ({
    profile, ...row, gateway_id: entry.id, profile_id: profile, bot_key: `${entry.id}::${profile}`,
  }))]))
  return { ...tagged, source: source(entry, profile, 'live'), more: body.next_before != null }
}

async function readGateway(entry, fetchImpl, timeoutMs, page, ca) {
  if (!entry.token) return [{ source: source(entry, null, 'not_authorized') }]
  const signal = AbortSignal.timeout(timeoutMs)
  const { status, body } = await readJson(entry, '/api/profiles', fetchImpl, signal)
  if (status !== 'live') return [{ source: source(entry, null, status) }]
  if (!Array.isArray(body?.profiles)) return [{ source: source(entry, null, 'error') }]
  const names = [...new Set(body.profiles.map((p) => p?.name).filter((name) =>
    typeof name === 'string' && PROFILE_ID.test(name)))]
  if (!names.length) return [{ source: source(entry, null, 'live') }]
  const replies = await readLedgerRpc(entry, names.map((name) => profileCall(entry, name, page)), { signal, ca })
  return names.map((name, index) => profileRows(entry, name, replies[index], page))
}

function compareRows(a, b) {
  const at = b.created_at - a.created_at
  if (at) return at
  const keyA = sourceKey(a.gateway_id, a.profile_id)
  const keyB = sourceKey(b.gateway_id, b.profile_id)
  if (keyA !== keyB) return keyA < keyB ? -1 : 1
  return a.request_id > b.request_id ? -1 : Number(a.request_id < b.request_id)
}

export async function buildLedger(entries, { fetchImpl, timeoutMs = GATEWAY_HEALTH_TIMEOUT_MS, page = null, ca }) {
  const results = (await Promise.all(entries.map((entry) => readGateway(entry, fetchImpl, timeoutMs, page, ca)))).flat()
  const sources = results.map((result) => result.source)
  if (!page) {
    const open = results.flatMap((result) => result.open ?? []).sort(compareRows)
    const recent = results.flatMap((result) => result.recent ?? [])
      .sort((a, b) => (b.settled_at ?? b.created_at) - (a.settled_at ?? a.created_at) || compareRows(a, b))
      .slice(0, RECENT_LIMIT)
    return { open, recent, open_count: open.length, sources }
  }
  const candidates = results.flatMap((result) => result.requests ?? []).sort(compareRows)
  const requests = candidates.slice(0, page.limit)
  const more = candidates.length > requests.length || results.some((result) => result.more)
  if (!more || !requests.length) return { requests, next_before: null, sources }

  const last = requests.at(-1)
  const cursor = [last.created_at, sourceKey(last.gateway_id, last.profile_id), last.request_id]
  return { requests, next_before: Buffer.from(JSON.stringify(cursor)).toString('base64url'), sources }
}
