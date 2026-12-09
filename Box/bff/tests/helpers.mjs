/**
 * tests/helpers.mjs — shared test utilities: a tiny HTTP client, a fake Hermes
 * gateway (REST + WS upgrade), and a minimal WebSocket frame codec.
 */

import http from 'node:http'
import https from 'node:https'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import net from 'node:net'
import crypto from 'node:crypto'

export const WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'

/** Minimal HTTP request returning { status, headers, text }. */
export function request(port, path, { method = 'GET', headers = {}, body } = {}) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: '127.0.0.1', port, path, method, headers }, (res) => {
      const chunks = []
      res.on('data', (c) => chunks.push(c))
      res.on('end', () =>
        resolve({ status: res.statusCode, headers: res.headers, text: Buffer.concat(chunks).toString('utf8') }),
      )
    })
    req.on('error', reject)
    if (body !== undefined) req.write(body)
    req.end()
  })
}

/**
 * A fake Hermes gateway: answers REST routes with canned JSON, records the
 * request headers it saw, and upgrades /api/ws to a JSON-RPC echo.
 */
export function createFakeGateway({
  token = 'TOKEN-UNDER-TEST',
  onRequest,
  onRpc,
  tls,
  profiles,
  requireToken = false,
  hang = false,
} = {}) {
  const seen = []
  const sockets = new Set()
  const makeServer = tls ? (handler) => https.createServer({ key: tls.key, cert: tls.cert }, handler) : http.createServer
  const server = makeServer((req, res) => {
    const chunks = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', () => {
      const record = {
        url: req.url,
        method: req.method,
        headers: req.headers,
        body: Buffer.concat(chunks).toString('utf8'),
      }
      seen.push(record)
      onRequest?.(record)
      if (hang) return // a sleeping machine: the request is accepted and never answered
      if (requireToken && req.headers['x-hermes-session-token'] !== token) {
        res.writeHead(401, { 'content-type': 'application/json' })
        res.end(JSON.stringify({ detail: 'Unauthorized' }))
        return
      }
      if (profiles && req.url.startsWith('/api/profiles')) {
        res.writeHead(200, { 'content-type': 'application/json' })
        res.end(JSON.stringify({ profiles }))
        return
      }
      if (req.url.startsWith('/api/fs/read-data-url')) {
        const body = JSON.stringify({ ok: true, dataUrl: 'data:image/png;base64,AAAA' })
        res.writeHead(200, { 'content-type': 'application/json' })
        res.end(body)
        return
      }
      const body = JSON.stringify({ ok: true, path: req.url })
      res.writeHead(200, { 'content-type': 'application/json' })
      res.end(body)
    })
  })

  server.on('upgrade', (req, socket) => {
    if (onRpc && requireToken && new URL(req.url, 'http://localhost').searchParams.get('token') !== token) {
      socket.end('HTTP/1.1 401 Unauthorized\r\n\r\n')
      return
    }
    const key = req.headers['sec-websocket-key']
    const accept = crypto.createHash('sha1').update(`${key}${WS_GUID}`).digest('base64')
    seen.push({ upgrade: true, url: req.url, headers: req.headers })
    socket.write(
      [
        'HTTP/1.1 101 Switching Protocols',
        'Upgrade: websocket',
        'Connection: Upgrade',
        `Sec-WebSocket-Accept: ${accept}`,
        '',
        '',
      ].join('\r\n'),
    )
    let inbox = Buffer.alloc(0)
    socket.on('data', (buf) => {
      if (onRpc) {
        inbox = Buffer.concat([inbox, buf])
        while (inbox.length >= 2) {
          const short = inbox[1] & 127
          const header = short < 126 ? 2 : short === 126 ? 4 : 10
          if (inbox.length < header) return
          const length = short < 126 ? short : short === 126 ? inbox.readUInt16BE(2) : Number(inbox.readBigUInt64BE(2))
          const end = header + ((inbox[1] & 128) ? 4 : 0) + length
          if (inbox.length < end) return
          const frame = decodeFrame(inbox.subarray(0, end))
          inbox = inbox.subarray(end)
          if (frame.opcode !== 1) continue
          const rpc = JSON.parse(frame.payload)
          const reply = onRpc(rpc, req)
          if (reply) socket.write(encodeFrame(JSON.stringify({ jsonrpc: '2.0', id: rpc.id, ...reply })))
        }
        return
      }
      let frame
      try {
        frame = decodeFrame(buf)
      } catch {
        return
      }
      if (!frame || frame.opcode !== 0x1) return
      let rpc
      try {
        rpc = JSON.parse(frame.payload)
      } catch {
        rpc = { raw: frame.payload }
      }
      const reply = JSON.stringify({ jsonrpc: '2.0', id: rpc.id, result: { echo: rpc.method, marker: 'GATEWAY-OK' } })
      socket.write(encodeFrame(reply))
    })
  })

  server.on('connection', (socket) => {
    sockets.add(socket)
    socket.on('close', () => sockets.delete(socket))
  })

  return {
    server,
    seen,
    token,
    listen() {
      return new Promise((resolve) => {
        server.listen(0, '127.0.0.1', () => resolve(server.address().port))
      })
    },
    close() {
      return new Promise((resolve) => {
        server.close(() => resolve())
        if (typeof server.closeAllConnections === 'function') server.closeAllConnections()
        // closeAllConnections() does not tear down upgraded (WebSocket) sockets,
        // so destroy every tracked socket explicitly or close() never resolves.
        for (const socket of sockets) socket.destroy()
      })
    },
  }
}

