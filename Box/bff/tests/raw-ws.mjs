/**
 * tests/raw-ws.mjs - a byte-exact WebSocket upstream and client for the bridge fidelity tests.
 * The upstream completes the handshake and then runs a script that writes raw frames; the client
 * records every byte after the 101 head, so a test can compare them with what was sent.
 */

import crypto from 'node:crypto'
import http from 'node:http'
import net from 'node:net'

import { WS_GUID } from './helpers.mjs'

/** An unmasked server frame with a Buffer payload (any opcode: 0x1 text, 0x2 binary, 0x8 close). */
export function serverFrame(opcode, payload) {
  const data = Buffer.isBuffer(payload) ? payload : Buffer.from(payload, 'utf8')
  const head =
    data.length < 126
      ? Buffer.from([0x80 | opcode, data.length])
      : Buffer.from([0x80 | opcode, 126, data.length >> 8, data.length & 0xff])
  return Buffer.concat([head, data])
}

/** A close frame carrying a status code and reason. */
export function closeFrame(code, reason = '') {
  const body = Buffer.alloc(2)
  body.writeUInt16BE(code)
  return serverFrame(0x8, Buffer.concat([body, Buffer.from(reason, 'utf8')]))
}

/** A masked client frame (payload under 126 bytes). */
export function clientFrame(opcode, payload) {
  const data = Buffer.from(payload)
  const mask = crypto.randomBytes(4)
  const masked = Buffer.from(data)
  for (let i = 0; i < masked.length; i++) masked[i] ^= mask[i % 4]
  return Buffer.concat([Buffer.from([0x80 | opcode, 0x80 | data.length]), mask, masked])
}

/** An upstream that upgrades any path and then calls `script(socket, record)` on every received chunk. */
export function createScriptedUpstream(script) {
  const seen = []
  const sockets = new Set()
  const server = http.createServer((_req, res) => res.end())
  server.on('upgrade', (req, socket) => {
    sockets.add(socket)
    socket.on('close', () => sockets.delete(socket))
    socket.on('error', () => {})
    const record = { url: req.url, headers: req.headers, received: Buffer.alloc(0) }
    seen.push(record)
    const accept = crypto.createHash('sha1').update(`${req.headers['sec-websocket-key']}${WS_GUID}`).digest('base64')
    socket.write(
      ['HTTP/1.1 101 Switching Protocols', 'Upgrade: websocket', 'Connection: Upgrade', `Sec-WebSocket-Accept: ${accept}`, '', ''].join('\r\n'),
    )
    socket.on('data', (chunk) => {
      record.received = Buffer.concat([record.received, chunk])
      script(socket, record)
    })
  })
  return {
    seen,
    listen: () => new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(server.address().port))),
    close: () =>
      new Promise((resolve) => {
        server.close(() => resolve())
        server.closeAllConnections?.()
        for (const socket of sockets) socket.destroy()
      }),
  }
}

/**
 * Connect, handshake, and collect every byte after the 101 head. Rejects with the status line for a
 * refused upgrade; for an accepted one resolves a handle with `send(buffer)`, `bytes()`, `closed`.
 */
export function rawWsClient(port, path, headers = {}) {
  return new Promise((resolve, reject) => {
    const socket = net.connect(port, '127.0.0.1')
    let buffer = Buffer.alloc(0)
    let body = Buffer.alloc(0)
    let upgraded = false
    let markClosed
    const closed = new Promise((r) => (markClosed = r))
    socket.on('connect', () =>
      socket.write(
        [
          `GET ${path} HTTP/1.1`,
          'Host: 127.0.0.1',
          'Upgrade: websocket',
          'Connection: Upgrade',
          `Sec-WebSocket-Key: ${crypto.randomBytes(16).toString('base64')}`,
          'Sec-WebSocket-Version: 13',
          ...Object.entries(headers).map(([k, v]) => `${k}: ${v}`),
          '',
          '',
        ].join('\r\n'),
      ),
    )
    socket.on('data', (chunk) => {
      if (upgraded) {
        body = Buffer.concat([body, chunk])
        return
      }
      buffer = Buffer.concat([buffer, chunk])
      const end = buffer.indexOf('\r\n\r\n')
      if (end === -1) return
      const firstLine = buffer.subarray(0, end).toString('latin1').split('\r\n')[0]
      body = buffer.subarray(end + 4)
      if (!/ 101 /.test(firstLine)) {
        socket.destroy()
        reject(new Error(`upgrade failed: ${firstLine}`))
        return
      }
      upgraded = true
      resolve({
        send: (bytes) => socket.write(bytes),
        bytes: () => body,
        closed,
        destroy: () => socket.destroy(),
      })
    })
    socket.on('close', () => markClosed(true))
    socket.on('error', (err) => {
      if (!upgraded) reject(err)
    })
  })
}

/** Poll until `predicate()` is true or the budget runs out. */
export async function waitFor(predicate, { timeoutMs = 2000, stepMs = 10 } = {}) {
  const until = Date.now() + timeoutMs
  while (Date.now() < until) {
    if (predicate()) return true
    await new Promise((r) => setTimeout(r, stepMs))
  }
  return predicate()
}
