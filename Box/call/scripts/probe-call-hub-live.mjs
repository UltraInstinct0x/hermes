#!/usr/bin/env node
// LIVE probe for the call hub (S19 section 9, L1 to L3). NOT part of the cloud suite, never run by CI or by
// a cloud session: it talks to a real `hermes serve` and makes real model, STT and TTS calls (a few cents).
// `--dry-run` runs the same probe against in-memory fakes with no network at all; box/call-hub/tests/probe-live.test.mjs
// runs it on every CI pass so the probe itself cannot rot.
//
//   L1  does the gateway deliver `voice.delegate` to a voice session whose ONLY attached client is the hub,
//       opened with source "desktop" (spec Q2, the biggest live risk U3)? A hub call is opened through the
//       real client protocol, a work request is typed into it, and the probe waits for the delegation to
//       reach the (faked) bot chat.
//   L2  does the TTS socket stream PCM incrementally (U2)? One long sentence, chunk arrival times recorded.
//   L3  a STT/TTS socket round trip with short canned audio (U1): PCM in 20 ms frames, `eos`, partials and the
//       final, with first-partial and final latency. Canned audio is PCM16 mono 16 kHz from PROBE_CANNED_PCM,
//       or, when that is unset, the audio L2 got back from the TTS (resampled), so no audio file is needed.
//
// ISOLATION. The probe never touches the live voice profile or the live bot chat:
//   - the voice profile must be a throwaway copy (tests/probe-guard.mjs: not `hermesvoice`, named "test");
//   - it must reach a SEPARATE `hermes serve` for that copy (never port 9119, the live one);
//   - the bot's chat is faked in the probe (a guard around the gateway link answers the bot's profile rows,
//     resume and submit locally), and every other gateway request is refused unless it names the copy profile.
//
// HOW THE LEAD RUNS IT (also in box/call-hub/README.md, "Live checks"), from this repo on the Mac:
//   ssh oracle 'hermes profile create hermesvoice-test --no-skills --no-alias'   # once, skip if it exists
//   ssh oracle 'cp ~/.hermes/profiles/hermesvoice/{config.yaml,SOUL.md,profile.yaml,.env} ~/.hermes/profiles/hermesvoice-test/'
//   ssh oracle 'cp -r ~/.hermes/profiles/hermesvoice/plugins ~/.hermes/profiles/hermesvoice-test/'
//   ssh oracle 'nohup hermes -p hermesvoice-test serve --isolated --host 127.0.0.1 --port 9188 --skip-build >/tmp/probe-serve.log 2>&1 &'
//   ssh -N -L 19188:127.0.0.1:9188 oracle &
//   VOICE_PROBE_PROFILE=hermesvoice-test node scripts/probe-call-hub-live.mjs            # L1, L2, L3
//   VOICE_PROBE_PROFILE=hermesvoice-test node scripts/probe-call-hub-live.mjs --only L2,L3
//   (then stop the tunnel and the throwaway serve)
// Output: one line per step, then `RESULT {json}`. Exit 0 only when every selected check passed. The session
// token is read from the serve page and is never printed.
import { EventEmitter } from 'node:events'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { pathToFileURL } from 'node:url'

import { probeProfile } from '../tests/probe-guard.mjs'
import { createCallBrain } from '../box/call-hub/call-brain.mjs'
import { createSttUtterance, createTtsSpeaker } from '../box/call-hub/audio-pipeline.mjs'
import { createAudioConnector } from '../box/call-hub/gateway-sockets.mjs'
import { createHubServer, loadConfig } from '../box/call-hub/server.mjs'
import { encodeUp } from '../box/call-hub/protocol.mjs'

const BOT_KEY = 'oracle::probebot'
const BOT_PROFILE = 'probebot'
const LIVE_PORTS = new Set(['9119', '19119'])
const WORK_REQUEST = 'sunucudaki log dosyasinin son satirlarina bak'
const TTS_TEXT = 'Merhaba, ben Hermes Bot. Bu cumle sesin parca parca gelip gelmedigini olcmek icin biraz uzun tutuldu.'
const FRAME_MS = 20
const CHECKS = ['L1', 'L2', 'L3']

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

export function parseArgs(argv) {
  const out = { dryRun: false, only: [...CHECKS] }
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === '--dry-run') out.dryRun = true
    else if (argv[i] === '--only' && argv[i + 1]) out.only = argv[(i += 1)].split(',').map((s) => s.trim().toUpperCase()).filter((s) => CHECKS.includes(s))
    else throw new Error(`unknown argument: ${argv[i]} (use --dry-run, --only L1,L2,L3)`)
  }
  if (!out.only.length) throw new Error('--only needs at least one of L1, L2, L3')
  return out
}

