// box/call-hub/audio-pipeline.mjs: drives the gateway's STT and TTS sockets for ONE call.
//
//   STT  /api/audio/transcribe-stream?profile=   {sample_rate}, binary s16le mono PCM, {eos:true}
//        -> {type:'partial', text} ... {type:'final', transcript, provider, ...}       (one socket per utterance)
//   TTS  /api/audio/speak-stream?profile=        {text, done:true}
//        -> {type:'start', sample_rate}, binary int16 PCM, {type:'end'}                (one socket per sentence)
//
// The same wire the desktop uses in electron/local-voice/hermes-voice-runtime.mjs (read from that file;
// the gateway side is read from the analysis only, never run). Sockets come from an injected
// `connect(kind, profile)` returning `{ send(data), close(), on(event, fn) }` with events `message`
// (data, isBinary), `close`, `error`. Tests pass fakes; production passes gateway-sockets.mjs.
import { readServerAlias } from '../../electron/local-voice/server-alias.mjs'
import { AUDIO_RATE } from './protocol.mjs'

export const REPLY_TIMEOUT_MS = 30_000

const defaultTimers = {
  setTimer: (fn, ms) => {
    const t = setTimeout(fn, ms)
    t.unref?.()
    return t
  },
  clearTimer: (h) => clearTimeout(h),
}

function parse(data, isBinary) {
  if (isBinary) return null
  try {
    return JSON.parse(String(data))
  } catch {
    return null
  }
}

/**
 * One utterance of recognition. `push` is fire-and-forget; `eos` asks for the final; `cancel` drops it
 * (closing the socket cancels it on the gateway). Resolves through `onFinal` or `onError`, exactly once.
 */
export function createSttUtterance({ connect, profile, sampleRate = AUDIO_RATE, onPartial = () => {}, onOpen = () => {}, onFinal, onError, replyTimeoutMs = REPLY_TIMEOUT_MS, now = Date.now, setTimer = defaultTimers.setTimer, clearTimer = defaultTimers.clearTimer }) {
  let sock = null
  let opening = false
  let ready = false
  let headerSent = false
  let eosAsked = false
  let done = false
  let heardAudio = false
  let timer = null
  const queue = []
  // what the utterance carried (counts and times only, never content): travels with the final so an empty one can be explained
  const heard = { frames: 0, bytes: 0, firstFrameAt: null, eosAt: null }
  const audioInfo = () => ({
    frames: heard.frames,
    bytes: heard.bytes,
    durationMs: Math.round((heard.bytes / 2 / sampleRate) * 1000),
    firstFrameAt: heard.firstFrameAt,
    eosAt: heard.eosAt,
  })

  const finish = (fn, value) => {
    if (done) return
    done = true
    if (timer !== null) clearTimer(timer)
    try {
      sock?.close()
    } catch {
      // already closed
    }
    fn?.(value)
  }

  function flush() {
    if (!ready || done) return
    if (!headerSent && (queue.length || eosAsked)) {
      sock.send(JSON.stringify({ sample_rate: sampleRate }))
      headerSent = true
    }
    while (queue.length) sock.send(queue.shift())
    if (eosAsked) {
      sock.send(JSON.stringify({ eos: true }))
      if (timer === null) timer = setTimer(() => finish(onError, 'the gateway did not return a transcript in time'), replyTimeoutMs)
    }
  }

  function open() {
    if (opening || sock) return
    opening = true
    Promise.resolve()
      .then(() => connect('stt', profile))
      .then(
        (s) => {
          if (done) {
            try {
              s.close()
            } catch {
              // already closed
            }
            return
          }
          sock = s
          s.on('message', (data, isBinary) => {
            const msg = parse(data, isBinary)
            if (!msg) return
            if (msg.type === 'partial') onPartial(String(msg.text ?? ''))
            else if (msg.type === 'final') {
              const alias = readServerAlias(msg)
              finish(onFinal, { text: String(msg.transcript ?? ''), raw: alias?.raw ?? null, provider: typeof msg.provider === 'string' ? msg.provider : null, audio: audioInfo() })
            } else if (msg.type === 'error') finish(onError, 'the gateway could not transcribe that')
          })
          s.on('close', () => finish(onError, 'the speech socket closed early'))
          s.on('error', () => finish(onError, 'the speech socket failed'))
          ready = true
          onOpen()
          flush()
        },
        () => finish(onError, 'the speech service is not reachable'),
      )
  }

  return {
    push(pcm) {
      if (done || eosAsked) return
      heardAudio = true
      heard.frames += 1
      heard.bytes += pcm.length
      heard.firstFrameAt ??= now()
      queue.push(Buffer.from(pcm))
      open()
      flush()
    },
    /** End of utterance. An utterance that heard no audio resolves with empty text, no socket. */
    eos() {
      if (done || eosAsked) return
      eosAsked = true
      heard.eosAt = now()
      if (!heardAudio) {
        finish(onFinal, { text: '', raw: null, provider: null, audio: audioInfo() })
        return
      }
      open()
      flush()
    },
    cancel() {
      done = true
      if (timer !== null) clearTimer(timer)
      try {
        sock?.close()
      } catch {
        // already closed
      }
    },
    get finished() {
      return done
    },
    get bytesQueued() {
      return queue.reduce((n, b) => n + b.length, 0)
    },
  }
}

