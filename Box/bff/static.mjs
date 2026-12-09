/**
 * Box/bff/static.mjs — static file server for the built PWA with SPA fallback.
 *
 * Correct, deliberate headers:
 *   - `manifest.webmanifest`  -> application/manifest+json
 *   - `sw.js`                 -> no-cache (a stale SW breaks every deploy)
 *   - hashed assets in /assets-> immutable, long max-age
 *   - everything else         -> no-cache (cheap; the app is small)
 * Any GET/HEAD miss falls back to index.html so client routing works.
 */

import fs from 'node:fs'
import path from 'node:path'

const MIME = {
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.webmanifest': 'application/manifest+json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.ico': 'image/x-icon',
  '.woff2': 'font/woff2',
  '.map': 'application/json; charset=utf-8',
  '.txt': 'text/plain; charset=utf-8',
}

export function contentTypeFor(filePath) {
  return MIME[path.extname(filePath).toLowerCase()] || 'application/octet-stream'
}

function cacheControlFor(pathname, filePath) {
  if (pathname === '/sw.js' || filePath.endsWith('/sw.js')) return 'no-cache'
  if (pathname.startsWith('/assets/') && /\.[0-9a-f]{8,}\./i.test(pathname)) {
    return 'public, max-age=31536000, immutable'
  }
  return 'no-cache'
}

/** Resolve inside root or return null (blocks `..` traversal). */
export function resolveWithin(root, urlPath) {
  const decoded = decodeURIComponent(urlPath.split('?')[0])
  const rel = decoded.replace(/^\/+/, '')
  const full = path.resolve(root, rel)
  const rootResolved = path.resolve(root)
  if (full !== rootResolved && !full.startsWith(rootResolved + path.sep)) return null
  return full
}

/**
 * Returns true when it handled the request. GET/HEAD only.
 */
export function serveStatic(req, res, { url, root, log } = {}) {
  if (req.method !== 'GET' && req.method !== 'HEAD') return false
  if (!root) {
    res.writeHead(404, { 'content-type': 'text/plain' })
    res.end('static directory not configured (BFF_STATIC_DIR)')
    return true
  }

  let filePath = resolveWithin(root, url.pathname)
  if (!filePath) {
    res.writeHead(403, { 'content-type': 'text/plain' })
    res.end('forbidden')
    return true
  }

  // Directory -> its index.html.
  try {
    if (fs.statSync(filePath).isDirectory()) filePath = path.join(filePath, 'index.html')
  } catch {
    /* fall through to SPA fallback */
  }

  if (!fs.existsSync(filePath) || !fs.statSync(filePath).isFile()) {
    // SPA fallback: only for navigation-ish paths, never for a file-looking miss.
    const index = path.join(root, 'index.html')
    if (path.extname(url.pathname)) {
      res.writeHead(404, { 'content-type': 'text/plain' })
      res.end('not found')
      return true
    }
    if (!fs.existsSync(index)) {
      res.writeHead(404, { 'content-type': 'text/plain' })
      res.end('not found')
      return true
    }
    filePath = index
  }

  const stat = fs.statSync(filePath)
  const headers = {
    'content-type': contentTypeFor(filePath),
    'cache-control': cacheControlFor(url.pathname, filePath),
    'content-length': stat.size,
    'x-content-type-options': 'nosniff',
  }
  if (req.method === 'HEAD') {
    res.writeHead(200, headers)
    res.end()
    return true
  }
  log?.(`static ${url.pathname} -> ${filePath}`)
  res.writeHead(200, headers)
  fs.createReadStream(filePath).pipe(res)
  return true
}
