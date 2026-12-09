/**
 * Box/bff/apns-push.mjs: APNs push wiring for the BFF (S22). Config, the loopback intake secret, the client,
 * the registry and the planner behind one object the server calls.
 *
 * DISABLED unless all four of BFF_APNS_KEY_FILE, BFF_APNS_KEY_ID, BFF_APNS_TEAM_ID and BFF_APNS_TOPIC are set:
 * then every `/bff/push/apns/*` route and the intake answer 404 and nothing is created on disk, so merging
 * this changes nothing until the owner configures it. Key material, tokens and the intake secret never reach
 * a log line.
 */

import crypto from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { createApnsClient } from './apns-client.mjs'
import { createApnsRegistry, ENVIRONMENTS } from './apns-registry.mjs'
import { createPushPlanner, normalizeEvent } from './push-planner.mjs'

export const INTAKE_PATH = '/bff/internal/push-event'
export const INTAKE_SECRET_HEADER = 'x-hermes-push-secret'
const PROBE_EVERY_MS = 60_000
const TICK_EVERY_MS = 15_000
const TEST_MAX_PER_MIN = 6
const REGISTER_MAX_PER_MIN = 60
const WINDOW_MS = 60_000
const ID_10 = /^[A-Za-z0-9]{10}$/
const BUNDLE_ID = /^[A-Za-z0-9.-]{3,155}$/

/**
 * `BFF_APNS_KEY_FILE`, `BFF_APNS_KEY_ID`, `BFF_APNS_TEAM_ID`, `BFF_APNS_TOPIC` (the bundle id) enable it;
 * `BFF_APNS_ENV` (`sandbox` | `production`, default production) is the environment a registration gets when it
 * names none; `BFF_APNS_INTAKE_SECRET_FILE` defaults to `<stateDir>/push-intake-secret`.
 * `BFF_APNS_TOPICS` (comma separated bundle ids) lists the OTHER apps of the same team a VoIP registration may name
 * as its `topic` (e.g. a second iPhone app); `BFF_APNS_TOPIC` is always allowed and stays the default.
 */
export function resolveApns(env = process.env, { log = () => {}, stateDir } = {}) {
  const keyFile = String(env.BFF_APNS_KEY_FILE ?? '').trim()
  const keyId = String(env.BFF_APNS_KEY_ID ?? '').trim()
  const teamId = String(env.BFF_APNS_TEAM_ID ?? '').trim()
  const topic = String(env.BFF_APNS_TOPIC ?? '').trim()
  if (!keyFile && !keyId && !teamId && !topic) return { enabled: false }
  if (!keyFile || !keyId || !teamId || !topic) {
    log('[bff] ERROR: APNs needs BFF_APNS_KEY_FILE, BFF_APNS_KEY_ID, BFF_APNS_TEAM_ID and BFF_APNS_TOPIC together; push stays disabled.')
    return { enabled: false }
  }
  if (!ID_10.test(keyId) || !ID_10.test(teamId) || !BUNDLE_ID.test(topic)) {
    log('[bff] ERROR: BFF_APNS_KEY_ID and BFF_APNS_TEAM_ID are 10 characters and BFF_APNS_TOPIC is a bundle id; push stays disabled.')
    return { enabled: false }
  }
  const asked = String(env.BFF_APNS_ENV ?? '').trim().toLowerCase()
  if (asked && !ENVIRONMENTS.includes(asked)) log('[bff] ERROR: BFF_APNS_ENV must be sandbox or production; using production.')
  const extraTopics = String(env.BFF_APNS_TOPICS ?? '').split(',').map((t) => t.trim()).filter(Boolean)
  if (extraTopics.some((t) => !BUNDLE_ID.test(t))) log('[bff] ERROR: BFF_APNS_TOPICS holds a value that is not a bundle id; that value is ignored.')
  return {
    enabled: true,
    keyFile,
    keyId,
    teamId,
    topic,
    topics: [...new Set([topic, ...extraTopics.filter((t) => BUNDLE_ID.test(t))])],
    environment: ENVIRONMENTS.includes(asked) ? asked : 'production',
    exactIdLockScreenAnswers: env.BFF_APNS_EXACT_ID_LOCK_SCREEN_ANSWERS === '1',
    neoOnlyRequests: env.BFF_APNS_REQUESTS_NEO_ONLY === '1',
    intakeSecretFile: String(env.BFF_APNS_INTAKE_SECRET_FILE ?? '').trim() || path.join(stateDir ?? path.join(os.homedir(), '.hermes', 'runtime', 'bff'), 'push-intake-secret'),
  }
}

/** The shared secret for the loopback intake: an existing 0600 file, else a fresh one. */
export function ensureIntakeSecret(file) {
  try {
    const existing = fs.readFileSync(file, 'utf8').trim()
    if (existing.length >= 32) return existing
  } catch {
    // not there yet
  }
  const secret = crypto.randomBytes(32).toString('hex')
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 })
  fs.writeFileSync(file, `${secret}\n`, { mode: 0o600 })
  fs.chmodSync(file, 0o600)
  return secret
}

function timingSafeEqual(a, b) {
  const x = Buffer.from(String(a))
  const y = Buffer.from(String(b))
  return x.length === y.length && crypto.timingSafeEqual(x, y)
}

function createWindowLimiter(now, max) {
  const hits = new Map()
  return (key) => {
    const at = now()
    const recent = (hits.get(key) ?? []).filter((t) => at - t < WINDOW_MS)
    if (recent.length >= max) {
      hits.set(key, recent)
      return false
    }
    recent.push(at)
    hits.set(key, recent)
    return true
  }
}