/**
 * Sentences in, PCM out, one at a time and in order. `stop()` is the barge-in: it clears the queue and
 * closes the sentence in flight, and anything still arriving for it is ignored.
 */
export function createTtsSpeaker({ connect, profile, onStart, onChunk, onEnd, onError, replyTimeoutMs = REPLY_TIMEOUT_MS, setTimer = defaultTimers.setTimer, clearTimer = defaultTimers.clearTimer }) {
  let generation = 0
  let counter = 0
  let running = false
  let current = null
  const queue = []

  async function playOne(item) {
    const replyId = ++counter
    let sock
    try {
      sock = await connect('tts', profile)
    } catch {
      if (item.generation === generation) onError?.({ replyId, reason: 'the speech service is not reachable' })
      return
    }
    await new Promise((resolve) => {
      let ended = false
      let timer = null
      const end = (fn, value) => {
        if (ended) return
        ended = true
        if (timer !== null) clearTimer(timer)
        try {
          sock.close()
        } catch {
          // already closed
        }
        if (item.generation === generation) fn?.(value)
        resolve()
      }
      timer = setTimer(() => end(onError, { replyId, reason: 'the gateway did not finish speaking in time' }), replyTimeoutMs)
      item.abort = () => end(null)
      sock.on('message', (data, isBinary) => {
        if (item.generation !== generation) return end(null)
        if (isBinary) {
          onChunk?.(replyId, Buffer.from(data))
          return undefined
        }
        const msg = parse(data, false)
        if (!msg) return undefined
        if (msg.type === 'start') onStart?.({ replyId, sampleRate: Number(msg.sample_rate) || 24_000, text: item.text, tag: item.tag })
        else if (msg.type === 'end') end(onEnd, { replyId })
        else if (msg.type === 'fallback' || msg.type === 'error') end(onError, { replyId, reason: 'the gateway could not speak that' })
        return undefined
      })
      sock.on('close', () => end(onError, { replyId, reason: 'the speech socket closed early' }))
      sock.on('error', () => end(onError, { replyId, reason: 'the speech socket failed' }))
      try {
        sock.send(JSON.stringify({ text: item.text, done: true }))
      } catch {
        end(onError, { replyId, reason: 'the speech socket failed' })
      }
    })
  }

  async function pump() {
    if (running) return
    running = true
    try {
      while (queue.length) {
        const item = queue.shift()
        if (item.generation !== generation) continue
        current = item
        await playOne(item)
        current = null
      }
    } finally {
      running = false
    }
  }

  return {
    /** `tag` labels the line for the hub's logs and stats ('greeting'); it never reaches the gateway. */
    speak(text, tag = null) {
      const clean = String(text ?? '').trim()
      if (!clean) return
      queue.push({ text: clean, generation, abort: null, tag })
      void pump()
    },
    stop() {
      generation += 1
      queue.length = 0
      current?.abort?.()
    },
    get pending() {
      return queue.length + (running ? 1 : 0)
    },
  }
}

/** The part of `text` up to its last finished sentence ('' when there is none). Same rule as voice-agent's leadOf. */
function sentenceEnd(text) {
  let end = 0
  const re = /[.!?…]+(?=\s|$)|\n+/g
  for (let m = re.exec(text); m; m = re.exec(text)) end = m.index + m[0].length
  return end
}

/**
 * Turns the voice agent's growing `say` rows ({id, text, final}) into whole sentences for the TTS. A new
 * id starts a new stream; text only ever grows within one id (voice-agent relies on that too).
 */
export function createReplyStreamer({ speak }) {
  let id = null
  let spoken = 0
  let latest = ''
  return {
    update({ id: nextId, text, final }) {
      if (nextId !== id) {
        id = nextId
        spoken = 0
      }
      const full = String(text ?? '')
      latest = full
      if (full.length < spoken) return
      const end = final ? full.length : sentenceEnd(full)
      if (end > spoken) {
        speak(full.slice(spoken, end))
        spoken = end
      }
    },
    /** Speak what the current row has said so far but not finished a sentence of (a line that ends without punctuation yet). */
    flush() {
      if (id !== null && latest.length > spoken) {
        speak(latest.slice(spoken))
        spoken = latest.length
      }
    },
    reset() {
      id = null
      spoken = 0
      latest = ''
    },
  }
}