/** Refuse anything that could reach the live voice service. Returns `{ profile, port }`. */
export function guardEnvironment(env) {
  const profile = probeProfile(env)
  const port = String(env.VOICE_PROBE_PORT || '19188')
  if (LIVE_PORTS.has(port)) throw new Error(`port ${port} is the live gateway: point the probe at the throwaway serve (default 19188).`)
  return { profile, port }
}

/** 16-bit PCM, linear resample from `from` to `to` Hz. */
export function resamplePcm16(buf, from, to) {
  if (from === to) return Buffer.from(buf)
  const src = new Int16Array(buf.buffer, buf.byteOffset, Math.floor(buf.length / 2))
  const n = Math.max(1, Math.floor((src.length * to) / from))
  const out = Buffer.alloc(n * 2)
  for (let i = 0; i < n; i += 1) {
    const pos = (i * from) / to
    const i0 = Math.min(src.length - 1, Math.floor(pos))
    const i1 = Math.min(src.length - 1, i0 + 1)
    out.writeInt16LE(Math.round(src[i0] + (src[i1] - src[i0]) * (pos - i0)), i * 2)
  }
  return out
}

/** The hub's view of the gateway, guarded: the bot's chat is faked, anything outside the copy profile is refused. */
export function guardGateway(real, { profile, submits }) {
  return {
    async request(method, params, timeoutMs) {
      const named = params?.profile
      if (named !== undefined && named !== profile && named !== BOT_PROFILE) throw new Error(`probe guard: refused ${method} for profile ${String(named).slice(0, 40)}`)
      if (method === 'profiles.list') {
        const list = await real.request(method, params, timeoutMs)
        const rows = (Array.isArray(list?.profiles) ? list.profiles : []).filter((p) => p?.name === profile)
        return { ...list, profiles: [...rows, { name: BOT_PROFILE, description: 'probe bot', canonical_session: { id: 'probe-bot-chat', title: 'Bot Chat', message_count: 0 } }] }
      }
      if (named === BOT_PROFILE) {
        if (method === 'session.resume') return { session_id: 'probe-bot-runtime', stored_session_id: 'probe-bot-chat', messages: [] }
        if (method === 'prompt.submit') {
          submits.push({ at: Date.now(), text: String(params?.text ?? '') })
          return { ok: true }
        }
        throw new Error(`probe guard: the fake bot chat does not answer ${method}`)
      }
      return real.request(method, params, timeoutMs)
    },
  }
}

/** A hub client over the real wire protocol (Node's built-in WebSocket, headers as the BFF would send). */
function connectClient({ port, secret, WebSocketImpl = globalThis.WebSocket }) {
  const events = []
  const pcm = []
  const ws = new WebSocketImpl(`ws://127.0.0.1:${port}/call/ws`, {
    headers: { 'x-hermes-hub-secret': secret, 'x-hermes-device': 'probe-device-01', 'x-hermes-device-kind': 'other', 'x-hermes-device-label': 'live probe' },
  })
  ws.binaryType = 'arraybuffer'
  ws.addEventListener('message', (e) => {
    const at = Date.now()
    if (typeof e.data === 'string') events.push({ at, ...JSON.parse(e.data) })
    else pcm.push({ at, bytes: e.data.byteLength })
  })
  const opened = new Promise((resolve, reject) => {
    ws.addEventListener('open', () => resolve())
    ws.addEventListener('error', () => reject(new Error('the hub socket could not be opened')))
  })
  const waitFor = async (pred, ms) => {
    const until = Date.now() + ms
    while (Date.now() < until) {
      const hit = events.find(pred)
      if (hit) return hit
      await sleep(50)
    }
    return null
  }
  return { ws, events, pcm, opened, waitFor, send: (obj) => ws.send(JSON.stringify(obj)), close: () => ws.close() }
}

