// box/call-hub/bff-events.mjs: tell the BFF when a call starts, changes state or ends (S22), so the owner's
// always-on Live Activity can morph into the call bubble without any phone being awake. Optional: with
// `BFF_EVENT_URL` unset nothing is created and nothing is sent.
//
//   BFF_EVENT_URL          http://127.0.0.1:8790/bff/internal/push-event   (loopback http only)
//   BFF_EVENT_SECRET_FILE  the BFF's push intake secret (default $HERMES_HOME/runtime/bff/push-intake-secret)
//
// Fire and forget: a slow or dead BFF never delays or breaks a call. Only the call summary fields below are
// sent (ids, bot key, state, owner handle, start time), never audio, transcript or any text of the call.
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

const LOOPBACK = new Set(['127.0.0.1', '::1', '[::1]', 'localhost'])
const SECRET_HEADER = 'x-hermes-push-secret'

/** `{ url, secretFile }` from the environment, or null when unset or not a loopback http URL. */
export function resolveBffEvents(env = process.env, log = () => {}) {
  const raw = String(env.BFF_EVENT_URL ?? '').trim()
  if (!raw) return null
  try {
    const url = new URL(raw)
    if (url.protocol !== 'http:' || !LOOPBACK.has(url.hostname)) throw new Error('not loopback http')
    const hermesHome = env.HERMES_HOME || path.join(os.homedir(), '.hermes')
    return { url: url.toString(), secretFile: env.BFF_EVENT_SECRET_FILE || path.join(hermesHome, 'runtime', 'bff', 'push-intake-secret') }
  } catch {
    log('BFF_EVENT_URL must be an http loopback URL; call events to the BFF stay off')
    return null
  }
}

/** The one event the BFF understands, from a call summary. */
export function callEventFromSummary(summary) {
  return {
    type: 'call.state',
    callId: summary.call_id,
    botKey: summary.bot_key,
    state: summary.state,
    ownerHandle: summary.owner_client_id ?? null,
    startedAt: summary.started_at,
    // S27: a ring says so, and how it ended (`no_answer`, `declined`, ...); never any text
    ...(summary.origin ? { origin: summary.origin } : {}),
    ...(summary.ended_reason ? { endedReason: String(summary.ended_reason).slice(0, 40) } : {}),
  }
}

export function createBffEventPoster({ url, secretFile, fetchImpl = globalThis.fetch, log = () => {}, timeoutMs = 3000 }) {
  const last = new Map()
  let warned = false

  function readSecret() {
    try {
      const value = fs.readFileSync(secretFile, 'utf8').trim()
      return value.length >= 32 ? value : ''
    } catch {
      return ''
    }
  }

  return {
    /** Post when the state or the owner changed since the last post for this call. Never throws, never awaits the caller. */
    post(summary) {
      const key = `${summary.state}|${summary.owner_client_id ?? ''}`
      if (last.get(summary.call_id) === key) return Promise.resolve(false)
      last.set(summary.call_id, key)
      if (summary.state === 'ended' || summary.state === 'failed') last.delete(summary.call_id)
      const secret = readSecret()
      if (!secret) {
        if (!warned) log('bff events: the push intake secret is not readable yet; call events are skipped')
        warned = true
        return Promise.resolve(false)
      }
      return fetchImpl(url, {
        method: 'POST',
        headers: { 'content-type': 'application/json', [SECRET_HEADER]: secret },
        body: JSON.stringify(callEventFromSummary(summary)),
        signal: AbortSignal.timeout(timeoutMs),
      })
        .then((res) => {
          if (!res.ok) log(`bff events: the BFF answered ${res.status}`)
          return res.ok
        })
        .catch((err) => {
          log(`bff events: not delivered (${err?.name ?? 'error'})`)
          return false
        })
    },
  }
}
