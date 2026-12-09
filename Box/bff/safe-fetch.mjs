/**
 * Box/bff/safe-fetch.mjs — the ONE server-side fetch guard (S07 R4-R6).
 *
 * Every fetch the BFF makes on behalf of a caller-supplied URL goes through
 * `safeFetch`. It refuses loopback, private, link-local, tailnet CGNAT, ULA,
 * `.local` and cloud-metadata targets, resolves names through DNS FIRST (any
 * blocked answer refuses the name), and repeats both checks on every redirect
 * hop. Dependency-free: `node:` builtins only. S04 imports the block list from
 * here; do not declare a second one anywhere.
 */

import dns from 'node:dns'

export const SAFE_FETCH_TIMEOUT_MS = 6_000
export const SAFE_FETCH_MAX_BYTES = 1_048_576
export const SAFE_FETCH_MAX_REDIRECTS = 3
export const SAFE_FETCH_ALLOWED_TYPES = [
  'text/html',
  'application/xhtml+xml',
  'application/json',
  'text/plain',
  'application/xml',
  'text/xml',
]

const REDIRECT_STATUSES = new Set([301, 302, 303, 307, 308])

function ipv4Parts(host) {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host)
  if (!m) return null
  const parts = m.slice(1).map(Number)
  if (parts.some((n) => n > 255)) return null
  return parts
}

function ipv4Reason([a, b, c]) {
  if (a === 0) return 'IPv4 unspecified'
  if (a === 127) return 'IPv4 loopback'
  if (a === 10) return 'IPv4 private'
  if (a === 172 && b >= 16 && b <= 31) return 'IPv4 private'
  if (a === 192 && b === 168) return 'IPv4 private'
  if (a === 169 && b === 254) return 'IPv4 link-local'
  if (a === 100 && b >= 64 && b <= 127) return 'IPv4 carrier-grade NAT (tailnet)'
  if (a === 192 && b === 0 && c === 0) return 'IPv4 reserved'
  if (a === 198 && (b === 18 || b === 19)) return 'IPv4 benchmarking'
  if (a >= 224 && a <= 239) return 'IPv4 multicast'
  if (a >= 240) return 'IPv4 reserved'
  return null
}

/** Expand an IPv6 literal to eight 16-bit groups, or null when it is not valid. */
function ipv6Groups(host) {
  let text = host
  const zone = text.indexOf('%')
  if (zone >= 0) text = text.slice(0, zone)
  const tail = /(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})$/.exec(text)
  if (tail) {
    const v4 = ipv4Parts(tail[1])
    if (!v4) return null
    const hex = (v4[0] * 256 + v4[1]).toString(16) + ':' + (v4[2] * 256 + v4[3]).toString(16)
    text = text.slice(0, text.length - tail[1].length) + hex
  }
  const halves = text.split('::')
  if (halves.length > 2) return null
  const head = halves[0] ? halves[0].split(':') : []
  const rest = halves.length === 2 && halves[1] ? halves[1].split(':') : []
  let groups
  if (halves.length === 2) {
    const fill = 8 - head.length - rest.length
    if (fill < 1) return null
    groups = [...head, ...Array(fill).fill('0'), ...rest]
  } else {
    groups = head
  }
  if (groups.length !== 8) return null
  const out = groups.map((g) => (/^[0-9a-f]{1,4}$/.test(g) ? parseInt(g, 16) : NaN))
  return out.some(Number.isNaN) ? null : out
}

function ipv6Reason(g) {
  if (g.every((n) => n === 0)) return 'IPv6 unspecified'
  if (g.slice(0, 7).every((n) => n === 0) && g[7] === 1) return 'IPv6 loopback'
  // IPv4-mapped (::ffff:a.b.c.d) and IPv4-compatible: judge by the embedded IPv4.
  if (g.slice(0, 5).every((n) => n === 0) && (g[5] === 0xffff || g[5] === 0)) {
    const v4 = [g[6] >> 8, g[6] & 255, g[7] >> 8, g[7] & 255]
    return ipv4Reason(v4) ?? null
  }
  if ((g[0] & 0xfe00) === 0xfc00) return 'IPv6 unique-local'
  if ((g[0] & 0xffc0) === 0xfe80) return 'IPv6 link-local'
  if ((g[0] & 0xff00) === 0xff00) return 'IPv6 multicast'
  return null
}

/**
 * Pure literal + reserved-name rules (no DNS). Returns a reason string, or null
 * when the host is allowed at the literal layer.
 */
export function blockedHostReason(hostname) {
  const host = String(hostname ?? '')
    .toLowerCase()
    .trim()
    .replace(/^\[|\]$/g, '')
    .replace(/\.$/, '')
  if (!host) return 'empty host'
  if (host === 'localhost' || host.endsWith('.localhost')) return 'localhost'
  if (host.includes(':')) {
    const groups = ipv6Groups(host)
    return groups ? ipv6Reason(groups) : 'IPv6 unparseable'
  }
  const v4 = ipv4Parts(host)
  if (v4) return ipv4Reason(v4)
  if (host.endsWith('.local')) return 'reserved name .local'
  if (host.startsWith('metadata.') || host === 'metadata') return 'metadata host'
  return null
}

