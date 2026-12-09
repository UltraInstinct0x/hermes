/**
 * Box/bff/gateways.mjs - the BFF's gateway list (S08).
 *
 * One BFF can front several Hermes gateways (Oracle on the box, the Mac over the tailnet). This
 * module owns: parsing and validating `BFF_GATEWAYS`, resolving each gateway's token (a mode-600
 * token file, re-read on SIGHUP, else the process token), and the per-gateway health probe behind
 * `GET /bff/gateways`. Node builtins only. A token value is never logged or returned from here.
 */

import fs from 'node:fs'
import path from 'node:path'

import { createNodeFetch } from './proxy.mjs'

export const GATEWAY_HEALTH_TIMEOUT_MS = 3000
export const DEFAULT_GATEWAY_ID = 'oracle'
export const DEFAULT_GATEWAY_LABEL = 'Oracle'
export const DEFAULT_GATEWAY_URL = 'http://127.0.0.1:19119'

/** The only strings `/bff/gateways` ever returns as a reason. */
export const GATEWAY_REASONS = Object.freeze({
  live: 'Connected.',
  offline: 'This gateway is offline.',
  error: 'This gateway rejected the connection.',
})

const ID_PATTERN = /^[a-z0-9][a-z0-9_-]*$/
const TLS_ERROR_PATTERN = /CERT|TLS|SSL|SELF_SIGNED|UNABLE_TO_VERIFY|ERR_TLS/i

function problem(message) {
  return { ok: false, problem: message }
}

function parseDescriptor(raw, index) {
  const at = `entry ${index + 1}`
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return problem(`${at} is not an object`)
  if (typeof raw.id !== 'string' || !ID_PATTERN.test(raw.id)) return problem(`${at} needs an id matching ${ID_PATTERN}`)
  if (typeof raw.label !== 'string' || !raw.label.trim()) return problem(`${at} (${raw.id}) needs a label`)
  let parsed
  try {
    parsed = new URL(String(raw.url))
  } catch {
    return problem(`${at} (${raw.id}) needs an absolute url`)
  }
  if (!['http:', 'https:'].includes(parsed.protocol)) return problem(`${at} (${raw.id}) url must be http or https`)
  if (raw.hostHeader !== undefined && (typeof raw.hostHeader !== 'string' || !raw.hostHeader.trim())) {
    return problem(`${at} (${raw.id}) hostHeader must be a non-empty string`)
  }
  if (raw.tokenFile !== undefined && (typeof raw.tokenFile !== 'string' || !path.isAbsolute(raw.tokenFile))) {
    return problem(`${at} (${raw.id}) tokenFile must be an absolute path`)
  }
  const descriptor = { id: raw.id, label: raw.label.trim(), url: String(raw.url) }
  if (raw.hostHeader !== undefined) descriptor.hostHeader = raw.hostHeader.trim()
  if (raw.tokenFile !== undefined) descriptor.tokenFile = raw.tokenFile
  return { ok: true, descriptor }
}

/** Parse the `BFF_GATEWAYS` JSON string. Never throws; the problem text never echoes the input. */
export function parseGatewaysJson(text) {
  let raw
  try {
    raw = JSON.parse(text)
  } catch {
    return problem('not valid JSON')
  }
  if (!Array.isArray(raw) || raw.length === 0) return problem('expected a non-empty JSON array')
  const gateways = []
  const seen = new Set()
  for (const [index, entry] of raw.entries()) {
    const result = parseDescriptor(entry, index)
    if (!result.ok) return result
    if (seen.has(result.descriptor.id)) return problem(`duplicate id ${result.descriptor.id}`)
    seen.add(result.descriptor.id)
    gateways.push(result.descriptor)
  }
  return { ok: true, gateways }
}