/**
 * @param {object} o
 * @param {ReturnType<typeof resolveApns>} o.config
 * @param {string} o.stateDir
 * @param {() => Array<{ id: string, mode: string, label: string }> | Promise<Array>} [o.probe] gateway probe (the BFF's roster probe)
 * @param {() => boolean} [o.presenceFresh]
 */
export function createApnsPush({ config, stateDir, probe, presenceFresh, log = () => {}, now = Date.now, authorityFor, setTimer, clearTimer, client: injectedClient, liveHandles }) {
  if (!config?.enabled) return { enabled: false, start() {}, close() {}, reloadKey() {}, devicePresence() {}, runningBots: () => [], speakingBots: () => [], runningDetail: () => [], botStates: () => ({}) }

  const client =
    injectedClient ??
    createApnsClient({ keyFile: config.keyFile, keyId: config.keyId, teamId: config.teamId, topic: config.topic, authorityFor, now, log })
  const registry = createApnsRegistry({ stateDir, defaultEnvironment: config.environment, allowedTopics: config.topics ?? [config.topic], now })
  if (liveHandles) {
    const swept = registry.sweep(liveHandles())
    if (swept) log(`apns registry: ${swept} record(s) of removed devices dropped`)
  }
  const planner = createPushPlanner({ client, registry, defaultTopic: config.topic, presenceFresh, now, setTimer, clearTimer, log, exactIdLockScreenAnswers: config.exactIdLockScreenAnswers, neoOnlyRequests: config.neoOnlyRequests })
  const secret = ensureIntakeSecret(config.intakeSecretFile)
  const testLimit = createWindowLimiter(now, TEST_MAX_PER_MIN)
  const registerLimit = createWindowLimiter(now, REGISTER_MAX_PER_MIN)
  let known = null // gateway id -> mode, from the last probe
  const timers = []

  async function runProbe() {
    if (!probe || !registry.all().some((r) => r.prefs?.alwaysOn)) return
    let rows
    try {
      rows = await probe()
    } catch {
      return
    }
    if (!Array.isArray(rows)) return
    const next = new Map(rows.map((r) => [r.id, r.mode]))
    const changes = []
    if (known) {
      for (const r of rows) {
        const before = known.get(r.id)
        if (before && before !== r.mode) changes.push(r.mode === 'live' ? `${r.label} is back online` : `${r.label} went offline`)
      }
    }
    known = next
    planner.setGateways({ online: rows.filter((r) => r.mode === 'live').length, total: rows.length, changes })
  }

  return {
    enabled: true,
    registry,
    planner,
    client,
    environment: config.environment,

    /** Loopback intake: does the presented secret match? */
    secretMatches: (presented) => typeof presented === 'string' && timingSafeEqual(presented, secret),

    /** Validate and apply one event from the plugin or the call hub. */
    async intake(raw) {
      const parsed = normalizeEvent(raw)
      if (!parsed.ok) return parsed
      await planner.handle(parsed.event)
      return { ok: true }
    },

    register(handle, body) {
      if (!registerLimit(handle)) return { ok: false, reason: 'rate_limited' }
      const result = registry.register(handle, body)
      if (!result.ok) return result
      const activityKind = body?.activity?.kind ?? null
      void planner.onRegistered(handle, { activityKind })
      return { ok: true }
    },

    unregister(handle, part) {
      return registry.unregister(handle, part)
    },

    /** The device's own registration facts: booleans and counts only, never a token. */
    status(handle) {
      const record = registry.get(handle)
      const kinds = Object.values(record?.activities ?? {}).map((a) => a.kind)
      return {
        ok: true,
        enabled: true,
        environment: record?.environment ?? config.environment,
        registered: {
          deviceToken: Boolean(record?.deviceToken),
          pushToStart: Object.keys(record?.pushToStart ?? {}).length > 0,
          pushToStartKinds: Object.keys(record?.pushToStart ?? {}),
          base: kinds.includes('base'),
          requests: kinds.includes('requests'),
        },
        prefs: record?.prefs ?? { alwaysOn: false, approvals: false, call: false, notifications: false },
        baseDismissedByUser: Boolean(record?.baseDismissedByUser),
        lastPushAt: record?.lastPushAt ?? null,
        lastPushKind: record?.lastPushKind ?? null,
        lastPushStatus: record?.lastPushStatus ?? null,
        keyLoaded: client.hasKey !== false,
      }
    },

    async test(handle) {
      if (!testLimit(handle)) return { ok: false, reason: 'rate_limited' }
      return planner.sendTest(handle)
    },

    /** S25: a phone's presence beat names its device: in front it drives its own bubble, away the box takes over. */
    devicePresence: (handle, active) => planner.setForeground(handle, active),
    runningBots: () => planner.runningBots(),
    speakingBots: () => planner.speakingBots(),
    runningDetail: () => planner.runningDetail(),
    botStates: () => planner.botStates(),

    /** A revoked device keeps no tokens. */
    removeDevice: (handle) => registry.remove(handle),

    sendSealedPush: (push) => client.send(push),
    reloadKey: () => client.reloadKey?.(),
    runProbe,

    start() {
      const every = (fn, ms) => {
        const t = setInterval(() => void fn(), ms)
        t.unref?.()
        timers.push(t)
      }
      every(() => planner.tick(), TICK_EVERY_MS)
      every(runProbe, PROBE_EVERY_MS)
      void runProbe()
    },

    close() {
      for (const t of timers) clearInterval(t)
      timers.length = 0
      client.close?.()
    },
  }
}
