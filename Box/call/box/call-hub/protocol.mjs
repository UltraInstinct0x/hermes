// box/call-hub/protocol.mjs: the S19 wire protocol between a client (desktop, iOS, PWA) and the call hub.
// Pure: message validation, the closed error vocabulary and the two binary audio frame layouts.
//
// Text frames are JSON objects with a `type`. Binary frames carry PCM16 little-endian mono:
//   up   (client -> hub): [0x01][owner_epoch uint32 BE][PCM16 16 kHz]
//   down (hub -> client): [0x02][reply_id    uint32 BE][PCM16 at the rate announced by `tts.start`]

export const PROTO = 1
export const BIN_UP = 0x01
export const BIN_DOWN = 0x02
/** Mic audio is always 16 kHz mono PCM16 (the gateway STT socket accepts 8 to 48 kHz and resamples). */
export const AUDIO_RATE = 16_000
export const MAX_TEXT = 4000
export const MAX_FRAME_TEXT_BYTES = 64 * 1024
export const MAX_AUDIO_FRAME_BYTES = 64 * 1024

export const ENGINES = Object.freeze(['free', 'live'])
export const CLIENT_KINDS = Object.freeze(['desktop', 'ios', 'pwa', 'other'])

/** code -> the only sentence a client ever sees. Detail goes to the hub log. */
export const ERRORS = Object.freeze({
  bad_request: 'That request could not be understood.',
  unauthorized: 'You are not allowed to do that.',
  not_found: 'That call was not found.',
  not_owner: 'This device is not the one driving the call.',
  stale_epoch: 'Another device took over the call.',
  call_exists: 'There is already a call for this bot.',
  limit_reached: 'The call service is busy. Try again in a moment.',
  unavailable: 'The call could not be started right now.',
  not_ready: 'The call is not ready yet.',
  too_large: 'That is too large.',
  rate_limited: 'Too many messages. Slow down.',
  internal: 'Something went wrong on the server.',
})

export function errorFrame(code, { id, callId, detail, ...extra } = {}) {
  void detail
  const known = Object.hasOwn(ERRORS, code) ? code : 'internal'
  const frame = { type: 'error', code: known, message: ERRORS[known], ...extra }
  if (id !== undefined) frame.id = id
  if (callId !== undefined) frame.call_id = callId
  return frame
}

const isId = (v) => typeof v === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(v)
const isCallId = (v) => typeof v === 'string' && /^[0-9a-f-]{36}$/.test(v)
const isBotKey = (v) => typeof v === 'string' && v.length <= 128 && v.includes('::') && !/[\s\0]/.test(v)
const isEpoch = (v) => Number.isInteger(v) && v >= 0 && v <= 0xffffffff
const isText = (v) => typeof v === 'string' && v.trim().length > 0 && v.length <= MAX_TEXT

/** Per message type: the fields it requires and a validator for them. */
const SHAPES = {
  hello: (m) => m.proto === PROTO,
  'call.list': () => true,
  'call.start': (m) => isBotKey(m.bot_key) && (m.engine === undefined || ENGINES.includes(m.engine)) && (m.identity === undefined || typeof m.identity === 'string'),
  'call.join': (m) => isCallId(m.call_id) && (m.since === undefined || (Number.isInteger(m.since) && m.since >= 0)),
  'call.leave': (m) => isCallId(m.call_id),
  'call.take': (m) => isCallId(m.call_id),
  'call.end': (m) => isCallId(m.call_id),
  // S27: the owner declined a ring the box started (before anyone answered it)
  'ring.decline': (m) => isCallId(m.call_id),
  'call.say_text': (m) => isCallId(m.call_id) && isText(m.text),
  'call.clarify.answer': (m) => isCallId(m.call_id) && isId(String(m.request_id ?? '')) && isId(String(m.question_id ?? '')) && isText(m.answer),
  'audio.eos': (m) => isCallId(m.call_id) && isEpoch(m.epoch),
  'audio.barge_in': (m) => isCallId(m.call_id) && isEpoch(m.epoch),
  'text.final': (m) => isCallId(m.call_id) && isEpoch(m.epoch) && isText(m.text) && (m.said === undefined || isText(m.said)),
  'live.transcript': (m) => isCallId(m.call_id) && isEpoch(m.epoch) && ['person', 'voice'].includes(m.speaker) && typeof m.text === 'string' && m.text.length <= MAX_TEXT && isId(String(m.row_id ?? '')) && typeof m.final === 'boolean',
  'live.started': (m) => isCallId(m.call_id) && isEpoch(m.epoch),
  ping: () => true,
}

