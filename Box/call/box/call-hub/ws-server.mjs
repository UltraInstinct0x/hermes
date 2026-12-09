// box/call-hub/ws-server.mjs: a small RFC 6455 server endpoint (Node builtins only).
//
// Why hand-rolled: the box services here ship with no node_modules (the BFF is dependency-free and does
// its own handshakes, see Box/bff/ws-bridge.mjs). The hub needs a real WebSocket SERVER for its clients,
// which the BFF never had. It supports exactly what the protocol needs: text and binary messages,
// fragmentation, ping/pong, close, a hard payload cap, and no extensions (so no permessage-deflate).
// The client side of the gateway links uses Node's built-in WebSocket client instead.
import crypto from 'node:crypto'
import { EventEmitter } from 'node:events'

export const WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
const OP = { CONT: 0x0, TEXT: 0x1, BINARY: 0x2, CLOSE: 0x8, PING: 0x9, PONG: 0xa }

export function acceptKey(clientKey) {
  return crypto.createHash('sha1').update(`${clientKey}${WS_GUID}`).digest('base64')
}

/** An unmasked server frame. */
export function encodeFrame(opcode, payload = Buffer.alloc(0)) {
  const data = Buffer.isBuffer(payload) ? payload : Buffer.from(payload)
  let head
  if (data.length < 126) head = Buffer.from([0x80 | opcode, data.length])
  else if (data.length < 65536) {
    head = Buffer.alloc(4)
    head[0] = 0x80 | opcode
    head[1] = 126
    head.writeUInt16BE(data.length, 2)
  } else {
    head = Buffer.alloc(10)
    head[0] = 0x80 | opcode
    head[1] = 127
    head.writeBigUInt64BE(BigInt(data.length), 2)
  }
  return Buffer.concat([head, data])
}

/**
 * Complete the upgrade on `socket` and return the connection, or null after refusing it.
 * Events: `message` (data: Buffer | string, isBinary), `close` (code), `pong`.
 */
export function acceptWebSocket(req, socket, head, { maxPayload = 128 * 1024 } = {}) {
  const key = req.headers['sec-websocket-key']
  const upgrade = String(req.headers.upgrade ?? '').toLowerCase()
  if (!key || upgrade !== 'websocket' || req.headers['sec-websocket-version'] !== '13') {
    socket.write('HTTP/1.1 400 Bad Request\r\n\r\n')
    socket.destroy()
    return null
  }
  socket.write(
    ['HTTP/1.1 101 Switching Protocols', 'Upgrade: websocket', 'Connection: Upgrade', `Sec-WebSocket-Accept: ${acceptKey(key)}`, '', ''].join('\r\n'),
  )
  return new WsConnection(socket, head, maxPayload)
}

