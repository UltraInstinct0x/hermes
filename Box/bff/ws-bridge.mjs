/**
 * Box/bff/ws-bridge.mjs — transparent WebSocket upgrade proxy.
 *
 * After the HTTP `Upgrade` handshake, a WebSocket connection is just framed
 * bytes over TCP. So instead of shipping a WS library (and its transitive tree)
 * to the box, the BFF performs BOTH handshakes itself and then pipes the two
 * sockets together verbatim. The client's masked frames arrive at the gateway
 * still masked (it is a client there too), and the gateway's unmasked frames go
 * back to the phone untouched — the framing is never reinterpreted.
 *
 * No extensions are negotiated (so no permessage-deflate surprises), which is
 * exactly what the browser accepts.
 */

import crypto from 'node:crypto'
import net from 'node:net'
import tls from 'node:tls'

export const WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'

export function acceptKey(clientKey) {
  return crypto.createHash('sha1').update(`${clientKey}${WS_GUID}`).digest('base64')
}

/** Header names the bridge owns; `extraHeaders` may never override them. */
const RESERVED_HEADERS = new Set(['host', 'upgrade', 'connection', 'origin', 'content-length', 'transfer-encoding'])
const HEADER_NAME = /^[A-Za-z0-9-]+$/

/** Extra upstream headers as lines. A name or value that could split the request (CR/LF) is dropped. */
function extraHeaderLines(extraHeaders) {
  const lines = []
  for (const [name, value] of Object.entries(extraHeaders ?? {})) {
    if (!HEADER_NAME.test(name) || name.toLowerCase().startsWith('sec-websocket-')) continue
    if (RESERVED_HEADERS.has(name.toLowerCase())) continue
    const text = String(value)
    if (/[\r\n\0]/.test(text)) continue
    lines.push(`${name}: ${text}`)
  }
  return lines
}

export function buildUpstreamRequest({ path, origin, hostHeader, extraHeaders }) {
  const lines = [
    `GET ${path} HTTP/1.1`,
    `Host: ${hostHeader}`,
    'Upgrade: websocket',
    'Connection: Upgrade',
    `Sec-WebSocket-Key: ${crypto.randomBytes(16).toString('base64')}`,
    'Sec-WebSocket-Version: 13',
  ]
  if (origin) lines.push(`Origin: ${origin}`)
  lines.push(...extraHeaderLines(extraHeaders))
  return `${lines.join('\r\n')}\r\n\r\n`
}

/** Find the end of the upstream HTTP response head in a buffer. */
export function findHeaderEnd(buffer) {
  const idx = buffer.indexOf('\r\n\r\n')
  return idx === -1 ? -1 : idx + 4
}

/** Open the upstream socket: TLS (verification ON, SNI = hostname) for a `tls` upstream, else plain TCP. */
export function defaultConnect(upstream) {
  if (!upstream.tls) return net.connect(upstream.port, upstream.host)
  const options = { host: upstream.host, port: upstream.port }
  // SNI must be a hostname: an IP literal is not a valid servername.
  const servername = upstream.servername ?? upstream.host
  if (!net.isIP(servername)) options.servername = servername
  if (upstream.ca) options.ca = upstream.ca
  return tls.connect(options)
}

/**
 * @param {object} args
 * @param {net.Socket} args.socket  the client socket (post-upgrade)
 * @param {Buffer} [args.head]      bytes already read past the client request
 * @param {object} args.upstream    {host, port, path, origin, hostHeader, tls?, servername?, ca?}
 * @param {function} [args.onError]
 * @param {function} [args.connectImpl] (upstream) => socket; defaults to tls.connect for a TLS
 *   upstream and net.connect otherwise. Certificate verification is never disabled.
 */
export function bridgeWebSocket({ req, socket, head, upstream, onError, connectImpl = defaultConnect }) {
  const clientKey = req.headers['sec-websocket-key']
  if (!clientKey) {
    socket.write('HTTP/1.1 400 Bad Request\r\n\r\n')
    socket.destroy()
    return
  }

  const upstreamSocket = connectImpl(upstream)
  if (upstream.lowLatency) {
    // Audio frames: no Nagle delay, and keepalive probes so a dead path is noticed behind the proxy.
    for (const s of [socket, upstreamSocket]) {
      s.setNoDelay?.(true)
      s.setKeepAlive?.(true, 30_000)
      // A peer that vanishes without a close frame is a closed call socket: tear the pair down at once.
      s.on('end', () => {
        socket.destroy()
        upstreamSocket.destroy()
      })
    }
  }
  let handshakeBuffer = Buffer.alloc(0)
  let upstreamReady = false

  const fail = (reason, status = '502 Bad Gateway') => {
    onError?.(reason)
    if (!upstreamReady) {
      try {
        socket.write(`HTTP/1.1 ${status}\r\n\r\n`)
      } catch {
        /* socket already gone */
      }
    }
    socket.destroy()
    upstreamSocket.destroy()
  }

  upstreamSocket.on(upstream.tls ? 'secureConnect' : 'connect', () => {
    upstreamSocket.write(
      buildUpstreamRequest({
        path: upstream.path,
        origin: upstream.origin,
        hostHeader: upstream.hostHeader,
        extraHeaders: upstream.extraHeaders,
      }),
    )
  })

  upstreamSocket.on('data', (chunk) => {
    if (upstreamReady) return // piping handles it
    handshakeBuffer = Buffer.concat([handshakeBuffer, chunk])
    const end = findHeaderEnd(handshakeBuffer)
    if (end === -1) return
    const headText = handshakeBuffer.subarray(0, end).toString('latin1')
    const rest = handshakeBuffer.subarray(end)
    const statusLine = headText.split('\r\n')[0] || ''
    if (!/ 101 /.test(statusLine)) {
      fail(`upstream refused upgrade: ${statusLine}`)
      return
    }
    upstreamReady = true
    socket.write(
      [
        'HTTP/1.1 101 Switching Protocols',
        'Upgrade: websocket',
        'Connection: Upgrade',
        `Sec-WebSocket-Accept: ${acceptKey(clientKey)}`,
        '',
        '',
      ].join('\r\n'),
    )
    if (head && head.length) upstreamSocket.write(head)
    if (rest && rest.length) socket.write(rest)
    socket.pipe(upstreamSocket)
    upstreamSocket.pipe(socket)
  })

  upstreamSocket.on('error', (err) => fail(`upstream error: ${err.message}`))
  socket.on('error', () => upstreamSocket.destroy())
  socket.on('close', () => upstreamSocket.destroy())
  upstreamSocket.on('close', () => socket.destroy())
}