/** L1: the real hub, one real voice session, a typed work request, and whether the delegation reaches the bot chat. */
async function checkL1(ctx) {
  const t0 = Date.now()
  const client = connectClient({ port: ctx.hubPort, secret: ctx.hubSecret })
  try {
    await client.opened
    if (!(await client.waitFor((f) => f.type === 'hello.ok', 5000))) return { status: 'fail', reason: 'no hello.ok from the hub' }
    client.send({ type: 'call.start', id: 'p1', bot_key: BOT_KEY, engine: 'free' })
    const started = await client.waitFor((f) => f.type === 'call.started' || (f.type === 'error' && f.id === 'p1'), 30000)
    if (started?.type !== 'call.started') return { status: 'fail', reason: `the call did not start (${started?.code ?? 'no answer'}); see the hub log lines above` }
    ctx.out(`L1  call ${started.call_id.slice(0, 8)} started as source "desktop" in ${Date.now() - t0} ms`)
    const typedAt = Date.now()
    client.send({ type: 'call.say_text', id: 'p2', call_id: started.call_id, text: WORK_REQUEST })
    const deadline = typedAt + ctx.delegateWaitMs
    while (Date.now() < deadline && !ctx.botSubmits.length) await sleep(100)
    const delegation = client.events.find((f) => f.type === 'call.delegation')
    client.send({ type: 'call.end', id: 'p3', call_id: started.call_id })
    if (!ctx.botSubmits.length) {
      return {
        status: 'fail',
        reason: 'no voice.delegate reached the hub within the wait. If the voice agent answered without tools, rerun once; if it persists the gateway does not deliver voice.delegate to a hub session: use the fallback in spec S19 section 12 Q2 (a plugin capability voice_hub).',
        sawDelegationRow: Boolean(delegation),
        spokeBack: ctx.pcmFrom(client).length > 0,
      }
    }
    return { status: 'pass', msToDelegation: ctx.botSubmits[0].at - typedAt, botSubmits: ctx.botSubmits.length, sawDelegationRow: Boolean(delegation), spokeBack: ctx.pcmFrom(client).length > 0 }
  } finally {
    client.close()
  }
}

/** L2: one TTS socket, one long sentence; are PCM chunks spread out before `end`? Keeps the audio for L3. */
async function checkL2(ctx) {
  const chunks = []
  let startedAt = 0
  let rate = 24_000
  const result = await new Promise((resolve) => {
    const speaker = createTtsSpeaker({
      connect: ctx.connectAudio,
      profile: ctx.profile,
      replyTimeoutMs: ctx.audioWaitMs,
      onStart: ({ sampleRate }) => {
        rate = sampleRate
        startedAt = Date.now()
      },
      onChunk: (_id, buf) => chunks.push({ at: Date.now(), buf }),
      onEnd: () => resolve({ ended: true, endAt: Date.now() }),
      onError: ({ reason }) => resolve({ ended: false, reason }),
    })
    speaker.speak(TTS_TEXT)
  })
  if (!result.ended) return { status: 'fail', reason: result.reason }
  const bytes = chunks.reduce((n, c) => n + c.buf.length, 0)
  const first = chunks[0]?.at ?? 0
  const last = chunks.at(-1)?.at ?? 0
  ctx.cannedFromTts = bytes ? resamplePcm16(Buffer.concat(chunks.map((c) => c.buf)), rate, 16_000) : null
  const spreadMs = last - first
  const beforeEndMs = result.endAt - first
  // Incremental = several chunks that arrive over time and the first one clearly before `end`.
  const incremental = chunks.length >= 2 && spreadMs >= 100 && beforeEndMs >= 100
  return {
    status: bytes ? 'pass' : 'fail',
    reason: bytes ? undefined : 'the TTS ended without any PCM',
    incremental,
    chunks: chunks.length,
    bytes,
    sampleRate: rate,
    audioSeconds: Number((bytes / 2 / rate).toFixed(2)),
    firstChunkMs: first - startedAt,
    spreadMs,
    totalMs: result.endAt - startedAt,
    verdict: incremental ? 'incremental: the hub can start playing while the gateway still synthesizes' : 'all at once: the hub forwards it fine, only first-audio latency is higher',
  }
}

