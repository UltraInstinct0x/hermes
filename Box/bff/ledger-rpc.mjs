import { randomBytes } from 'node:crypto'
import http from 'node:http'
import https from 'node:https'

import { modeForFetchError } from './gateways.mjs'
import { acceptKey } from './ws-bridge.mjs'

const MAX_MESSAGE = 4 * 1024 * 1024

function clientFrame(opcode, payload) {
  const length = payload.length
  const extended = length < 126 ? 0 : 2
  const frame = Buffer.alloc(6 + extended + length)
  frame[0] = 0x80 | opcode
  frame[1] = 0x80 | (extended ? 126 : length)
  if (extended) frame.writeUInt16BE(length, 2)
  const start = 2 + extended
  const mask = randomBytes(4)
  mask.copy(frame, start)
  for (let i = 0; i < length; i++) frame[start + 4 + i] = payload[i] ^ mask[i % 4]
  return frame
}

function readFrames(socket, message, close) {
  let buffered = Buffer.alloc(0)
  let fragments = []
  let size = 0
  const decoder = new TextDecoder('utf-8', { fatal: true })
  return (chunk) => {
    buffered = Buffer.concat([buffered, chunk])
    while (buffered.length >= 2) {
      const fin = Boolean(buffered[0] & 0x80)
      const opcode = buffered[0] & 15
      if ((buffered[0] & 0x70) || (buffered[1] & 0x80)) throw new Error('invalid gateway frame')
      let length = buffered[1] & 127
      let offset = 2
      if (length >= 126) {
        offset = length === 126 ? 4 : 10
        if (buffered.length < offset) return
        if (offset === 10 && buffered.readUInt32BE(2) !== 0) throw new Error('gateway frame too large')
        length = offset === 4 ? buffered.readUInt16BE(2) : buffered.readUInt32BE(6)
      }
      if (length > MAX_MESSAGE || (opcode >= 8 && (!fin || length > 125))) throw new Error('invalid gateway frame')
      if (buffered.length < offset + length) return
      const payload = buffered.subarray(offset, offset + length)
      buffered = buffered.subarray(offset + length)
      if (opcode === 8) {
        const code = length >= 2 ? payload.readUInt16BE() : 0
        close([4401, 4403].includes(code) ? 'not_authorized' : 'error')
        return
      }
      if (opcode === 9) {
        socket.write(clientFrame(10, payload))
        continue
      }
      if (opcode === 10) continue
      if ((opcode !== 1 && opcode !== 0) || (opcode === 0) !== Boolean(fragments.length)) {
        throw new Error('invalid gateway message')
      }
      size += length
      if (size > MAX_MESSAGE) throw new Error('gateway message too large')
      fragments.push(payload)
      if (fin) {
        const data = JSON.parse(decoder.decode(Buffer.concat(fragments, size)))
        fragments = []
        size = 0
        if (message(data)) return
      }
    }
  }
}

function replyFor(frame) {
  if (frame.error?.code === -32601) return { status: 'unsupported' }
  const reason = frame.error?.data?.reason
  if (['permission_denied', 'profile_mismatch'].includes(reason)) return { status: 'not_authorized' }
  if (frame.error || !Object.hasOwn(frame, 'result')) return { status: 'error' }
  return { status: 'live', body: frame.result }
}

export function readLedgerRpc(entry, calls, { signal, ca }) {
  const url = new URL(`${entry.url.replace(/\/+$/, '')}/api/ws`)
  url.searchParams.set('token', entry.token)
  const tls = url.protocol === 'https:'
  const key = randomBytes(16).toString('base64')
  return new Promise((resolve) => {
    let request
    let socket
    let finished = false
    const replies = new Map()
    const finish = (status) => {
      if (finished) return
      finished = true
      signal.removeEventListener('abort', abort)
      socket?.destroy()
      request?.destroy()
      resolve(calls.map((_, i) => replies.get(i + 1) ?? { status }))
    }
    const abort = () => finish('offline')
    if (signal.aborted) return abort()
    signal.addEventListener('abort', abort, { once: true })
    request = (tls ? https : http).request(url, {
      // TLS uses the URL hostname, not the virtual Host header.
      ...(tls ? { servername: url.hostname, ca } : {}),
      headers: {
        Host: entry.host,
        Origin: `http://${entry.host}`,
        Connection: 'Upgrade',
        Upgrade: 'websocket',
        'Sec-WebSocket-Key': key,
        'Sec-WebSocket-Version': '13',
      },
    }, (response) => {
      const status = response.statusCode
      finish(status === 401 || status === 403 ? 'not_authorized' : status === 404 ? 'unsupported' : 'error')
    })
    request.once('error', (err) => finish(modeForFetchError(err)))
    request.once('upgrade', (response, upstream, head) => {
      socket = upstream
      socket.on('error', (err) => finish(modeForFetchError(err)))
      if (finished || response.headers['sec-websocket-accept'] !== acceptKey(key)
          || response.headers.upgrade?.toLowerCase() !== 'websocket'
          || response.headers['sec-websocket-extensions'] || response.headers['sec-websocket-protocol']) {
        socket.destroy()
        return finish('error')
      }
      const consume = readFrames(socket, (frame) => {
        if (frame?.jsonrpc !== '2.0' || !Number.isInteger(frame.id) || frame.id < 1
            || frame.id > calls.length || replies.has(frame.id)) return false
        replies.set(frame.id, replyFor(frame))
        if (replies.size !== calls.length) return false
        finish('error')
        return true
      }, finish)
      const onData = (chunk) => {
        try {
          consume(chunk)
        } catch {
          finish('error')
        }
      }
      socket.on('close', () => finish('error'))
      socket.on('data', onData)
      for (const [index, call] of calls.entries()) {
        const payload = Buffer.from(JSON.stringify({ jsonrpc: '2.0', id: index + 1, ...call }))
        socket.write(clientFrame(1, payload))
      }
      if (head.length) onData(head)
    })
    request.end()
  })
}
