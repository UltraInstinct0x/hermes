// A tiny raw RFC 6455 client for the wire tests (masked frames of any length, parses server frames).
import crypto from 'node:crypto'
import http from 'node:http'

export function maskedFrame(opcode, payload, { fin = true } = {}) {
  const data = Buffer.isBuffer(payload) ? payload : Buffer.from(payload)
  const mask = crypto.randomBytes(4)
  let head
  if (data.length < 126) head = Buffer.from([(fin ? 0x80 : 0) | opcode, 0x80 | data.length])
  else if (data.length < 65536) {
    head = Buffer.alloc(4)
    head[0] = (fin ? 0x80 : 0) | opcode
    head[1] = 0x80 | 126
    head.writeUInt16BE(data.length, 2)
  } else {
    head = Buffer.alloc(10)
    head[0] = (fin ? 0x80 : 0) | opcode
    head[1] = 0x80 | 127
    head.writeBigUInt64BE(BigInt(data.length), 2)
  }
  const masked = Buffer.from(data)
  for (let i = 0; i < masked.length; i += 1) masked[i] ^= mask[i % 4]
  return Buffer.concat([head, mask, masked])
}

/** Upgrade to `path` on 127.0.0.1:port with `headers`. Resolves `{ status, socket? , ... }`. */
export function connectRaw(port, headers = {}, path = '/call/ws') {
  return new Promise((resolve, reject) => {
    const req = http.request({
      host: '127.0.0.1',
      port,
      path,
      headers: { Connection: 'Upgrade', Upgrade: 'websocket', 'Sec-WebSocket-Version': '13', 'Sec-WebSocket-Key': crypto.randomBytes(16).toString('base64'), ...headers },
    })
    req.on('upgrade', (res, socket, head) => {
      const frames = []
      let buf = head
      const waiters = []
      const pump = () => {
        for (;;) {
          if (buf.length < 2) return
          let len = buf[1] & 0x7f
          let off = 2
          if (len === 126) {
            if (buf.length < 4) return
            len = buf.readUInt16BE(2)
            off = 4
          } else if (len === 127) {
            if (buf.length < 10) return
            len = Number(buf.readBigUInt64BE(2))
            off = 10
          }
          if (buf.length < off + len) return
          const frame = { opcode: buf[0] & 0x0f, data: Buffer.from(buf.subarray(off, off + len)) }
          buf = buf.subarray(off + len)
          frames.push(frame)
        }
      }
      socket.on('error', () => {})
      socket.on('data', (chunk) => {
        buf = Buffer.concat([buf, chunk])
        pump()
        for (const w of waiters.splice(0)) w()
      })
      pump()
      const client = {
        status: res.statusCode,
        socket,
        frames,
        sendJson: (obj) => socket.write(maskedFrame(0x1, JSON.stringify(obj))),
        sendText: (text) => socket.write(maskedFrame(0x1, text)),
        sendBinary: (b) => socket.write(maskedFrame(0x2, b)),
        json: () => frames.filter((f) => f.opcode === 0x1).map((f) => JSON.parse(f.data.toString('utf8'))),
        binary: () => frames.filter((f) => f.opcode === 0x2).map((f) => f.data),
        async waitFor(pred, ms = 2000) {
          const end = Date.now() + ms
          for (;;) {
            const hit = client.json().find(pred)
            if (hit) return hit
            if (Date.now() > end) throw new Error('timed out waiting for a frame')
            await new Promise((r) => {
              waiters.push(r)
              setTimeout(r, 25)
            })
          }
        },
        close: () => socket.destroy(),
      }
      resolve(client)
    })
    req.on('response', (res) => {
      res.resume()
      resolve({ status: res.statusCode, refused: true })
    })
    req.on('error', reject)
    req.end()
  })
}
