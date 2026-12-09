/**
 * fake-gateway.mjs - a fake Hermes JSON-RPC WebSocket gateway for cloud tests.
 *
 * Loopback only, dependency-free (hand-rolled RFC6455 codec, mirrors Box/bff/tests/helpers.mjs).
 * Frame shapes follow specs/S12-quality-evals.md section 4.3 (tui_gateway wire envelope).
 * The only credential here is the fixture token `sk-test-0000`.
 */
import http from 'node:http'
import net from 'node:net'
import crypto from 'node:crypto'

const WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
const SESSION_ID = '20261006_141128_d2c225'

const MESSAGES = [
  { role: 'user', text: 'hello', timestamp: 1759778000.0, row_id: 1 },
  { role: 'assistant', text: 'hi', timestamp: 1759778001.0, row_id: 2 },
]

export const FRAMES = {
  ok: (id, result) => ({ jsonrpc: '2.0', id, result }),
  err: (id, code, message, data) => ({
    jsonrpc: '2.0',
    id,
    error: data === undefined ? { code, message } : { code, message, data },
  }),
  event: (type, payload, { session_id = SESSION_ID, profile = 'hermesbot' } = {}) => ({
    jsonrpc: '2.0',
    method: 'event',
    params: { type, session_id, profile, payload },
  }),
  SESSION_HISTORY: { count: MESSAGES.length, messages: MESSAGES },
  SESSION_RESUME: {
    session_id: SESSION_ID,
    resumed: SESSION_ID,
    message_count: MESSAGES.length,
    messages: MESSAGES,
    info: {},
    running: false,
    status: 'idle',
    session_key: `agent:main:${SESSION_ID}`,
    started_at: 1759778000,
  },
  PROFILES_LIST: {
    profiles: [
      {
        name: 'hermesbot',
        path: '/fake/profiles/hermesbot',
        is_default: true,
        model: 'deepseek-v4.1-flash',
        provider: 'fake-provider',
        description: 'Fixture bot',
        display_name: 'Hermes Bot',
        has_avatar: true,
        ui_meta: {},
        ui_meta_revisions: {},
        previous_names: [],
      },
    ],
  },
  PROMPT_SUBMIT: { status: 'streaming' },
  SLASH_EXEC: { output: '(no output)' },
}

/**
 * Hand-written samples of the frames the real gateway sends that no fake route emits yet. They exist so
 * tests/contract-fixture-shape.test.mjs can hold every hand-written frame to the vendored contract.
 * Shapes follow the Hermes core: subagent.* always carries task_count and task_index
 * (tui_gateway/tool_progress.py), a server request always carries session_id (server_requests.py).
 */
FRAMES.SUBAGENT_START = FRAMES.event('subagent.start', { goal: 'x', task_count: 1, task_index: 0 })
FRAMES.SUBAGENT_COMPLETE = FRAMES.event('subagent.complete', {
  goal: 'x',
  task_count: 1,
  task_index: 0,
  subagent_id: 'c1',
  status: 'completed',
})
FRAMES.CLARIFY_REQUEST = {
  jsonrpc: '2.0',
  id: 'srq-2',
  method: 'clarify',
  params: { session_id: 'rt-1', questions: [{ qid: 'q0', question: 'Pick', choices: ['a'], multi_select: true }] },
}
FRAMES.APPROVAL_REQUEST = {
  jsonrpc: '2.0',
  id: 'srq-1',
  method: 'approval',
  params: { session_id: 'rt-1', request_id: 'appr-9', command: 'rm -rf /', allow_permanent: false },
}
FRAMES.REQUEST_CANCEL = FRAMES.event('request.cancel', { id: 'srq-1', method: 'clarify', reason: 'timeout' })
// The fork's human-request ledger (hermes branch feat/human-requests-ledger): who answered a request, and the
// explicit Bot Screen takeover. Shapes follow tui_gateway/human_requests.py::resolved_payload and
// tui_gateway/methods_display.py (display.take); the answerer identity is client_identity.ClientIdentity.as_wire().
FRAMES.REQUEST_RESOLVED = FRAMES.event('request.resolved', {
  id: 'srq-1',
  method: 'approval',
  kind: 'approval',
  session_id: 'rt-1',
  outcome: 'once',
  choice: 'once',
  answers: null,
  answered_by: { client_id: 'device:pairedPhone_01', label: "Owner's iPhone", kind: 'ios' },
  at: 1791000000.5,
})
FRAMES.DISPLAY_LEASE_TAKEN = FRAMES.event(
  'display.lease.taken',
  {
    profile_key: '/fake/profiles/hermesbot',
    lease: {
      holder: 'human',
      viewer_id: null,
      viewer_hash: '0123456789ab',
      since: 1791000000.0,
      epoch: 7,
      reason: '',
      client_id: 'desktop-main',
      label: 'Mac',
      forced: true,
      taken_from: "Owner's iPhone",
      watched: true,
    },
    taken_by: { client_id: 'desktop-main', label: 'Mac', kind: 'desktop' },
    taken_from: "Owner's iPhone",
    at: 1791000000.0,
  },
  { session_id: '' },
)

