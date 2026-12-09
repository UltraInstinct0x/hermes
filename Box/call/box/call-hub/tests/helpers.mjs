// box/call-hub/tests/helpers.mjs: fakes for the hub tests. No real audio, no network, no real clock.
import { EventEmitter } from 'node:events'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { createCallBrain } from '../call-brain.mjs'
import { createCallHub } from '../hub.mjs'
import { createFillerPicker, poolsFromJson } from '../../../electron/voice-fillers.mjs'
import { encodeUp } from '../protocol.mjs'
import { createStore } from '../store.mjs'

/** A controllable clock: `now()`, injectable timers, and `advance(ms)` that fires what is due, in order. */
export function createClock(start = 1_700_000_000_000) {
  let t = start
  let nextId = 1
  const timers = new Map()
  return {
    now: () => t,
    setTimer(fn, ms) {
      const id = nextId++
      timers.set(id, { at: t + ms, fn })
      return id
    },
    clearTimer(id) {
      timers.delete(id)
    },
    advance(ms) {
      const end = t + ms
      for (;;) {
        const due = [...timers.entries()].filter(([, v]) => v.at <= end).sort((a, b) => a[1].at - b[1].at)[0]
        if (!due) break
        timers.delete(due[0])
        t = Math.max(t, due[1].at)
        due[1].fn()
      }
      t = end
    },
    get pending() {
      return timers.size
    },
  }
}

/** A client connection as the hub sees it. `frames` holds every JSON frame sent, `binary` every PCM frame. */
let connCounter = 0
export function fakeConn(clientId, { kind = 'ios', label = `${clientId} phone` } = {}) {
  const conn = {
    id: `c${++connCounter}`,
    clientId,
    kind,
    label,
    frames: [],
    binary: [],
    closed: null,
    bufferedAmount: 0,
    sendJson(obj) {
      conn.frames.push(JSON.parse(JSON.stringify(obj)))
    },
    sendBinary(buf) {
      conn.binary.push(Buffer.from(buf))
    },
    close(code, reason) {
      conn.closed = { code, reason }
    },
    of: (type) => conn.frames.filter((f) => f.type === type),
    last: (type) => conn.frames.filter((f) => f.type === type).at(-1),
    clear() {
      conn.frames.length = 0
      conn.binary.length = 0
    },
  }
  return conn
}

/** A fake gateway audio socket. `script` decides how the gateway answers; `sent` records what the hub wrote. */
export function fakeAudioNetwork() {
  const sockets = []
  const net = {
    sockets,
    /** how a new socket reacts to messages: ({kind, sock, msg}) => void; set per test */
    onClientMessage: () => {},
    failConnect: false,
    connect(kind, profile) {
      if (net.failConnect) return Promise.reject(new Error('no route'))
      const sock = new EventEmitter()
      sock.kind = kind
      sock.profile = profile
      sock.sent = []
      sock.closed = false
      sock.send = (data) => {
        const isBinary = Buffer.isBuffer(data)
        sock.sent.push(isBinary ? data : JSON.parse(data))
        net.onClientMessage({ kind, sock, msg: isBinary ? data : JSON.parse(data), isBinary })
      }
      sock.close = () => {
        if (sock.closed) return
        sock.closed = true
        sock.emit('close')
      }
      sock.serverSend = (obj) => sock.emit('message', JSON.stringify(obj), false)
      sock.serverBinary = (buf) => sock.emit('message', Buffer.from(buf), true)
      sockets.push(sock)
      return Promise.resolve(sock)
    },
  }
  // the STT socket answers a final once it sees eos; the TTS socket streams one chunk per text
  net.onClientMessage = ({ kind, sock, msg }) => {
    if (kind === 'stt' && msg?.eos) {
      const sent = sock.sent.filter((m) => Buffer.isBuffer(m)).length
      sock.serverSend({ type: 'final', transcript: sock.transcript ?? net.transcript ?? `heard ${sent} frames`, provider: 'zipformer' })
    }
    if (kind === 'tts' && msg?.text) {
      sock.serverSend({ type: 'start', sample_rate: 24000 })
      sock.serverBinary(Buffer.from([1, 0, 2, 0]))
      sock.serverSend({ type: 'end' })
    }
  }
  return net
}

