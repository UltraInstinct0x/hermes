// box/call-hub/delegation-ledger.mjs: the exactly-once guard for `voice.delegate` (S19 section 7).
//
// Two things could deliver the same delegation twice: the gateway event replay after a reconnect (the
// same event with the same `seq`), and a second brain attached to the same voice session (the desktop
// running its own voice agent during the migration). The first is closed here: a delegation is CLAIMED
// before anything is submitted, and a claimed key is never claimed again. The second is closed by the
// hub being the only handler of a call's voice session (clients never see its events) plus the
// migration rule in the spec.
//
// A key is `session:seq` when the event carries a seq (claimed for good, bounded by `max`), else a hash
// of the request (claimed for `windowMs`, so a person who really asks the same thing twice a minute
// later is not swallowed).
import crypto from 'node:crypto'

export function delegationKey(event) {
  const sid = String(event?.session_id ?? '')
  if (typeof event?.seq === 'number' && Number.isFinite(event.seq)) return { key: `s:${sid}:${event.seq}`, durable: true }
  const p = event?.payload ?? {}
  const digest = crypto.createHash('sha1').update(`${p.prompt ?? ''}\u0000${p.context ?? ''}\u0000${p.delivery ?? ''}`).digest('hex').slice(0, 20)
  return { key: `c:${sid}:${digest}`, durable: false }
}

export function createDelegationLedger({ now = Date.now, windowMs = 5000, max = 500 } = {}) {
  /** key -> { at, durable } in insertion order */
  const claimed = new Map()

  function trim() {
    while (claimed.size > max) claimed.delete(claimed.keys().next().value)
  }

  return {
    /** true when this caller owns the delegation and must submit it; false for a duplicate. */
    claim(event) {
      const { key, durable } = delegationKey(event)
      const prior = claimed.get(key)
      if (prior && (prior.durable || now() - prior.at < windowMs)) return false
      claimed.delete(key)
      claimed.set(key, { at: now(), durable })
      trim()
      return true
    },
    get size() {
      return claimed.size
    },
  }
}