export function assertTranscriptShape(result) {
  if (!result || typeof result.count !== 'number') throw new Error('transcript: count must be a number')
  if (!Array.isArray(result.messages)) throw new Error('transcript: messages must be an array')
  for (const [i, m] of result.messages.entries()) {
    for (const key of ['role', 'text', 'timestamp', 'row_id']) {
      if (!(key in (m ?? {}))) throw new Error(`transcript: messages[${i}] is missing ${key}`)
    }
  }
}

// --- RFC6455 codec ---------------------------------------------------------

export function encodeFrame(text, { mask = false } = {}) {
  const data = Buffer.from(text, 'utf8')
  const len = data.length
  let header
  if (len < 126) header = Buffer.from([0x81, (mask ? 0x80 : 0) | len])
  else if (len < 65536) {
    header = Buffer.alloc(4)
    header[0] = 0x81
    header[1] = (mask ? 0x80 : 0) | 126
    header.writeUInt16BE(len, 2)
  } else {
    header = Buffer.alloc(10)
    header[0] = 0x81
    header[1] = (mask ? 0x80 : 0) | 127
    header.writeBigUInt64BE(BigInt(len), 2)
  }
  if (!mask) return Buffer.concat([header, data])
  const key = crypto.randomBytes(4)
  const masked = Buffer.from(data)
  for (let i = 0; i < masked.length; i++) masked[i] ^= key[i % 4]
  return Buffer.concat([header, key, masked])
}

/** Reads one frame from the front of buf. Returns { opcode, payload, used } or null when incomplete. */
export function decodeFrame(buf) {
  if (buf.length < 2) return null
  const opcode = buf[0] & 0x0f
  const masked = (buf[1] & 0x80) !== 0
  let len = buf[1] & 0x7f
  let offset = 2
  if (len === 126) {
    if (buf.length < 4) return null
    len = buf.readUInt16BE(2)
    offset = 4
  } else if (len === 127) {
    if (buf.length < 10) return null
    len = Number(buf.readBigUInt64BE(2))
    offset = 10
  }
  const maskLen = masked ? 4 : 0
  if (buf.length < offset + maskLen + len) return null
  const payload = Buffer.from(buf.subarray(offset + maskLen, offset + maskLen + len))
  if (masked) {
    const key = buf.subarray(offset, offset + 4)
    for (let i = 0; i < payload.length; i++) payload[i] ^= key[i % 4]
  }
  return { opcode, payload: payload.toString('utf8'), used: offset + maskLen + len }
}

function tokenMatches(given, expected) {
  const a = Buffer.from(String(given ?? ''))
  const b = Buffer.from(String(expected))
  return a.length === b.length && crypto.timingSafeEqual(a, b)
}

// --- server ----------------------------------------------------------------

function isObject(v) {
  return v !== null && typeof v === 'object' && !Array.isArray(v)
}

/** The reply frames for one parsed request. Pure, so tests can reason about it. */
function handleRequest(msg, emit) {
  if (!isObject(msg)) return [FRAMES.err(null, -32600, 'invalid request: expected an object')]
  const id = msg.id ?? null
  if (typeof msg.method !== 'string' || !msg.method) {
    return [FRAMES.err(id, -32600, 'invalid request: method must be a non-empty string')]
  }
  if (msg.params !== undefined && !isObject(msg.params)) {
    return [FRAMES.err(id, -32602, 'invalid params: expected an object')]
  }
  const params = msg.params ?? {}
  switch (msg.method) {
    case 'session.history':
      return [FRAMES.ok(id, FRAMES.SESSION_HISTORY)]
    case 'session.resume':
      if (!params.session_id) return [FRAMES.err(id, 4006, 'session_id required')]
      return [FRAMES.ok(id, FRAMES.SESSION_RESUME)]
    case 'profiles.list':
      return [FRAMES.ok(id, FRAMES.PROFILES_LIST)]
    case 'prompt.submit':
      emit([
        FRAMES.event('message.delta', { text: 'hi' }, { session_id: params.session_id, profile: params.profile }),
        FRAMES.event(
          'message.complete',
          { text: 'hi', status: 'complete', usage: {} },
          { session_id: params.session_id, profile: params.profile },
        ),
      ])
      return [FRAMES.ok(id, FRAMES.PROMPT_SUBMIT)]
    case 'slash.exec':
      return [FRAMES.ok(id, FRAMES.SLASH_EXEC)]
    default:
      return [FRAMES.err(id, -32601, `unknown method: ${msg.method}`)]
  }
}

