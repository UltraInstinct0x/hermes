// box/call-hub/gateway-link.mjs: the hub's ONE JSON-RPC link to the Hermes gateway (localhost, with the
// gateway token). It reuses the vendored shared client (vendor/hermes-shared.mjs: JsonRpcGatewayClient,
// the same one the desktop uses: heartbeats, request ids, event replay by seq) and the shared reconnect
// supervisor from electron/runtime-core.mjs. Node's built-in WebSocket is the transport (no `ws` package).
//
// When the link drops, every call ends (`gateway_lost`): a gateway runtime session id does not survive a
// reconnect, exactly as the desktop's voice agent resets (`voiceAgent.reset(gatewayId)`).
import { createGatewayReconnector, wsUrlFor } from '../../electron/runtime-core.mjs'

/** Remove the token (raw, encoded, or as a `token=` query value) from text before it reaches a log. */
export function scrubToken(text, token) {
  let out = String(text ?? '').replace(/token=[^\s&"']+/gi, 'token=<redacted>')
  if (token) out = out.split(token).join('<redacted>').split(encodeURIComponent(token)).join('<redacted>')
  return out
}

/**
 * @param {object} o
 * @param {string} o.baseUrl                      for example http://127.0.0.1:19119
 * @param {() => string} o.getToken               read per connect (rotation); never logged
 * @param {new (opts: object) => object} o.ClientClass   JsonRpcGatewayClient (or a fake)
 * @param {(params: object) => void} o.onEvent
 * @param {(request: object) => boolean} o.onRequest
 * @param {() => void} o.onLost
 */
export function createGatewayLink({ baseUrl, getToken, ClientClass, onEvent, onRequest, onLost, socketFactory, log = () => {}, reconnectorOptions = {} }) {
  let client = null
  let live = false
  const key = 'gateway'

  async function connectOnce() {
    const token = getToken()
    if (!token) {
      log('gateway link: no gateway token available')
      return false
    }
    const next = new ClientClass({ requestIdPrefix: 'call-hub', replay: true, ...(socketFactory ? { socketFactory } : {}) })
    next.onEvent((params) => {
      if (client === next) onEvent(params)
    })
    next.onRequest((request) => (client === next ? onRequest(request) : false))
    next.onState((state) => {
      if (client !== next) return
      if (state === 'closed' || state === 'error') {
        client = null
        if (live) {
          live = false
          onLost()
        }
        reconnector.drop(key, state)
      }
    })
    client = next
    try {
      await next.connect(wsUrlFor(baseUrl, token))
      await next.request('profiles.list', {}, 15000)
    } catch (err) {
      if (client === next) client = null
      try {
        next.close()
      } catch {
        // already gone
      }
      log(`gateway link: connect failed (${scrubToken(err?.message ?? err, token)})`)
      return false
    }
    live = true
    return true
  }

  const reconnector = createGatewayReconnector({ connect: connectOnce, log: { info: (_s, m) => log(`gateway link: ${m}`) }, ...reconnectorOptions })

  return {
    /** Start (and keep) the link. Resolves true once live. */
    connect: () => reconnector.connectNow(key, 'start'),
    /** Delegates to the live client; rejects with a calm reason when there is none. */
    request(method, params, timeoutMs) {
      if (!client || !live) return Promise.reject(new Error('the gateway is not connected'))
      return client.request(method, params, timeoutMs)
    },
    get isLive() {
      return live
    },
    close() {
      reconnector.cancelAll()
      const c = client
      client = null
      live = false
      try {
        c?.close()
      } catch {
        // already gone
      }
    },
  }
}
