// electron/voice-fillers.mjs: pre-recorded opening lines ("bir saniye", "dur bir bakayım") played the
// moment the voice agent hands work over, so the person hears something at once and the model says
// nothing before its tool call: zero model tokens, zero model latency.
//
//   - the phrases are plain data (`voice-fillers.pools.json`: kind x language), the owner can extend it,
//   - the audio is generated once with the gateway's TTS (`generateFillers`, also behind
//     `scripts/generate-voice-fillers.mjs`) and cached as WAV files plus a manifest,
//   - `createFillerPicker` draws a phrase for a kind and language and never repeats the previous line.
//
// Pure helpers over injected I/O (a synthesizer, a directory), so they are tested without Electron.
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'

// 'greeting' is the call-start line of a FRESH call and 'greeting-resume' the one of a call that CONTINUES an
// earlier conversation (never chosen for a delegation); the others open a delegation.
export const GREETING_KIND = 'greeting'
export const RESUME_GREETING_KIND = 'greeting-resume'
export const GREETING_KINDS = Object.freeze([GREETING_KIND, RESUME_GREETING_KIND])
export const FILLER_KINDS = Object.freeze(['thinking', 'researching', 'remembering', 'planning', 'working', 'app', ...GREETING_KINDS])
export const DELEGATION_FILLER_KINDS = Object.freeze(FILLER_KINDS.filter((k) => !GREETING_KINDS.includes(k)))
export const FILLER_LANGS = Object.freeze(['tr', 'en'])

/** Turkish-aware, ASCII-only, stable: used for file names. */
export function slugify(text) {
  return String(text ?? '')
    .replace(/İ/g, 'i')
    .replace(/I/g, 'i')
    .toLowerCase()
    .replace(/[çğıöşü]/g, (c) => ({ ç: 'c', ğ: 'g', ı: 'i', ö: 'o', ş: 's', ü: 'u' })[c])
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
}

export const fillerKey = (lang, kind, text) => `${lang}/${kind}/${slugify(text)}`

/** The data file as `{ kind: { lang: string[] } }` with every kind and language present and junk dropped. */
export function poolsFromJson(json) {
  const out = {}
  for (const kind of FILLER_KINDS) {
    out[kind] = {}
    for (const lang of FILLER_LANGS) {
      const raw = json?.[kind]?.[lang]
      out[kind][lang] = Array.isArray(raw) ? raw.filter((t) => typeof t === 'string' && t.trim()).map((t) => t.trim()) : []
    }
  }
  return out
}

/**
 * @param {{ pools: ReturnType<typeof poolsFromJson>, rand?: () => number }} options
 * @returns {{ pick(kind: string, lang: string): ({ kind: string, lang: string, text: string, key: string } | null) }}
 */
export function createFillerPicker({ pools, rand = Math.random }) {
  // the last line per kind: a greeting is never the same twice in a row even when a delegation line was drawn in between
  const lastTextByKind = new Map()
  return {
    pick(kind, lang) {
      const k = FILLER_KINDS.includes(kind) ? kind : 'thinking'
      let l = FILLER_LANGS.includes(lang) ? lang : 'tr'
      if (pools[k][l].length === 0) l = FILLER_LANGS.find((x) => pools[k][x].length > 0) ?? null
      if (!l) return null
      const all = pools[k][l]
      const lastText = lastTextByKind.get(k)
      const candidates = all.length > 1 ? all.filter((t) => t !== lastText) : all
      const text = candidates[Math.min(candidates.length - 1, Math.floor(rand() * candidates.length))]
      lastTextByKind.set(k, text)
      return { kind: k, lang: l, text, key: fillerKey(l, k, text) }
    },
  }
}

const KIND_RULES = [
  ['planning', /\bplan\w*|how should i|nasil yap/],
  ['remembering', /\b(dun|gecen|hatirla(?!tma)\w*|hatirliyor\w*)\b|remember|yesterday|last time|earlier we/],
  ['app', /\b(ac|kapat\w*|goster\w*|ekrana|sayfa\w*|sekme\w*|open|close|show|bring up|switch to)\b/],
  ['researching', /\b(ara|arastir\w*|bak|bakar\w*|bul\w*|kontrol|incele\w*|look|find|check|search|research)\b/],
  ['working', /\b(kur|olustur\w*|hazirla\w*|yaz|yap|ayarla\w*|make|create|write|set up|prepare|build)\b/],
]
const TR_WORDS = /\b(bir|bu|su|ve|mi|mu|ne|bana|icin|ile|da|de|var|yok|lutfen|ben|sen|nasil|neden)\b/g
const EN_WORDS = /\b(the|please|can|you|what|how|and|for|with|about|that|this|it|is|not|do|we|me|my)\b/g