/** True only for an absolute https URL, no userinfo, host not literally blocked. */
export function isSafeFetchUrl(raw) {
  let url
  try {
    url = new URL(String(raw ?? ''))
  } catch {
    return false
  }
  if (url.protocol !== 'https:') return false
  if (!url.hostname) return false
  if (url.username || url.password) return false
  return blockedHostReason(url.hostname) === null
}

function isIpLiteral(host) {
  const bare = host.replace(/^\[|\]$/g, '')
  return bare.includes(':') || ipv4Parts(bare) !== null
}

function defaultLookup(host) {
  return dns.promises.lookup(host, { all: true })
}

/**
 * Resolve a name and refuse when ANY answer is blocked. Returns a reason string
 * or null (safe). Fails closed: a lookup error or an empty answer is refused.
 */
export async function resolveSafeAddress(hostname, { lookupImpl } = {}) {
  const literal = blockedHostReason(hostname)
  if (literal) return literal
  if (isIpLiteral(String(hostname))) return null
  let answers
  try {
    answers = await (lookupImpl ?? defaultLookup)(String(hostname).replace(/\.$/, ''), { all: true })
  } catch {
    return 'dns lookup failed'
  }
  const list = Array.isArray(answers) ? answers : answers ? [answers] : []
  if (list.length === 0) return 'dns lookup failed'
  for (const entry of list) {
    if (blockedHostReason(entry?.address)) return 'name resolves to a blocked address'
  }
  return null
}

async function readCapped(res, maxBytes) {
  const body = res?.body
  if (!body || typeof body.getReader !== 'function') {
    const buf = Buffer.from(await res.arrayBuffer())
    return buf.subarray(0, maxBytes).toString('utf8')
  }
  const reader = body.getReader()
  const chunks = []
  let bytes = 0
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    if (!value) continue
    const chunk = Buffer.from(value)
    const remaining = maxBytes - bytes
    chunks.push(chunk.length > remaining ? chunk.subarray(0, remaining) : chunk)
    bytes += Math.min(chunk.length, remaining)
    if (bytes >= maxBytes) break
  }
  try {
    await reader.cancel()
  } catch {
    /* already drained */
  }
  return Buffer.concat(chunks).toString('utf8')
}

function checkTarget(raw) {
  let url
  try {
    url = new URL(String(raw ?? ''))
  } catch {
    return { reason: 'invalid url' }
  }
  if (url.protocol !== 'https:') return { reason: 'scheme is not https' }
  if (url.username || url.password) return { reason: 'credentials in url' }
  const literal = blockedHostReason(url.hostname)
  if (literal) return { reason: literal }
  return { url }
}

/**
 * Guarded GET. Never throws: `{ ok:true, status, contentType, body, finalUrl }`
 * or `{ ok:false, reason, url }`.
 */
export async function safeFetch(
  rawUrl,
  { fetchImpl, lookupImpl, accept, maxBytes, timeoutMs, maxRedirects } = {},
) {
  const doFetch = fetchImpl ?? globalThis.fetch
  const byteCap = maxBytes ?? SAFE_FETCH_MAX_BYTES
  const budget = timeoutMs ?? SAFE_FETCH_TIMEOUT_MS
  const hops = maxRedirects ?? SAFE_FETCH_MAX_REDIRECTS
  const requested = String(rawUrl ?? '')
  const fail = (reason) => ({ ok: false, reason, url: requested })
  if (typeof doFetch !== 'function') return fail('no fetch implementation')

  const controller = new AbortController()
  let timer
  const timedOut = new Promise((_, reject) => {
    timer = setTimeout(() => {
      controller.abort()
      reject(Object.assign(new Error('timeout'), { safeReason: 'timeout' }))
    }, budget)
  })
  timedOut.catch(() => {})

  const run = async () => {
    let current = requested
    for (let hop = 0; hop <= hops; hop++) {
      const isRedirect = hop > 0
      const checked = checkTarget(current)
      if (checked.reason) return fail(isRedirect ? 'redirect to a blocked target' : checked.reason)
      const dnsReason = await resolveSafeAddress(checked.url.hostname, { lookupImpl })
      if (dnsReason) return fail(isRedirect ? 'redirect to a blocked target' : dnsReason)

      let res
      try {
        res = await doFetch(current, {
          method: 'GET',
          redirect: 'manual',
          signal: controller.signal,
          headers: {
            accept: accept ?? 'text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8',
            'user-agent': 'HermesBot/1.0 (+link-preview)',
          },
        })
      } catch {
        return fail(controller.signal.aborted ? 'timeout' : 'fetch failed')
      }

      if (REDIRECT_STATUSES.has(res.status)) {
        const location = res.headers?.get?.('location')
        if (!location) return fail('redirect without a location')
        try {
          current = new URL(location, current).toString()
        } catch {
          return fail('redirect to a blocked target')
        }
        continue
      }
      if (!res.ok) return fail(`http ${res.status}`)
      const contentType = String(res.headers?.get?.('content-type') ?? '')
        .split(';')[0]
        .trim()
        .toLowerCase()
      if (!SAFE_FETCH_ALLOWED_TYPES.includes(contentType)) return fail('content-type not allowed')
      const body = await readCapped(res, byteCap)
      return { ok: true, status: res.status, contentType, body, finalUrl: current }
    }
    return fail('too many redirects')
  }

  try {
    return await Promise.race([run(), timedOut])
  } catch (err) {
    return fail(err?.safeReason ?? 'fetch failed')
  } finally {
    clearTimeout(timer)
  }
}