/** The single-gateway list every pre-S08 deployment gets. */
export function defaultGateways(env = process.env) {
  return [{ id: DEFAULT_GATEWAY_ID, label: DEFAULT_GATEWAY_LABEL, url: env.HERMES_GATEWAY_URL || DEFAULT_GATEWAY_URL }]
}

/** `BFF_GATEWAYS` when valid, else the single default list. A bad value logs ONE error line. */
export function resolveGateways(env = process.env, log = () => {}) {
  const text = env.BFF_GATEWAYS
  if (text === undefined || String(text).trim() === '') return defaultGateways(env)
  const result = parseGatewaysJson(String(text))
  if (result.ok) return result.gateways
  log(`[bff] ERROR: BFF_GATEWAYS is malformed (${result.problem}); using the single default gateway.`)
  return defaultGateways(env)
}

export function isTlsUrl(url) {
  return ['https:', 'wss:'].includes(new URL(url).protocol)
}

/** The Host we send upstream: the descriptor override, else the URL's own host (Oracle unchanged). */
export function upstreamHost(descriptor) {
  return descriptor.hostHeader || new URL(descriptor.url).host
}

function readTokenFile(file, readFile) {
  try {
    return String(readFile(file, 'utf8')).trim()
  } catch {
    return ''
  }
}

/**
 * The runtime gateway table. `tokenFallback` is the process-level token (HERMES_GATEWAY_TOKEN). A
 * gateway WITH a tokenFile never falls back to it: a missing file is a missing token, so one
 * gateway's credential is never sent to another host by accident.
 */
export function createGatewayRegistry({ gateways, tokenFallback = '', readFile = fs.readFileSync } = {}) {
  const entries = gateways.map((g) => ({ ...g, host: upstreamHost(g), token: '' }))
  const byId = new Map(entries.map((e) => [e.id, e]))

  function reload() {
    for (const entry of entries) {
      entry.token = entry.tokenFile ? readTokenFile(entry.tokenFile, readFile) : tokenFallback
    }
  }
  reload()

  return {
    entries,
    defaultGateway: entries[0],
    get: (id) => byId.get(id) ?? null,
    reload,
  }
}

/** A transport failure is `error` when it is a TLS refusal, else `offline` (refused, reset, timed out). */
export function modeForFetchError(err) {
  const code = String(err?.cause?.code ?? err?.code ?? '')
  return TLS_ERROR_PATTERN.test(code) ? 'error' : 'offline'
}

/** Count the rows a successful `/api/profiles` read carried. */
function countProfiles(body) {
  return Array.isArray(body?.profiles) ? body.profiles.length : 0
}

/**
 * Probe one gateway's `/api/profiles` within the health budget. 2xx is live, a timeout or a refused
 * or reset connection is offline, anything else (a non-2xx answer, a rotated token, a TLS refusal,
 * no token at all) is error. Never throws; never includes the token or a raw cause in its result.
 */
export async function probeGateway(entry, { fetchImpl, timeoutMs = GATEWAY_HEALTH_TIMEOUT_MS } = {}) {
  const base = { id: entry.id, label: entry.label }
  const result = (mode, botCount = 0) => ({ ...base, mode, reason: GATEWAY_REASONS[mode], botCount })
  if (!entry.token) return result('error')
  const doFetch = fetchImpl ?? createNodeFetch()
  try {
    const res = await doFetch(`${entry.url.replace(/\/+$/, '')}/api/profiles`, {
      headers: { host: entry.host, 'X-Hermes-Session-Token': entry.token, accept: 'application/json' },
      redirect: 'manual',
      signal: AbortSignal.timeout(timeoutMs),
    })
    if (!res.ok) return result('error')
    const body = await res.json().catch(() => null)
    return result('live', countProfiles(body))
  } catch (err) {
    return result(modeForFetchError(err))
  }
}

/** Probe every gateway concurrently: one slow gateway never delays another past the shared budget. */
export function probeAllGateways(entries, options) {
  return Promise.all(entries.map((entry) => probeGateway(entry, options)))
}
