/**
 * Box/bff/apns-registry.mjs: the APNs token registry (S22), one record per authenticated device handle.
 *
 * `$BFF_STATE_DIR/apns.json`, 0600, atomic writes, next to `devices.json`. A record holds the device token,
 * the push-to-start token, the per-activity tokens (`{id: {kind, token, startedAt}}`), the environment the
 * tokens belong to (sandbox or production), the owner's preferences and small diagnostics. S27 adds the PushKit
 * VoIP token as `voip: {token, environment, topic?, updatedAt}` with its own environment (it is registered apart);
 * `topic` is the bundle id of the app that registered it when that app is not the box default (an allowlisted second
 * app of the same team), so its ring goes to `<topic>.voip` and Apple does not refuse it as DeviceTokenNotForTopic. Tokens are
 * credentials for sending to the owner's phone: they are never logged, never audited beyond six characters
 * and never returned by a route (the status route reports only booleans and counts).
 */

import fs from 'node:fs'
import path from 'node:path'
import { parsePhoneKey } from './phone-seal.mjs'

export const ACTIVITY_KINDS = ['base', 'requests']
export const ENVIRONMENTS = ['sandbox', 'production']
export const PREF_KEYS = ['alwaysOn', 'approvals', 'call', 'notifications']
const TOKEN_PATTERN = /^[0-9a-f]{32,200}$/i
const ID_PATTERN = /^[A-Za-z0-9_.:-]{1,80}$/
/** hermes-bot-phone's device id (Tools/hermes-bot-phone/store.py `_DEVICE_ID`). */
export const PHONE_DEVICE_PATTERN = /^[A-Za-z0-9_-]{8,64}$/
const MAX_ACTIVITIES = 8
const FILE = 'apns.json'

const DEFAULT_PREFS = Object.freeze({ alwaysOn: false, approvals: false, call: false, notifications: false })

function atomicWriteJson(file, value) {
  fs.mkdirSync(path.dirname(file), { recursive: true })
  const tmp = `${file}.${process.pid}.${Math.random().toString(36).slice(2, 10)}.tmp`
  fs.writeFileSync(tmp, JSON.stringify(value, null, 2), { mode: 0o600 })
  fs.chmodSync(tmp, 0o600)
  fs.renameSync(tmp, file)
}

const validToken = (value) => typeof value === 'string' && TOKEN_PATTERN.test(value)