/** L3: canned PCM through the STT socket, paced like a microphone, then eos. */
async function checkL3(ctx) {
  let pcm = null
  if (ctx.cannedPath) pcm = fs.readFileSync(ctx.cannedPath)
  else pcm = ctx.cannedFromTts
  if (!pcm || pcm.length < 3200) return { status: 'fail', reason: 'no canned audio: set PROBE_CANNED_PCM to a PCM16 mono 16 kHz file, or run L2 first' }
  const frameBytes = (16_000 * 2 * FRAME_MS) / 1000
  const sentAt = { eos: 0 }
  let firstPartialAt = 0
  const partials = []
  const outcome = await new Promise((resolve) => {
    const utterance = createSttUtterance({
      connect: ctx.connectAudio,
      profile: ctx.profile,
      replyTimeoutMs: ctx.audioWaitMs,
      onPartial: (text) => {
        if (!firstPartialAt) firstPartialAt = Date.now()
        partials.push(text)
      },
      onFinal: (final) => resolve({ ok: true, final }),
      onError: (reason) => resolve({ ok: false, reason }),
    })
    ;(async () => {
      const started = Date.now()
      for (let off = 0; off < pcm.length; off += frameBytes) {
        utterance.push(pcm.subarray(off, Math.min(pcm.length, off + frameBytes)))
        if (ctx.paceMs) await sleep(ctx.paceMs)
      }
      sentAt.eos = Date.now()
      sentAt.sendMs = sentAt.eos - started
      utterance.eos()
    })()
  })
  if (!outcome.ok) return { status: 'fail', reason: outcome.reason }
  const finalAt = Date.now()
  const text = outcome.final.text.trim()
  return {
    status: text ? 'pass' : 'fail',
    reason: text ? undefined : 'the STT final was empty',
    transcript: text.slice(0, 160),
    provider: outcome.final.provider,
    audioSeconds: Number((pcm.length / 2 / 16_000).toFixed(2)),
    firstPartialMsAfterAudioStart: firstPartialAt ? firstPartialAt - (sentAt.eos - sentAt.sendMs) : null,
    finalMsAfterEos: finalAt - sentAt.eos,
    partials: partials.length,
  }
}

/** The fake gateway of `--dry-run`: just enough of the voice session, and a "model" that delegates a work request. */
function dryGateway({ profile, getHub }) {
  let seq = 0
  return {
    async request(method, params) {
      if (method === 'profiles.list') return { profiles: [{ name: profile, description: 'dry run voice agent', canonical_session: { id: 'voice-stored', title: 'Bot Chat', message_count: 0 } }] }
      if (method === 'session.resume') return { session_id: `rt-${params.profile}`, stored_session_id: params.session_id, messages: [] }
      if (method === 'session.create') return { session_id: `rt-${params.profile}`, stored_session_id: `new-${params.profile}` }
      if (method === 'prompt.submit' && params.session_id === `rt-${profile}` && /log dosyas/.test(String(params.text))) {
        setTimeout(() => getHub().handleGatewayEvent({ type: 'voice.delegate', session_id: `rt-${profile}`, seq: ++seq, payload: { prompt: 'Sunucudaki log dosyasinin son satirlarina bak', delivery: 'summarize', kind: 'working', lang: 'tr' } }), 20)
      }
      return { ok: true }
    },
  }
}

/** In-memory audio sockets for `--dry-run`: TTS streams three chunks over time, STT answers partials and a final. */
function dryAudioConnector() {
  return async function connect(kind) {
    const sock = new EventEmitter()
    let closed = false
    sock.close = () => {
      if (closed) return
      closed = true
      sock.emit('close')
    }
    sock.send = (data) => {
      if (closed) return
      const isBinary = Buffer.isBuffer(data)
      const msg = isBinary ? null : JSON.parse(data)
      if (kind === 'tts' && msg?.text) {
        const tone = Buffer.alloc(9600) // 0.2 s at 24 kHz
        for (let i = 0; i < tone.length / 2; i += 1) tone.writeInt16LE(Math.round(8000 * Math.sin(i / 6)), i * 2)
        setTimeout(() => sock.emit('message', JSON.stringify({ type: 'start', sample_rate: 24000 }), false), 5)
        for (let i = 1; i <= 3; i += 1) setTimeout(() => !closed && sock.emit('message', tone, true), 70 * i)
        setTimeout(() => !closed && sock.emit('message', JSON.stringify({ type: 'end' }), false), 70 * 4 + 70)
      }
      if (kind === 'stt' && msg?.eos) {
        sock.emit('message', JSON.stringify({ type: 'partial', text: 'merhaba' }), false)
        setTimeout(() => !closed && sock.emit('message', JSON.stringify({ type: 'final', transcript: 'merhaba ben hermes bot', provider: 'dry-run' }), false), 10)
      }
    }
    return sock
  }
}

/** The serve page carries the session token; read it without ever printing it. */
async function readServeToken(port) {
  const html = await (await fetch(`http://127.0.0.1:${port}/`)).text()
  const token = /__HERMES_SESSION_TOKEN__\s*=\s*["']([^"']{8,})["']/.exec(html)?.[1]
  if (!token) throw new Error('no session token on the serve page (is the throwaway serve running and tunnelled?)')
  return token
}

/**
 * Run the selected checks. `argv` and `env` are injectable for the unit test; `out` receives human lines.
 * Returns `{ results, ok }` and never prints a secret.
 */