// --- WebSocket frame codec (client -> server must be masked) ---------------

export function encodeFrame(payload, { mask = false, opcode = 0x1 } = {}) {
  const data = Buffer.from(payload, 'utf8')
  const len = data.length
  let header
  if (len < 126) header = Buffer.from([0x80 | opcode, (mask ? 0x80 : 0) | len])
  else if (len < 65536) {
    header = Buffer.alloc(4)
    header[0] = 0x80 | opcode
    header[1] = (mask ? 0x80 : 0) | 126
    header.writeUInt16BE(len, 2)
  } else {
    header = Buffer.alloc(10)
    header[0] = 0x80 | opcode
    header[1] = (mask ? 0x80 : 0) | 127
    header.writeBigUInt64BE(BigInt(len), 2)
  }
  if (!mask) return Buffer.concat([header, data])
  const maskKey = crypto.randomBytes(4)
  const masked = Buffer.from(data)
  for (let i = 0; i < masked.length; i++) masked[i] ^= maskKey[i % 4]
  return Buffer.concat([header, maskKey, masked])
}

export function decodeFrame(buf) {
  const opcode = buf[0] & 0x0f
  const masked = (buf[1] & 0x80) !== 0
  let len = buf[1] & 0x7f
  let offset = 2
  if (len === 126) {
    len = buf.readUInt16BE(2)
    offset = 4
  } else if (len === 127) {
    len = Number(buf.readBigUInt64BE(2))
    offset = 10
  }
  let maskKey = null
  if (masked) {
    maskKey = buf.subarray(offset, offset + 4)
    offset += 4
  }
  let payload = buf.subarray(offset, offset + len)
  if (maskKey) {
    payload = Buffer.from(payload)
    for (let i = 0; i < payload.length; i++) payload[i] ^= maskKey[i % 4]
  }
  return { opcode, payload: payload.toString('utf8') }
}

/** Raw WS client: performs the handshake, returns a handle. */
export function wsConnect(port, path, headers = {}) {
  return new Promise((resolve, reject) => {
    const socket = net.connect(port, '127.0.0.1')
    const key = crypto.randomBytes(16).toString('base64')
    let buffer = Buffer.alloc(0)
    let upgraded = false
    const inbox = []
    const waiters = []

    socket.on('connect', () => {
      socket.write(
        [
          `GET ${path} HTTP/1.1`,
          'Host: 127.0.0.1',
          'Upgrade: websocket',
          'Connection: Upgrade',
          `Sec-WebSocket-Key: ${key}`,
          'Sec-WebSocket-Version: 13',
          ...Object.entries(headers).map(([k, v]) => `${k}: ${v}`),
          '',
          '',
        ].join('\r\n'),
      )
    })

    socket.on('data', (chunk) => {
      buffer = Buffer.concat([buffer, chunk])
      if (!upgraded) {
        const idx = buffer.indexOf('\r\n\r\n')
        if (idx === -1) return
        const head = buffer.subarray(0, idx).toString('latin1')
        buffer = buffer.subarray(idx + 4)
        if (!/ 101 /.test(head)) {
          reject(new Error(`upgrade failed: ${head.split('\r\n')[0]}`))
          socket.destroy()
          return
        }
        upgraded = true
        resolve({
          socket,
          send: (payload) => socket.write(encodeFrame(payload, { mask: true })),
          nextMessage: () =>
            new Promise((res2) => {
              if (inbox.length) res2(inbox.shift())
              else waiters.push(res2)
            }),
          close: () => socket.destroy(),
        })
      }
      while (buffer.length >= 2) {
        const opcode = buffer[0] & 0x0f
        let len = buffer[1] & 0x7f
        let offset = 2
        if (len === 126) {
          if (buffer.length < 4) return
          len = buffer.readUInt16BE(2)
          offset = 4
        } else if (len === 127) {
          if (buffer.length < 10) return
          len = Number(buffer.readBigUInt64BE(2))
          offset = 10
        }
        if (buffer.length < offset + len) return
        const payload = buffer.subarray(offset, offset + len).toString('utf8')
        buffer = buffer.subarray(offset + len)
        if (opcode === 0x1) {
          if (waiters.length) waiters.shift()(payload)
          else inbox.push(payload)
        }
      }
    })
    socket.on('error', reject)
  })
}

/** A gateway that accepts every connection and never answers (a sleeping Mac). */
export function createHangingGateway() {
  return createFakeGateway({ hang: true })
}

/**
 * A throwaway self-signed certificate for `localhost`, generated at test time with the system
 * `openssl` (no key material lives in the repo). Returns null when openssl is unavailable.
 */
export function generateSelfSignedCert(commonName = 'localhost') {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bff-tls-'))
  const keyFile = path.join(dir, 'key.pem')
  const certFile = path.join(dir, 'cert.pem')
  try {
    execFileSync(
      'openssl',
      ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', keyFile, '-out', certFile, '-days', '2', '-subj', `/CN=${commonName}`, '-addext', `subjectAltName=DNS:${commonName}`],
      { stdio: 'ignore' },
    )
    return { key: fs.readFileSync(keyFile, 'utf8'), cert: fs.readFileSync(certFile, 'utf8') }
  } catch {
    return null
  } finally {
    fs.rmSync(dir, { recursive: true, force: true })
  }
}

/** A fake gateway behind TLS; `cert` is the self-signed pair, and `ca` (its certificate) is what a client trusts. */
export function createFakeTlsGateway({ cert, ...options } = {}) {
  return createFakeGateway({ ...options, tls: cert })
}
