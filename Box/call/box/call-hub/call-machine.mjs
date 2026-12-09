// box/call-hub/call-machine.mjs: the pure call model. No I/O, no timers, no sockets.
//
// States:   starting -> active <-> handover -> ended | failed   (ended and failed are final)
// `handover` exists only for engine `live` (GPT-Live is owner-bound; a takeover is end-and-restart with
// history). A `free` call changes hands in place: the owner changes and owner_epoch goes up by one.
//
// owner_epoch is the fence. It goes up by one on EVERY change of who drives the call (take, release,
// owner lost). Uplink audio carries the epoch it was captured under; a frame whose epoch is not the
// call's current epoch is dropped. A device that was replaced therefore cannot talk into the call, even
// if its own network is slow to tell it.

export const CALL_STATES = Object.freeze(['starting', 'active', 'handover', 'ended', 'failed'])
export const FINAL_STATES = Object.freeze(['ended', 'failed'])

const TRANSITIONS = {
  starting: ['active', 'failed', 'ended'],
  active: ['handover', 'ended', 'failed'],
  handover: ['active', 'ended', 'failed'],
  ended: [],
  failed: [],
}

export const isFinal = (call) => FINAL_STATES.includes(call.state)

export function createCall({ callId, botKey, engine, voiceProfile, now, origin = null }) {
  return {
    call_id: callId,
    /** `ring` for a call the box started to reach the owner (S27); null for a call a client started */
    origin,
    bot_key: botKey,
    engine,
    voice_profile: voiceProfile ?? null,
    voice_session_id: null,
    bot_session_id: null,
    state: 'starting',
    owner_client_id: null,
    owner_epoch: 0,
    /** per call event counter; every persisted or fanned-out call event gets the next one */
    seq: 0,
    started_at: now,
    ended_at: null,
    last_activity_at: now,
    ended_reason: null,
    handover: null,
    /** client_id -> participant */
    participants: new Map(),
  }
}

export function transition(call, to, reason = null, now = Date.now()) {
  if (!TRANSITIONS[call.state]?.includes(to)) {
    throw new Error(`illegal call transition ${call.state} -> ${to}`)
  }
  call.state = to
  call.last_activity_at = now
  if (FINAL_STATES.includes(to)) {
    call.ended_at = now
    call.ended_reason = reason
  }
}

/** Add (or refresh) a participant. A reconnecting owner keeps the owner role. */
export function addParticipant(call, { clientId, kind, label }, now) {
  const existing = call.participants.get(clientId)
  if (existing) {
    existing.connected = true
    existing.last_seen_at = now
    existing.kind = kind
    existing.label = label
    return existing
  }
  const p = {
    client_id: clientId,
    kind,
    label,
    role: 'listener',
    connected: true,
    audio_out: false,
    joined_at: now,
    last_seen_at: now,
  }
  call.participants.set(clientId, p)
  return p
}

export function removeParticipant(call, clientId) {
  const p = call.participants.get(clientId)
  if (!p) return null
  call.participants.delete(clientId)
  if (call.owner_client_id === clientId) {
    call.owner_client_id = null
    call.owner_epoch += 1
  }
  return p
}

/**
 * Make `clientId` the owner. The epoch goes up by one on every real change of owner; taking a call
 * the client already owns is a no-op (same epoch, `changed: false`).
 * Returns `{ epoch, previous }` where `previous` is the old owner's id (or null).
 */
export function setOwner(call, clientId) {
  const next = call.participants.get(clientId)
  if (!next) throw new Error('the new owner is not a participant')
  if (call.owner_client_id === clientId) return { epoch: call.owner_epoch, previous: clientId, changed: false }
  const previous = call.owner_client_id
  if (previous) {
    const old = call.participants.get(previous)
    if (old) {
      old.role = 'listener'
      old.audio_out = false
    }
  }
  call.owner_client_id = clientId
  call.owner_epoch += 1
  next.role = 'owner'
  next.audio_out = true
  return { epoch: call.owner_epoch, previous, changed: true }
}

/** Is a frame captured under `epoch` by `clientId` allowed to drive the call? */
export function checkEpoch(call, clientId, epoch) {
  if (call.owner_client_id !== clientId) return 'not_owner'
  return epoch === call.owner_epoch ? 'ok' : 'stale_epoch'
}

export function participantSummary(p) {
  return { client_id: p.client_id, kind: p.kind, label: p.label, role: p.role, connected: p.connected, audio_out: p.audio_out, joined_at: p.joined_at }
}

/** What every connected client may see about a call: no text of what was said. */
export function callSummary(call) {
  return {
    call_id: call.call_id,
    bot_key: call.bot_key,
    engine: call.engine,
    state: call.state,
    owner_client_id: call.owner_client_id,
    owner_epoch: call.owner_epoch,
    participants: [...call.participants.values()].map(participantSummary),
    started_at: call.started_at,
    last_activity_at: call.last_activity_at,
    ended_at: call.ended_at,
    ended_reason: call.ended_reason,
    voice_session_id: call.voice_session_id,
    bot_session_id: call.bot_session_id,
    seq: call.seq,
    // S27: only a ring call carries its origin, so a client-started call's summary is unchanged
    ...(call.origin ? { origin: call.origin } : {}),
  }
}

/** The durable snapshot of a call (the `calls` and `call_participants` rows of the analysis). */
export function callRecord(call) {
  return { ...callSummary(call), voice_profile: call.voice_profile, handover: call.handover }
}