export function createApnsRegistry({ stateDir, defaultEnvironment = 'production', allowedTopics = [], now = Date.now }) {
  const file = path.join(stateDir, FILE)
  let devices = load()

  function load() {
    try {
      const raw = JSON.parse(fs.readFileSync(file, 'utf8'))
      return raw && typeof raw.devices === 'object' && raw.devices ? raw.devices : {}
    } catch {
      return {}
    }
  }

  function save() {
    try {
      atomicWriteJson(file, { devices })
      return true
    } catch {
      return false
    }
  }

  const blank = () => ({ environment: defaultEnvironment, prefs: { ...DEFAULT_PREFS }, activities: {}, registeredAt: Math.floor(now() / 1000) })

  /**
   * One physical phone is one record. A re-pair or a reinstall comes with a NEW device handle but the SAME APNs device
   * token (and the same push-to-start token), and the old record used to stay: both then asked for a base bubble by
   * push-to-start, so the phone showed two, and a call state pushed to both turned both into call bubbles. Whoever
   * registered last wins; the others sharing its device token or its push-to-start token are dropped.
   */
  function sharesPhone(a, b) {
    if (a.deviceToken && a.deviceToken === b.deviceToken) return true
    for (const kind of ACTIVITY_KINDS) if (a.pushToStart?.[kind] && a.pushToStart[kind] === b.pushToStart?.[kind]) return true
    return false
  }

  function dropRecordsOfTheSamePhone(keepHandle) {
    const keep = devices[keepHandle]
    if (!keep) return 0
    let dropped = 0
    for (const [other, record] of Object.entries(devices)) {
      if (other === keepHandle || !sharesPhone(keep, record)) continue
      delete devices[other]
      dropped += 1
    }
    return dropped
  }

  // Records of the same phone left behind by earlier versions: keep the newest registration of each.
  {
    const newestFirst = Object.entries(devices).sort((a, b) => (b[1].registeredAt ?? 0) - (a[1].registeredAt ?? 0))
    let pruned = 0
    for (const [handle] of newestFirst) if (devices[handle]) pruned += dropRecordsOfTheSamePhone(handle)
    if (pruned) save()
  }

  return {
    path: file,

    get: (handle) => devices[handle] ?? null,
    handles: () => Object.keys(devices),
    all: () => Object.entries(devices).map(([handle, record]) => ({ handle, ...record })),

    /**
     * Merge one registration. Unknown fields are ignored; a malformed token field rejects the whole call
     * (`{ ok:false, reason }`) so a client bug is loud, never silently half stored.
     */
    register(handle, body) {
      const input = body && typeof body === 'object' ? body : {}
      const record = { ...blank(), ...(devices[handle] ?? {}) }
      record.activities = { ...record.activities }
      record.prefs = { ...DEFAULT_PREFS, ...record.prefs }
      // `topic`: the registering app's bundle id when it is not the box default (an allowlisted second app of the
      // team, Hermes Neo); alerts and Live Activities then go to its topic. Validated before anything is changed.
      if (input.topic !== undefined && !allowedTopics.includes(input.topic)) return { ok: false, reason: 'topic_not_allowed' }
      if (input.topic !== undefined) record.topic = input.topic
      if (input.environment !== undefined) {
        if (!ENVIRONMENTS.includes(input.environment)) return { ok: false, reason: 'bad_environment' }
        if (input.environment !== record.environment) {
          // tokens of the other environment would never work: start clean
          record.activities = {}
          delete record.deviceToken
          delete record.pushToStart
        }
        record.environment = input.environment
      }
      if (input.deviceToken !== undefined) {
        if (!validToken(input.deviceToken)) return { ok: false, reason: 'bad_deviceToken' }
        record.deviceToken = input.deviceToken.toLowerCase()
      }
      // `phoneDevice`: the id this install shares its calendar and phone under (hermes-bot-phone's device.id), so a
      // change for that phone is pushed to it and to no other phone. An empty string clears it (sharing turned off).
      // `phoneKey`: that install's X25519 public key (base64, 32 bytes): a change's words are sealed to it, so APNs
      // carries only kind-level text (phone-seal.mjs). It goes with `phoneDevice`: clearing the id clears the key.
      if (input.phoneKey !== undefined && input.phoneKey !== '' && input.phoneKey !== null && !parsePhoneKey(input.phoneKey)) {
        return { ok: false, reason: 'bad_phoneKey' }
      }
      if (input.phoneDevice !== undefined) {
        if (input.phoneDevice === '' || input.phoneDevice === null) {
          delete record.phoneDevice
          delete record.phoneKey
        } else if (typeof input.phoneDevice !== 'string' || !PHONE_DEVICE_PATTERN.test(input.phoneDevice)) return { ok: false, reason: 'bad_phoneDevice' }
        else {
          // Another sharing id is another key: an old one never seals for the new id.
          if (record.phoneDevice !== input.phoneDevice) delete record.phoneKey
          record.phoneDevice = input.phoneDevice
        }
      }
      if (input.phoneKey !== undefined && record.phoneDevice) {
        if (input.phoneKey === '' || input.phoneKey === null) delete record.phoneKey
        else record.phoneKey = input.phoneKey
      }
      // A push-to-start token belongs to ONE activity type: `pushToStartTokens` names them (`requests`, `base`);
      // the single `pushToStartToken` form sets the same token for both.
      record.pushToStart = { ...(record.pushToStart ?? {}) }
      if (input.pushToStartToken !== undefined) {
        if (!validToken(input.pushToStartToken)) return { ok: false, reason: 'bad_pushToStartToken' }
        for (const kind of ACTIVITY_KINDS) record.pushToStart[kind] = input.pushToStartToken.toLowerCase()
      }
      if (input.pushToStartTokens !== undefined) {
        const given = input.pushToStartTokens
        if (!given || typeof given !== 'object') return { ok: false, reason: 'bad_pushToStartTokens' }
        for (const kind of ACTIVITY_KINDS) {
          if (given[kind] === undefined) continue
          if (!validToken(given[kind])) return { ok: false, reason: 'bad_pushToStartTokens' }
          record.pushToStart[kind] = given[kind].toLowerCase()
        }
      }
      if (input.activity !== undefined) {
        const a = input.activity
        if (!a || typeof a !== 'object' || !ID_PATTERN.test(String(a.id)) || !ACTIVITY_KINDS.includes(a.kind) || !validToken(a.token)) {
          return { ok: false, reason: 'bad_activity' }
        }
        if (!record.activities[a.id] && Object.keys(record.activities).length >= MAX_ACTIVITIES) return { ok: false, reason: 'too_many_activities' }
        // one running activity per kind: a newer one replaces the older record
        for (const [id, existing] of Object.entries(record.activities)) if (existing.kind === a.kind && id !== a.id) delete record.activities[id]
        const startedAt = Number.isFinite(a.startedAt) ? Math.floor(a.startedAt) : Math.floor(now() / 1000)
        record.activities[a.id] = { kind: a.kind, token: a.token.toLowerCase(), startedAt, registeredAt: Math.floor(now() / 1000) }
        if (a.kind === 'base') {
          record.baseDismissedByUser = false
          delete record.baseLostAt
        }
      }
      if (input.prefs !== undefined) {
        if (!input.prefs || typeof input.prefs !== 'object') return { ok: false, reason: 'bad_prefs' }
        for (const key of PREF_KEYS) if (typeof input.prefs[key] === 'boolean') record.prefs[key] = input.prefs[key]
      }
      if (input.launch === true) record.baseDismissedByUser = false
      devices[handle] = record
      dropRecordsOfTheSamePhone(handle)
      return save() ? { ok: true, record } : { ok: false, reason: 'not_saved' }
    },

    /**
     * Unregister part or all of a device: `{ all:true }`, `{ activityId }` (the activity ended; `byUser`
     * remembers a dismissal so the server does not fight the owner), `{ deviceToken:true }`, `{ pushToStart:true }`.
     */
    unregister(handle, part = {}) {
      const record = devices[handle]
      if (!record) return { ok: true, removed: 0 }
      let removed = 0
      if (part.all === true) {
        delete devices[handle]
        removed = 1
      } else {
        if (part.activityId && record.activities?.[part.activityId]) {
          const was = record.activities[part.activityId]
          delete record.activities[part.activityId]
          if (was.kind === 'base') {
            if (part.byUser === true) record.baseDismissedByUser = true
            else record.baseLostAt = Math.floor(now() / 1000)
          }
          removed += 1
        }
        if (part.deviceToken === true && record.deviceToken) {
          delete record.deviceToken
          removed += 1
        }
        if (part.pushToStart === true && Object.keys(record.pushToStart ?? {}).length) {
          delete record.pushToStart
          removed += 1
        }
      }
      save()
      return { ok: true, removed }
    },

    /**
     * S27: store the device's PushKit VoIP token. Validated like every other token; a malformed call stores
     * nothing. The environment defaults to the record's (else the box default). `topic` (optional) is the
     * registering app's bundle id; only an allowlisted one is stored, an unknown one stores nothing.
     */
    registerVoip(handle, body) {
      const input = body && typeof body === 'object' ? body : {}
      if (!validToken(input.token)) return { ok: false, reason: 'bad_token' }
      if (input.environment !== undefined && !ENVIRONMENTS.includes(input.environment)) return { ok: false, reason: 'bad_environment' }
      if (input.topic !== undefined && !allowedTopics.includes(input.topic)) return { ok: false, reason: 'topic_not_allowed' }
      const record = { ...blank(), ...(devices[handle] ?? {}) }
      record.voip = {
        token: input.token.toLowerCase(),
        environment: input.environment ?? record.environment,
        ...(input.topic !== undefined ? { topic: input.topic } : {}),
        updatedAt: Math.floor(now() / 1000),
      }
      devices[handle] = record
      return save() ? { ok: true } : { ok: false, reason: 'not_saved' }
    },

    /** S27: forget the device's VoIP token (the app turned calls off or lost the token). */
    unregisterVoip(handle) {
      const record = devices[handle]
      if (!record?.voip) return { ok: true, removed: 0 }
      delete record.voip
      save()
      return { ok: true, removed: 1 }
    },

    /** S27: the VoIP token and its environment, or null. Callers must never log or return the token. */
    voipOf: (handle) => (devices[handle]?.voip?.token ? { ...devices[handle].voip } : null),

    /** Apple said this token is dead (410, BadDeviceToken): forget it wherever it was stored. */
    dropToken(handle, token) {
      const record = devices[handle]
      if (!record) return false
      let changed = false
      if (record.voip?.token === token) {
        delete record.voip
        changed = true
      }
      if (record.deviceToken === token) {
        delete record.deviceToken
        changed = true
      }
      for (const [kind, value] of Object.entries(record.pushToStart ?? {})) {
        if (value !== token) continue
        delete record.pushToStart[kind]
        changed = true
      }
      for (const [id, a] of Object.entries(record.activities ?? {})) {
        if (a.token !== token) continue
        delete record.activities[id]
        if (a.kind === 'base') record.baseLostAt = Math.floor(now() / 1000)
        changed = true
      }
      if (changed) save()
      return changed
    },

    /** The record changed in a way the planner owns (flags, last push). */
    patch(handle, fields) {
      const record = devices[handle]
      if (!record) return false
      Object.assign(record, fields)
      return save()
    },

    /** A revoked device keeps no tokens. */
    remove(handle) {
      if (!(handle in devices)) return false
      delete devices[handle]
      save()
      return true
    },

    /** Drop records of devices that no longer exist (called at start with the current device handles). */
    sweep(liveHandles) {
      const live = new Set(liveHandles)
      let removed = 0
      for (const handle of Object.keys(devices)) {
        if (live.has(handle)) continue
        delete devices[handle]
        removed += 1
      }
      if (removed) save()
      return removed
    },
  }
}