export function createFakeGateway({ token = 'sk-test-0000', onFrame, emitAfterMs = 0 } = {}) {
  const frames = []
  const sockets = new Set()
  const timers = new Set()
  const server = http.createServer((req, res) => {
    res.writeHead(404, { 'content-type': 'application/json' })
    res.end('{"ok":false}')
  })

  const send = (socket, obj) => {
    if (socket.destroyed || !socket.writable) return
    try {
      socket.write(encodeFrame(JSON.stringify(obj)))
    } catch {
      /* client went away mid-emit */
    }
  }

  server.on('upgrade', (req, socket) => {
    const url = new URL(req.url, 'http://127.0.0.1')
    if (url.pathname !== '/api/ws' || !tokenMatches(url.searchParams.get('token'), token)) {
      socket.end('HTTP/1.1 401 Unauthorized\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
      return
    }
    const accept = crypto
      .createHash('sha1')
      .update(`${req.headers['sec-websocket-key']}${WS_GUID}`)
      .digest('base64')
    socket.write(
      `HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${accept}\r\n\r\n`,
    )
    sockets.add(socket)
    socket.on('close', () => sockets.delete(socket))
    socket.on('error', () => {})
    let pending = Buffer.alloc(0)
    socket.on('data', (chunk) => {
      pending = Buffer.concat([pending, chunk])
      for (;;) {
        const frame = decodeFrame(pending)
        if (!frame) return
        pending = pending.subarray(frame.used)
        if (frame.opcode === 0x8) return void socket.end()
        if (frame.opcode !== 0x1) continue
        let msg
        try {
          msg = JSON.parse(frame.payload)
        } catch {
          send(socket, FRAMES.err(null, -32700, 'parse error'))
          continue
        }
        frames.push(msg)
        onFrame?.(msg)
        const events = []
        for (const reply of handleRequest(msg, (e) => events.push(...e))) send(socket, reply)
        if (events.length) {
          const fire = () => events.forEach((e) => send(socket, e))
          if (emitAfterMs > 0) {
            const t = setTimeout(() => (timers.delete(t), fire()), emitAfterMs)
            timers.add(t)
          } else setImmediate(fire)
        }
      }
    })
  })

  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address()
      resolve({
        url: `ws://127.0.0.1:${port}`,
        port,
        frames,
        close() {
          return new Promise((done) => {
            for (const t of timers) clearTimeout(t)
            for (const s of sockets) s.destroy()
            server.close(() => done())
            server.closeAllConnections?.()
          })
        },
      })
    })
  })
}

// --- client ----------------------------------------------------------------

export function connectFakeGateway(url, { token = 'sk-test-0000' } = {}) {
  const target = new URL(url)
  const path = `/api/ws?token=${encodeURIComponent(token)}`
  return new Promise((resolve, reject) => {
    const socket = net.connect(Number(target.port), target.hostname)
    const frames = []
    const waiters = new Set()
    const responses = new Map()
    let cursor = 0
    let nextId = 1
    let buffer = Buffer.alloc(0)
    let upgraded = false

    const deliver = (msg) => {
      frames.push(msg)
      if (msg && msg.id != null && responses.has(msg.id)) {
        responses.get(msg.id)(msg)
        responses.delete(msg.id)
      }
      for (const w of [...waiters]) w()
    }

    socket.on('error', (e) => (upgraded ? undefined : reject(e)))
    socket.on('connect', () => {
      socket.write(
        `GET ${path} HTTP/1.1\r\nHost: ${target.host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n` +
          `Sec-WebSocket-Key: ${crypto.randomBytes(16).toString('base64')}\r\nSec-WebSocket-Version: 13\r\n\r\n`,
      )
    })
    socket.on('data', (chunk) => {
      buffer = Buffer.concat([buffer, chunk])
      if (!upgraded) {
        const end = buffer.indexOf('\r\n\r\n')
        if (end < 0) return
        const head = buffer.subarray(0, end).toString('utf8')
        buffer = buffer.subarray(end + 4)
        if (!head.startsWith('HTTP/1.1 101')) {
          socket.destroy()
          return reject(new Error(head.split('\r\n')[0]))
        }
        upgraded = true
        resolve(api)
      }
      for (;;) {
        const frame = decodeFrame(buffer)
        if (!frame) return
        buffer = buffer.subarray(frame.used)
        if (frame.opcode === 0x1) deliver(JSON.parse(frame.payload))
      }
    })

    const api = {
      frames,
      send(method, params) {
        const id = nextId++
        return new Promise((res, rej) => {
          const timer = setTimeout(() => rej(new Error(`no response to ${method}`)), 2000)
          responses.set(id, (msg) => (clearTimeout(timer), res(msg)))
          const frame = method === undefined ? { jsonrpc: '2.0', id } : { jsonrpc: '2.0', id, method, params }
          socket.write(encodeFrame(JSON.stringify(frame), { mask: true }))
        })
      },
      sendRaw(obj) {
        socket.write(encodeFrame(JSON.stringify(obj), { mask: true }))
      },
      next(predicate = () => true, timeoutMs = 1000) {
        return new Promise((res, rej) => {
          const check = () => {
            for (let i = cursor; i < frames.length; i++) {
              if (predicate(frames[i])) {
                cursor = i + 1
                waiters.delete(check)
                clearTimeout(timer)
                res(frames[i])
                return true
              }
            }
            return false
          }
          const timer = setTimeout(() => (waiters.delete(check), rej(new Error('next: timed out'))), timeoutMs)
          if (!check()) waiters.add(check)
        })
      },
      close() {
        return new Promise((done) => {
          socket.once('close', () => done())
          socket.destroy()
        })
      },
    }
  })
}
