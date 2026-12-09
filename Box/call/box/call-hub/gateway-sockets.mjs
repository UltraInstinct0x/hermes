// box/call-hub/gateway-sockets.mjs: the production `connect(kind, profile)` for audio-pipeline.mjs:
// opens the gateway's STT or TTS socket on localhost with the Node built-in WebSocket client.
// The token only ever sits in the socket URL and is scrubbed from every message that leaves this module.

export const AUDIO_PATHS = Object.freeze({
  stt: '/api/audio/transcribe-stream',
  tts: '/api/audio/speak-stream',
})
const CONNECT_TIMEOUT_MS = 10_000

export function audioWsUrl(baseUrl, token, kind, profile) {
  const u = new URL(baseUrl)
  u.protocol = u.protocol === 'https:' ? 'wss:' : 'ws:'
  u.pathname = AUDIO_PATHS[kind]
  u.search = ''
  if (profile) u.searchParams.set('profile', profile)
  if (token) u.searchParams.set('token', token)
  return u.toString()
}

/** The minimal socket shape audio-pipeline uses, over a W3C-style WebSocket. */
function adapt(ws) {
  ws.binaryType = 'arraybuffer'
  return {
    send: (data) => ws.send(data),
    close: () => {
      try {
        ws.close()
      } catch {
        // already closed
      }
    },
    on(event, fn) {
      if (event === 'message') ws.addEventListener('message', (e) => fn(typeof e.data === 'string' ? e.data : Buffer.from(e.data), typeof e.data !== 'string'))
      else if (event === 'close') ws.addEventListener('close', () => fn())
      else if (event === 'error') ws.addEventListener('error', () => fn(new Error('socket error')))
    },
  }
}

export function createAudioConnector({ baseUrl, getToken, WebSocketImpl = globalThis.WebSocket, connectTimeoutMs = CONNECT_TIMEOUT_MS }) {
  return function connect(kind, profile) {
    const token = getToken()
    if (!token) return Promise.reject(new Error('no gateway token'))
    if (!AUDIO_PATHS[kind]) return Promise.reject(new Error('unknown audio kind'))
    return new Promise((resolve, reject) => {
      let settled = false
      const ws = new WebSocketImpl(audioWsUrl(baseUrl, token, kind, profile))
      const timer = setTimeout(() => {
        if (settled) return
        settled = true
        try {
          ws.close()
        } catch {
          // already closed
        }
        reject(new Error('the gateway did not answer in time'))
      }, connectTimeoutMs)
      timer.unref?.()
      ws.addEventListener('open', () => {
        if (settled) return
        settled = true
        clearTimeout(timer)
        resolve(adapt(ws))
      })
      const fail = () => {
        if (settled) return
        settled = true
        clearTimeout(timer)
        // the reason is deliberately generic: the URL (and so the token) must not travel in an error
        reject(new Error('the gateway audio socket could not be opened'))
      }
      ws.addEventListener('error', fail)
      ws.addEventListener('close', fail)
    })
  }
}