export async function runProbe({ argv = process.argv.slice(2), env = process.env, out = (line) => console.log(line), ClientClass } = {}) {
  const args = parseArgs(argv)
  const dry = args.dryRun
  const guard = dry ? { profile: 'hermesvoice-test', port: '0' } : guardEnvironment(env)
  const botSubmits = []
  const stateDir = fs.mkdtempSync(path.join(os.tmpdir(), 'call-hub-probe-'))
  const hubSecret = 'p'.repeat(48)
  let app = null
  const needsHub = args.only.includes('L1')
  let connectAudio = dry ? dryAudioConnector() : null
  let token = ''
  if (!dry) {
    token = await readServeToken(guard.port)
    const baseUrl = `http://127.0.0.1:${guard.port}`
    connectAudio = createAudioConnector({ baseUrl, getToken: () => token })
    if (needsHub) {
      const Client = ClientClass ?? (await import(pathToFileURL(path.join(path.dirname(new URL(import.meta.url).pathname), '..', 'vendor', 'hermes-shared.mjs')).href)).JsonRpcGatewayClient
      const config = { ...loadConfig({ HERMES_HOME: stateDir, HERMES_BOT_HUB_STATE_DIR: stateDir, HERMES_BOT_HUB_GATEWAY_URL: baseUrl }), port: 0, gatewayId: 'oracle', gatewayToken: token, voiceAgents: { [BOT_KEY]: guard.profile } }
      app = createHubServer({
        config,
        secret: hubSecret,
        ClientClass: Client,
        connectAudio,
        log: (line) => out(`hub  ${line}`),
        brainFactory: ({ botKey, voiceProfile, ledger, sinks, identity }) =>
          createCallBrain({ botKey, voiceProfile, gateway: guardGateway(app.link, { profile: guard.profile, submits: botSubmits }), ledger, sinks, identity, log: { info: (m) => out(`brain ${m}`), warn: (m) => out(`brain ${m}`) } }),
      })
    }
  } else if (needsHub) {
    const config = { ...loadConfig({ HERMES_HOME: stateDir, HERMES_BOT_HUB_STATE_DIR: stateDir }), port: 0, gatewayId: 'oracle', voiceAgents: { [BOT_KEY]: guard.profile } }
    const fake = dryGateway({ profile: guard.profile, getHub: () => app.hub })
    app = createHubServer({
      config,
      secret: hubSecret,
      connectAudio,
      log: () => {},
      brainFactory: ({ botKey, voiceProfile, ledger, sinks, identity }) =>
        createCallBrain({ botKey, voiceProfile, gateway: guardGateway(fake, { profile: guard.profile, submits: botSubmits }), ledger, sinks, identity, log: {} }),
    })
  }
  const addr = app ? await app.listen(0) : null
  const ctx = {
    out,
    profile: guard.profile,
    hubPort: addr?.port,
    hubSecret,
    botSubmits,
    connectAudio,
    cannedPath: env.PROBE_CANNED_PCM || '',
    cannedFromTts: null,
    paceMs: dry ? 0 : FRAME_MS,
    audioWaitMs: dry ? 3000 : 30_000,
    delegateWaitMs: dry ? 3000 : 120_000,
    pcmFrom: (client) => client.pcm,
  }
  out(`probe: ${dry ? 'DRY RUN (in-memory fakes, no network)' : `profile ${guard.profile} on 127.0.0.1:${guard.port}`}; checks ${args.only.join(', ')}`)
  const runners = { L1: checkL1, L2: checkL2, L3: checkL3 }
  const results = {}
  try {
    for (const id of CHECKS.filter((c) => args.only.includes(c))) {
      try {
        results[id] = await runners[id](ctx)
      } catch (err) {
        results[id] = { status: 'fail', reason: String(err?.message ?? err).replace(token || '\0', '<redacted>').slice(0, 300) }
      }
      out(`${id}  ${results[id].status.toUpperCase()}  ${JSON.stringify(results[id])}`)
    }
  } finally {
    await app?.close()
    fs.rmSync(stateDir, { recursive: true, force: true })
  }
  const ok = Object.values(results).every((r) => r.status === 'pass')
  out(`RESULT ${JSON.stringify({ dryRun: dry, ok, results })}`)
  return { results, ok }
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === new URL(import.meta.url).pathname
if (isMain) {
  runProbe().then(
    ({ ok }) => process.exit(ok ? 0 : 1),
    (err) => {
      console.error(`probe refused or failed: ${String(err?.message ?? err)}`)
      process.exit(2)
    },
  )
}