/** Wait for queued promise callbacks (the hub and the pipelines are promise-driven). */
export async function settle(n = 8) {
  for (let i = 0; i < n; i += 1) await new Promise((resolve) => setImmediate(resolve))
}

export function tmpDir(prefix = 'call-hub-') {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix))
}

/** PCM of `frames` 20 ms frames (320 samples each) as one uplink message for `epoch`. */
export const pcmFrame = (epoch, samples = 320) => encodeUp(epoch, Buffer.alloc(samples * 2, 1))

/** A scripted gateway: records requests, answers the methods the voice agent and brain use. */
export function fakeGateway({ voiceDesc = 'voice agent' } = {}) {
  const calls = []
  const gw = {
    calls,
    failMethods: new Set(),
    failBotSubmit: false,
    botCanonical: true,
    request(method, params) {
      calls.push({ method, params })
      if (method === 'prompt.submit' && gw.failBotSubmit && params.session_id === 'rt-hermesbot') return Promise.reject(new Error('bot chat unavailable'))
      if (gw.failMethods.has(method)) return Promise.reject(new Error(`${method} failed`))
      switch (method) {
        case 'profiles.list':
          return Promise.resolve({
            profiles: [
              { name: 'hermesvoice', description: voiceDesc, canonical_session: { id: 'voice-stored', title: 'Bot Chat', message_count: 0 } },
              { name: 'hermesbot', description: 'bot', canonical_session: gw.botCanonical ? { id: 'bot-stored', title: 'Bot Chat', message_count: 0 } : null },
            ],
          })
        case 'session.resume':
          return Promise.resolve({ session_id: `rt-${params.profile}`, stored_session_id: params.session_id, messages: [] })
        case 'session.create':
          return Promise.resolve({ session_id: `rt-${params.profile}`, stored_session_id: `new-${params.profile}` })
        default:
          return Promise.resolve({ ok: true })
      }
    },
    submits: () => calls.filter((c) => c.method === 'prompt.submit' && c.params.session_id === 'rt-hermesbot'),
    voicePrompts: () => calls.filter((c) => c.method === 'prompt.submit' && c.params.session_id === 'rt-hermesvoice'),
  }
  return gw
}

/** A hub wired like production but with fakes: real call brain over a fake gateway, fake audio sockets, fake clock. */
export function buildHub({ gateway = fakeGateway(), audio = fakeAudioNetwork(), clock = createClock(), dir = tmpDir(), hubOptions = {}, brainFactory, voiceAgents = { 'oracle::hermesbot': 'hermesvoice' }, greetingPools = null } = {}) {
  const logs = []
  const store = createStore({ dir, now: clock.now })
  let n = 0
  // no pools by default: the existing tests never hear a greeting; the greeting tests pass pools
  const greeting = greetingPools ? { picker: createFillerPicker({ pools: poolsFromJson(greetingPools), rand: () => 0 }) } : null
  const hub = createCallHub({
    store,
    gatewayId: 'oracle',
    voiceAgents,
    connectAudio: audio.connect,
    brainFactory:
      brainFactory ??
      (({ botKey, voiceProfile, ledger, sinks, identity, opener }) =>
        createCallBrain({ botKey, voiceProfile, gateway, ledger, sinks, identity, opener, greeting, now: clock.now, setTimer: clock.setTimer, clearTimer: clock.clearTimer, log: { info: (m) => logs.push(m), warn: (m) => logs.push(m) } })),
    now: clock.now,
    setTimer: clock.setTimer,
    clearTimer: clock.clearTimer,
    makeId: () => `00000000-0000-4000-8000-${String(++n).padStart(12, '0')}`,
    log: (m) => logs.push(String(m)),
    ...hubOptions,
  })
  return { hub, gateway, audio, clock, store, dir, logs }
}

/** Start a free call as `conn` and return its call id. */
export async function startFreeCall(h, conn, botKey = 'oracle::hermesbot') {
  h.hub.attach(conn)
  await h.hub.handleMessage(conn, { type: 'call.start', id: 'start', bot_key: botKey, engine: 'free' })
  await settle()
  return conn.last('call.started')?.call_id
}
