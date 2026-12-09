/**
 * Box/bff/proxy.mjs — authenticated reverse proxy to the Hermes gateway.
 *
 * The browser never sees the gateway token: the BFF strips any client-supplied
 * credential headers and attaches its own `X-Hermes-Session-Token`. Hop-by-hop
 * headers are removed in both directions, request bodies are size-capped, and
 * SSE (`text/event-stream`) responses are streamed rather than buffered.
 */

import http from 'node:http'
import https from 'node:https'
import { Readable } from 'node:stream'

export const HOP_BY_HOP = new Set([
  'connection',
  'keep-alive',
  'proxy-authenticate',
  'proxy-authorization',
  'te',
  'trailer',
  'transfer-encoding',
  'upgrade',
])

export const DEFAULT_MAX_BYTES = 20 * 1024 * 1024 // matches main.mjs:1816

const SESSION_TOKEN_HEADER = 'x-hermes-session-token'

const BODYLESS_STATUS = new Set([101, 204, 205, 304])

/**
 * A fetch-compatible transport over node:http(s). Global `fetch` (undici) treats `Host` as a
 * forbidden header and silently ignores an override, but the Mac gateway only accepts a loopback
 * Host while we dial its MagicDNS name, so the BFF's upstream calls must be able to set it. TLS
 * verification stays on; the SNI and the certificate check use the URL hostname, never the Host
 * override. `ca` is for tests (a self-signed fixture) and defaults to the system trust store.
 */
export function createNodeFetch({ ca } = {}) {
  return function nodeFetch(input, init = {}) {
    return new Promise((resolve, reject) => {
      const url = new URL(String(input))
      const secure = url.protocol === 'https:'
      const options = {
        method: init.method || 'GET',
        headers: init.headers || {},
        signal: init.signal,
      }
      if (secure) {
        options.servername = url.hostname
        if (ca) options.ca = ca
      }
      const req = (secure ? https : http).request(url, options, (res) => {
        const headers = new Headers()
        for (const [key, value] of Object.entries(res.headers)) {
          for (const v of Array.isArray(value) ? value : [value]) headers.append(key, String(v))
        }
        const bodyless = BODYLESS_STATUS.has(res.statusCode) || options.method === 'HEAD'
        if (bodyless) res.resume()
        resolve(new Response(bodyless ? null : Readable.toWeb(res), { status: res.statusCode, headers }))
      })
      req.on('error', reject)
      if (init.body !== undefined && init.body !== null) req.write(init.body)
      req.end()
    })
  }
}

/** Client headers minus credentials/hop-by-hop, plus the BFF's own token. */
export function sanitizeRequestHeaders(headers, { token, extra = {} } = {}) {
  const out = {}
  for (const [key, value] of Object.entries(headers || {})) {
    const lower = key.toLowerCase()
    if (HOP_BY_HOP.has(lower)) continue
    if (lower === 'host') continue
    if (lower === SESSION_TOKEN_HEADER) continue // never trust a client-supplied token
    if (lower === 'authorization') continue
    if (lower === 'cookie') continue
    out[key] = value
  }
  // `extra` may override (e.g. Host for the upstream origin).
  Object.assign(out, extra)
  if (token) out['X-Hermes-Session-Token'] = token
  return out
}

/** Upstream response headers minus hop-by-hop and any credential echo. */
export function sanitizeResponseHeaders(headers) {
  const out = {}
  for (const [key, value] of Object.entries(headers || {})) {
    const lower = key.toLowerCase()
    if (HOP_BY_HOP.has(lower)) continue
    if (lower === 'set-cookie') continue
    if (lower === SESSION_TOKEN_HEADER) continue
    if (lower === 'authorization') continue
    out[key] = value
  }
  return out
}

/**
 * The `/api/fs/*` routes must forward only the gateway's own guarded query
 * surface (path + profile) — never a raw host path from the client.
 */
export function guardedQuery(searchParams, { allow = ['path', 'profile'] } = {}) {
  const out = new URLSearchParams()
  for (const [key, value] of searchParams) {
    if (allow.includes(key)) out.append(key, value)
  }
  return out
}

function joinUrl(base, pathname, search) {
  const baseUrl = base.endsWith('/') ? base.slice(0, -1) : base
  const qs = search ? `?${search}` : ''
  return `${baseUrl}${pathname}${qs}`
}

/** Read a request body with a hard byte cap; throws {status} when exceeded. */
export async function readCapped(req, maxBytes = DEFAULT_MAX_BYTES) {
  const declared = Number(req.headers['content-length'])
  if (Number.isFinite(declared) && declared > maxBytes) {
    const err = new Error('request body too large')
    err.status = 413
    throw err
  }
  const chunks = []
  let bytes = 0
  for await (const chunk of req) {
    bytes += chunk.length
    if (bytes > maxBytes) {
      const err = new Error('request body too large')
      err.status = 413
      throw err
    }
    chunks.push(chunk)
  }
  return chunks.length ? Buffer.concat(chunks) : undefined
}

/**
 * Forward one request to the gateway and stream/return the response.
 * `fetchImpl` is injectable for tests.
 */
export async function proxyRequest(
  req,
  res,
  { gateway, gatewayUrl: legacyUrl, token, url, maxBytes = DEFAULT_MAX_BYTES, fetchImpl } = {},
) {
  // `gateway` is a descriptor `{ url, hostHeader? }`. The upstream Host defaults to the URL's own
  // host (Oracle, unchanged); a descriptor may override it (the Mac gateway wants its loopback
  // authority while the request is routed to the MagicDNS name).
  const gatewayUrl = gateway?.url ?? legacyUrl
  const upstreamHost = gateway?.hostHeader || new URL(gatewayUrl).host
  const doFetch = fetchImpl ?? createNodeFetch()
  const targetPath = url.pathname
  const search =
    targetPath.startsWith('/api/fs/')
      ? guardedQuery(url.searchParams).toString()
      : url.searchParams.toString()

  const body = req.method === 'GET' || req.method === 'HEAD' ? undefined : await readCapped(req, maxBytes)
  const headers = sanitizeRequestHeaders(req.headers, {
    token,
    extra: { host: upstreamHost },
  })

  const upstream = await doFetch(joinUrl(gatewayUrl, targetPath, search), {
    method: req.method,
    headers,
    body,
    redirect: 'manual',
  })

  const outHeaders = sanitizeResponseHeaders(Object.fromEntries(upstream.headers.entries()))
  res.writeHead(upstream.status, outHeaders)

  const contentType = upstream.headers.get('content-type') || ''
  if (contentType.includes('text/event-stream') && upstream.body) {
    const { Readable } = await import('node:stream')
    Readable.fromWeb(upstream.body).pipe(res)
    return
  }
  const buf = Buffer.from(await upstream.arrayBuffer())
  res.end(buf)
}