export const CLIENT_MESSAGE_TYPES = Object.freeze(Object.keys(SHAPES))

/** Parse one text frame. `{ ok: true, msg }` or `{ ok: false, code }`; the reason is never echoed. */
export function parseClientMessage(text) {
  if (typeof text !== 'string' || Buffer.byteLength(text) > MAX_FRAME_TEXT_BYTES) return { ok: false, code: 'too_large' }
  let msg
  try {
    msg = JSON.parse(text)
  } catch {
    return { ok: false, code: 'bad_request' }
  }
  if (!msg || typeof msg !== 'object' || Array.isArray(msg) || typeof msg.type !== 'string') return { ok: false, code: 'bad_request' }
  const check = SHAPES[msg.type]
  if (!check || !check(msg)) return { ok: false, code: 'bad_request' }
  if (msg.id !== undefined && !(typeof msg.id === 'string' || Number.isInteger(msg.id))) return { ok: false, code: 'bad_request' }
  if (typeof msg.id === 'string' && msg.id.length > 64) return { ok: false, code: 'bad_request' }
  return { ok: true, msg }
}

/** An uplink audio frame, or null when it is malformed. */
export function decodeUp(buf) {
  if (!Buffer.isBuffer(buf) || buf.length < 6 || buf[0] !== BIN_UP) return null
  const pcm = buf.subarray(5)
  if (pcm.length % 2 !== 0 || buf.length > MAX_AUDIO_FRAME_BYTES) return null
  return { epoch: buf.readUInt32BE(1), pcm }
}

export function encodeUp(epoch, pcm) {
  const head = Buffer.alloc(5)
  head[0] = BIN_UP
  head.writeUInt32BE(epoch >>> 0, 1)
  return Buffer.concat([head, Buffer.from(pcm)])
}

export function encodeDown(replyId, pcm) {
  const head = Buffer.alloc(5)
  head[0] = BIN_DOWN
  head.writeUInt32BE(replyId >>> 0, 1)
  return Buffer.concat([head, Buffer.from(pcm)])
}

export function decodeDown(buf) {
  if (!Buffer.isBuffer(buf) || buf.length < 5 || buf[0] !== BIN_DOWN) return null
  return { replyId: buf.readUInt32BE(1), pcm: buf.subarray(5) }
}

// ---------------------------------------------------------------- call screen (hub -> client display frames)
//
//   {type:'call.display', call_id, item:{id, kind, title, body?, url?}, at}   put one item on the call screen
//   {type:'call.display.clear', call_id, at}                                    clear the call screen
// Both are persisted (replayed on join); the hub keeps at most DISPLAY_MAX_ITEMS items per call.

export const DISPLAY_KINDS = Object.freeze(['markdown', 'url', 'image'])
export const DISPLAY_FRAME_TYPES = Object.freeze(['call.display', 'call.display.clear'])
export const DISPLAY_MAX_ITEMS = 5
export const DISPLAY_TITLE_MAX = 80
export const DISPLAY_BODY_MAX = 8000
export const DISPLAY_URL_MAX = 1000

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const CONTROL_CHARS = /[\u0000-\u001f\u007f-\u009f]/
const BODY_CONTROL = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f]/