/**
 * A cheap, deterministic read of what is being asked (zero tokens), so an opening line can play the
 * instant a delegation starts, before the model has said which kind it is. `kind` is null when no
 * keyword says so; the caller then waits for the model's own `kind`.
 */
export function guessFiller(raw) {
  const folded = slugify(raw).replace(/-/g, ' ')
  const lang = /[çğıöşüÇĞİÖŞÜ]/.test(String(raw ?? '')) ? 'tr' : (folded.match(EN_WORDS)?.length ?? 0) > (folded.match(TR_WORDS)?.length ?? 0) ? 'en' : 'tr'
  const hit = KIND_RULES.find(([, re]) => re.test(folded))
  return { kind: hit ? hit[0] : null, lang }
}

/** A 16-bit mono PCM buffer as a WAV file. */
export function encodeWav(pcm, sampleRate) {
  const data = Buffer.from(pcm)
  const header = Buffer.alloc(44)
  header.write('RIFF', 0)
  header.writeUInt32LE(36 + data.length, 4)
  header.write('WAVEfmt ', 8)
  header.writeUInt32LE(16, 16)
  header.writeUInt16LE(1, 20)
  header.writeUInt16LE(1, 22)
  header.writeUInt32LE(sampleRate, 24)
  header.writeUInt32LE(sampleRate * 2, 28)
  header.writeUInt16LE(2, 32)
  header.writeUInt16LE(16, 34)
  header.write('data', 36)
  header.writeUInt32LE(data.length, 40)
  return Buffer.concat([header, data])
}

/** `{ pcm, sampleRate }` out of a 16-bit mono PCM WAV, or null for anything else. */
export function decodeWav(buffer) {
  const b = Buffer.from(buffer ?? [])
  if (b.length < 44 || b.toString('ascii', 0, 4) !== 'RIFF' || b.toString('ascii', 8, 12) !== 'WAVE') return null
  let offset = 12
  let format = null
  while (offset + 8 <= b.length) {
    const id = b.toString('ascii', offset, offset + 4)
    const size = b.readUInt32LE(offset + 4)
    if (id === 'fmt ') format = { tag: b.readUInt16LE(offset + 8), channels: b.readUInt16LE(offset + 10), rate: b.readUInt32LE(offset + 12), bits: b.readUInt16LE(offset + 22) }
    if (id === 'data') {
      if (!format || format.tag !== 1 || format.channels !== 1 || format.bits !== 16) return null
      return { pcm: new Uint8Array(b.subarray(offset + 8, Math.min(b.length, offset + 8 + size))), sampleRate: format.rate }
    }
    offset += 8 + size + (size % 2)
  }
  return null
}

const clipPath = (dir, { lang, kind, text }) => path.join(dir, lang, kind, `${slugify(text)}.wav`)

/** The cached clip of a picked phrase, or null when it was never generated. */
export async function loadClip(dir, filler) {
  try {
    return decodeWav(await readFile(clipPath(dir, filler)))
  } catch {
    // intentional: a clip that is not there (never generated) is simply absent; the phrase is spoken instead
    return null
  }
}

/**
 * Make every phrase of the pool exist as a clip under `dir` (skipping what is there). One phrase
 * failing never stops the rest. `synth(text)` returns `{ pcm, sampleRate }`.
 */
export async function generateFillers({ pools, dir, synth, log = null }) {
  const result = { written: 0, skipped: 0, failed: 0 }
  const manifestFile = path.join(dir, 'manifest.json')
  let manifest = {}
  try {
    manifest = JSON.parse(await readFile(manifestFile, 'utf8'))
  } catch {
    manifest = {}
  }
  for (const kind of FILLER_KINDS) {
    for (const lang of FILLER_LANGS) {
      for (const text of pools[kind][lang]) {
        const filler = { kind, lang, text }
        if (await loadClip(dir, filler)) {
          result.skipped += 1
          continue
        }
        try {
          const { pcm, sampleRate } = await synth(text)
          const file = clipPath(dir, filler)
          await mkdir(path.dirname(file), { recursive: true })
          await writeFile(file, encodeWav(pcm, sampleRate))
          manifest[fillerKey(lang, kind, text)] = { text, kind, lang, sampleRate }
          result.written += 1
        } catch (err) {
          result.failed += 1
          log?.warn?.('a filler could not be generated', { text, error: err?.message ?? String(err) })
        }
      }
    }
  }
  await mkdir(dir, { recursive: true })
  await writeFile(manifestFile, JSON.stringify(manifest, null, 2))
  return result
}
