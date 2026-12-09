/**
 * Box/bff/linkpreview.mjs — server-side link preview.
 *
 * The renderer must never fetch a page itself (SSRF + third-party HTML). Every
 * fetch goes through the shared guard in `./safe-fetch.mjs` (DNS-first, every
 * redirect hop re-validated). The pure parsers are reused from
 * `electron/link-preview.mjs`, loaded dynamically so a missing electron tree
 * degrades to "no preview" instead of crashing the BFF.
 *
 * Any failure is the honest card `{ kind:'plain', url }`, never an error string.
 */

import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { safeFetch } from './safe-fetch.mjs'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const LINK_PREVIEW_PATH = path.resolve(HERE, '../../electron/link-preview.mjs')

let cached = null

export async function loadLinkPreview() {
  if (cached) return cached
  cached = await import(LINK_PREVIEW_PATH)
  return cached
}

function parseJson(text) {
  try {
    return JSON.parse(text)
  } catch {
    return null
  }
}

export async function linkPreviewForUrl(rawUrl, { fetchImpl, lookupImpl } = {}) {
  const url = String(rawUrl ?? '').trim()
  const plain = { kind: 'plain', url }
  try {
    const parsers = await loadLinkPreview()
    const options = { fetchImpl, lookupImpl }
    const kind = parsers.classifyPreviewUrl(url)
    if (kind === 'tweet') {
      const oembed = `https://publish.twitter.com/oembed?omit_script=true&url=${encodeURIComponent(url)}`
      const got = await safeFetch(oembed, { ...options, accept: 'application/json' })
      return (got.ok && parsers.parseTweetOembed(parseJson(got.body), url)) || plain
    }
    if (kind === 'video') {
      const oembed = `https://www.youtube.com/oembed?url=${encodeURIComponent(url)}&format=json`
      const got = await safeFetch(oembed, { ...options, accept: 'application/json' })
      return (got.ok && parsers.parseYoutubeOembed(parseJson(got.body), url)) || plain
    }
    if (kind === 'reddit') {
      const oembed = `https://www.reddit.com/oembed?url=${encodeURIComponent(url)}`
      const got = await safeFetch(oembed, { ...options, accept: 'application/json' })
      return (got.ok && parsers.parseRedditOembed(parseJson(got.body), url)) || plain
    }
    const got = await safeFetch(url, options)
    return (got.ok && parsers.parseOpenGraph(got.body, got.finalUrl)) || plain
  } catch {
    return plain
  }
}

export function linkPreviewModulePath() {
  return LINK_PREVIEW_PATH
}