/** True for a host a phone must never be pointed at: loopback, private, link-local, tailnet, internal names, IPv6 literals. */
export function isPrivateHost(hostname) {
  const host = String(hostname ?? '').toLowerCase().replace(/\.$/, '')
  if (!host || host.startsWith('[') || host.includes(':')) return true
  if (!host.includes('.')) return true
  if (/(^|\.)(localhost|local|internal|lan|home|corp|intranet|ts\.net|onion)$/.test(host)) return true
  const v4 = host.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/)
  if (v4) {
    const [a, b] = [Number(v4[1]), Number(v4[2])]
    return a === 0 || a === 10 || a === 127 || a >= 224 || (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254) || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) || (a === 192 && b === 0)
  }
  return /^[\d.]+$/.test(host)
}

/** `{ ok: true, url }` for an https URL without credentials on a public host, else `{ ok: false }`. */
export function validateDisplayUrl(value) {
  if (typeof value !== 'string' || value.length === 0 || value.length > DISPLAY_URL_MAX || /\s/.test(value) || CONTROL_CHARS.test(value)) return { ok: false }
  let parsed
  try {
    parsed = new URL(value)
  } catch {
    return { ok: false }
  }
  if (parsed.protocol !== 'https:' || parsed.username || parsed.password) return { ok: false }
  if (isPrivateHost(parsed.hostname)) return { ok: false }
  return { ok: true, url: value }
}

/**
 * Validate one display item strictly. `{ ok: true, item }` (rebuilt from the known fields only) or
 * `{ ok: false, code }` with a short code; the content is never echoed.
 */
export function validateDisplayItem(item) {
  if (!item || typeof item !== 'object' || Array.isArray(item)) return { ok: false, code: 'bad_item' }
  if (Object.keys(item).some((k) => !['id', 'kind', 'title', 'body', 'url'].includes(k))) return { ok: false, code: 'bad_item' }
  if (typeof item.id !== 'string' || !UUID.test(item.id)) return { ok: false, code: 'bad_id' }
  if (!DISPLAY_KINDS.includes(item.kind)) return { ok: false, code: 'bad_kind' }
  if (typeof item.title !== 'string' || item.title.trim().length === 0 || item.title.length > DISPLAY_TITLE_MAX || CONTROL_CHARS.test(item.title)) return { ok: false, code: 'bad_title' }
  const out = { id: item.id.toLowerCase(), kind: item.kind, title: item.title.trim() }
  if (item.kind === 'markdown') {
    if (item.url !== undefined) return { ok: false, code: 'bad_item' }
    if (typeof item.body !== 'string' || item.body.trim().length === 0 || item.body.length > DISPLAY_BODY_MAX || BODY_CONTROL.test(item.body)) return { ok: false, code: 'bad_body' }
    out.body = item.body
  } else {
    if (item.body !== undefined) return { ok: false, code: 'bad_item' }
    const url = validateDisplayUrl(item.url)
    if (!url.ok) return { ok: false, code: 'bad_url' }
    out.url = url.url
  }
  return { ok: true, item: out }
}

/** Schema check of a hub -> client display frame (used by tests and contract fixtures). */
export function validateDisplayFrame(frame) {
  if (!frame || typeof frame !== 'object' || !isCallId(frame.call_id) || !Number.isFinite(frame.at)) return false
  if (frame.type === 'call.display.clear') return true
  return frame.type === 'call.display' && validateDisplayItem(frame.item).ok
}

// ---------------------------------------------------------------- standby (hub -> client)
//
//   {type:'call.standby', call_id, on:boolean, at}   the bot listens only for a wake word (on) or is back to normal (off)
// Persisted and replayed: a joiner or taker gets the current state right after call.joined / call.taken.

export const STANDBY_FRAME_TYPES = Object.freeze(['call.standby'])

/** Schema check of a hub -> client standby frame (used by tests and contract fixtures). */
export function validateStandbyFrame(frame) {
  return Boolean(frame) && typeof frame === 'object' && frame.type === 'call.standby' && isCallId(frame.call_id) && typeof frame.on === 'boolean' && Number.isFinite(frame.at)
}
