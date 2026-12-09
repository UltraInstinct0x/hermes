import { createHash, randomBytes, randomUUID, timingSafeEqual } from 'node:crypto'
import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import { validateSealedPush } from './sealed-push-validation.mjs'

const HOST = '127.0.0.1'
const MAX_BODY = 8192
const MAX_INSTALLATIONS = 1024
const MINUTE = 60_000
const HOUR = 60 * MINUTE
const DAY = 24 * HOUR
const ID = /^inst_[A-Za-z0-9_-]{22}$/
const SECRET = /^[A-Za-z0-9_-]{43}$/
const HASH = /^[a-f0-9]{64}$/
const STATE_FILE = 'sealed-push-installations.json'
const PROXY_HEADERS = ['forwarded', 'via', 'tailscale-user-login', 'tailscale-user-name', 'x-relay-proxy']
const digest = (value) => createHash('sha256').update(value).digest()

export function resolveSealedPushRelay(env, { log = () => {} } = {}) {
  const port = String(env.BFF_SEALED_PUSH_PORT ?? '').trim()
  if (!port) return null
  if (!/^\d{1,5}$/.test(port) || Number(port) < 1 || Number(port) > 65535) {
    log('sealed push relay disabled: configure a valid loopback port')
    return null
  }
  return { port: Number(port) }
}

function loadInstallations(file) {
  let raw
  try {
    if (fs.statSync(file).size > MAX_INSTALLATIONS * 110) throw new Error('installation store too large')
    raw = JSON.parse(fs.readFileSync(file, 'utf8'))
  } catch (error) {
    if (error.code === 'ENOENT') return new Map()
    throw error
  }
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new Error('invalid installation store')
  const entries = Object.entries(raw)
  if (entries.length > MAX_INSTALLATIONS || entries.some(([id, hash]) => !ID.test(id) || typeof hash !== 'string' || !HASH.test(hash)))
    throw new Error('invalid installation store')
  return new Map(entries)
}

function saveInstallations(file, entries) {
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 })
  const tmp = file + '.' + randomUUID()
  try {
    fs.writeFileSync(tmp, JSON.stringify(Object.fromEntries(entries)), { mode: 0o600, flag: 'wx' })
    fs.renameSync(tmp, file)
  } finally {
    fs.rmSync(tmp, { force: true })
  }
}

function take(counter, now, window, limit) {
  const bucket = Math.floor(now / window)
  if (counter.bucket !== bucket) Object.assign(counter, { bucket, count: 0 })
  if (counter.count >= limit) return false
  counter.count++
  return true
}

function json(res, status, value, extra) {
  const body = JSON.stringify(value)
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8', 'content-length': Buffer.byteLength(body),
    'cache-control': 'no-store', ...extra,
  })
  res.end(body)
}

async function boundedJson(req) {
  if (Number(req.headers['content-length']) > MAX_BODY) throw new Error('body too large')
  const chunks = []
  let size = 0
  for await (const chunk of req.iterator({ destroyOnReturn: false })) {
    size += chunk.length
    if (size > MAX_BODY) throw new Error('body too large')
    chunks.push(chunk)
  }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'))
}

export function directLocal(req) {
  const { host } = req.headers
  const { localPort, remoteAddress } = req.socket
  const validHost = host === HOST + ':' + localPort || (localPort === 80 && host === HOST)
  return remoteAddress === HOST && validHost &&
    !req.headers.origin && !PROXY_HEADERS.some((header) => header in req.headers) &&
    !Object.keys(req.headers).some((header) => header.startsWith('x-forwarded-') || header.startsWith('sec-fetch-'))
}

function authenticated(req, installations) {
  const id = req.headers['x-hermes-installation']
  const secret = /^Bearer ([A-Za-z0-9_-]+)$/i.exec(req.headers.authorization ?? '')?.[1]
  if (typeof id !== 'string' || !ID.test(id) || !SECRET.test(secret ?? '')) return null
  const hash = installations.get(id)
  return hash && timingSafeEqual(digest(secret), Buffer.from(hash, 'hex')) ? id : null
}

export function createSealedPushRelay({ topics, stateDir, send, now = Date.now, log = () => {} }) {
  const allowed = new Set(topics.filter((topic) => !topic.endsWith('.voip') && !topic.endsWith('.push-type.liveactivity')))
  const file = path.join(stateDir, STATE_FILE)
  const registrations = {}
  const quotas = new Map()
  const installations = loadInstallations(file)

  function register(res) {
    if (installations.size >= MAX_INSTALLATIONS || !take(registrations, now(), HOUR, 20)) {
      json(res, 429, { error: 'too many registrations; try again later' })
      return
    }
    const id = 'inst_' + randomBytes(16).toString('base64url')
    const secret = randomBytes(32).toString('base64url')
    const updated = new Map(installations).set(id, digest(secret).toString('hex'))
    saveInstallations(file, updated)
    installations.set(id, updated.get(id))
    json(res, 201, { installation_id: id, secret })
  }

  async function handle(req, res) {
    if (!directLocal(req)) return json(res, 403, { error: 'local relay only' })
    if (req.method === 'GET' && req.url === '/health') return json(res, 200, { ok: true })
    const registerPath = req.method === 'POST' && req.url === '/v1/installations'
    if (!registerPath && (req.method !== 'POST' || req.url !== '/v1/push')) return json(res, 404, { error: 'not found' })
    const id = registerPath ? null : authenticated(req, installations)
    if (!registerPath && !id) return json(res, 401, { error: 'unknown installation' })
    let body
    try {
      body = await boundedJson(req)
    } catch {
      return json(res, 400, { error: 'body must be JSON of at most 8 KB' }, { connection: 'close' })
    }
    if (registerPath) {
      if (!body || typeof body !== 'object' || Array.isArray(body)) return json(res, 400, { error: 'body must be a JSON object' })
      return register(res)
    }
    const checked = validateSealedPush(body, allowed)
    if (!checked.push) return json(res, 400, { error: checked.error })
    if (!quotas.has(id)) quotas.set(id, { minute: {}, day: {} })
    const { minute, day } = quotas.get(id)
    const at = now()
    const limited = !take(minute, at, MINUTE, 120) ? 'minute' : !take(day, at, DAY, 5000) ? 'day' : null
    if (limited) return json(res, 429, { error: 'rate limit (' + limited + ')' }, { 'retry-after': limited === 'minute' ? '60' : '3600' })
    const result = await send(checked.push)
    if (!result.status) return json(res, 502, { error: "couldn't reach APNs" })
    return json(res, 200, { status: result.status, reason: result.reason || undefined, apns_id: result.apnsId || undefined })
  }

  const server = http.createServer({ headersTimeout: 10_000, requestTimeout: 15_000 }, (req, res) => {
    void handle(req, res).catch(() => {
      log('sealed push relay request failed')
      if (!res.headersSent) json(res, 502, { error: 'relay unavailable' })
    })
  })
  return {
    get address() { return server.address() },
    listen(port) {
      return new Promise((resolve, reject) => {
        server.once('error', reject)
        server.listen(port, HOST, () => {
          server.off('error', reject)
          resolve(server.address())
        })
      })
    },
    close() {
      return new Promise((resolve) => {
        server.close(() => resolve())
        server.closeAllConnections()
      })
    },
  }
}