class WsConnection extends EventEmitter {
  constructor(socket, head, maxPayload) {
    super()
    this.socket = socket
    this.maxPayload = maxPayload
    this.buffer = Buffer.alloc(0)
    this.fragments = []
    this.fragmentBytes = 0
    this.fragmentOpcode = 0
    this.closed = false
    this.closeSent = false
    socket.on('data', (chunk) => this.#onData(chunk))
    socket.on('end', () => socket.destroy()) // a peer that vanished (the BFF tore its side down): close now
    socket.on('close', () => this.#finish(1006))
    socket.on('error', () => this.#finish(1006))
    if (head?.length) queueMicrotask(() => this.#onData(head))
  }

  get bufferedAmount() {
    return this.socket.writableLength
  }

  sendText(text) {
    this.#write(OP.TEXT, Buffer.from(String(text), 'utf8'))
  }

  sendBinary(buf) {
    this.#write(OP.BINARY, buf)
  }

  ping() {
    this.#write(OP.PING, Buffer.alloc(0))
  }

  close(code = 1000, reason = '') {
    if (this.closeSent || this.closed) return
    this.closeSent = true
    const body = Buffer.alloc(2)
    body.writeUInt16BE(code)
    this.#write(OP.CLOSE, Buffer.concat([body, Buffer.from(String(reason).slice(0, 100), 'utf8')]), true)
    // give the peer a moment to echo the close, then drop the socket
    const t = setTimeout(() => this.terminate(), 2000)
    t.unref?.()
  }

  terminate() {
    this.socket.destroy()
    this.#finish(1006)
  }

  #write(opcode, payload, force = false) {
    if (this.closed || (this.closeSent && !force)) return
    try {
      this.socket.write(encodeFrame(opcode, payload))
    } catch {
      this.terminate()
    }
  }

  #finish(code) {
    if (this.closed) return
    this.closed = true
    this.emit('close', code)
  }

  #fail(code) {
    this.close(code)
    this.#finish(code)
    this.socket.end() // flush the close frame; the close timer destroys the socket if the peer lingers
  }

  #onData(chunk) {
    if (this.closed) return
    this.buffer = this.buffer.length ? Buffer.concat([this.buffer, chunk]) : chunk
    for (;;) {
      const frame = this.#readFrame()
      if (frame === null) return
      if (frame === false) return
      this.#onFrame(frame)
      if (this.closed) return
    }
  }

  /** One frame off the buffer, null when incomplete, false after a protocol failure. */
  #readFrame() {
    const b = this.buffer
    if (b.length < 2) return null
    const fin = (b[0] & 0x80) !== 0
    const rsv = b[0] & 0x70
    const opcode = b[0] & 0x0f
    const masked = (b[1] & 0x80) !== 0
    let len = b[1] & 0x7f
    let offset = 2
    if (rsv !== 0 || !masked) {
      this.#fail(1002)
      return false
    }
    if (len === 126) {
      if (b.length < 4) return null
      len = b.readUInt16BE(2)
      offset = 4
    } else if (len === 127) {
      if (b.length < 10) return null
      const big = b.readBigUInt64BE(2)
      if (big > BigInt(this.maxPayload)) {
        this.#fail(1009)
        return false
      }
      len = Number(big)
      offset = 10
    }
    if (len > this.maxPayload) {
      this.#fail(1009)
      return false
    }
    if (opcode >= 0x8 && (len > 125 || !fin)) {
      this.#fail(1002)
      return false
    }
    if (b.length < offset + 4 + len) return null
    const mask = b.subarray(offset, offset + 4)
    const data = Buffer.from(b.subarray(offset + 4, offset + 4 + len))
    for (let i = 0; i < data.length; i += 1) data[i] ^= mask[i % 4]
    this.buffer = b.subarray(offset + 4 + len)
    return { fin, opcode, data }
  }

  #onFrame({ fin, opcode, data }) {
    switch (opcode) {
      case OP.PING:
        this.#write(OP.PONG, data)
        return
      case OP.PONG:
        this.emit('pong')
        return
      case OP.CLOSE: {
        const code = data.length >= 2 ? data.readUInt16BE(0) : 1005
        this.close(code === 1005 ? 1000 : code)
        this.#finish(code)
        this.socket.end()
        return
      }
      case OP.TEXT:
      case OP.BINARY:
        if (this.fragments.length) return this.#fail(1002)
        this.fragmentOpcode = opcode
        break
      case OP.CONT:
        if (!this.fragments.length) return this.#fail(1002)
        break
      default:
        return this.#fail(1002)
    }
    this.fragments.push(data)
    this.fragmentBytes += data.length
    if (this.fragmentBytes > this.maxPayload) return this.#fail(1009)
    if (!fin) return undefined
    const whole = Buffer.concat(this.fragments)
    const isBinary = this.fragmentOpcode === OP.BINARY
    this.fragments = []
    this.fragmentBytes = 0
    this.emit('message', isBinary ? whole : whole.toString('utf8'), isBinary)
    return undefined
  }
}
