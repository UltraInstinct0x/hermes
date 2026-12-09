#!/usr/bin/env node
/**
 * S18 live probe A12 (contract through the BFF). NOT run in cloud sessions: it needs the deployed box
 * on the tailnet. The owner runs it from the Mac (a tailnet device, so `tailscale serve` injects the
 * identity header the BFF trusts).
 *
 *   BFF_URL=https://<box>.<tailnet>.ts.net node Box/bff/probes/probe-live-bff-contract.mjs
 *
 * Optional:
 *   BFF_GATEWAY_ID=oracle    the gateway id to probe (default oracle)
 *   BFF_PROFILE=<name>       the profile whose Bot Chat to resume (default: the first Bot of the gateway)
 *   WATCH_SECONDS=20         how long the NOT-yet-resumed socket listens for events (Q3)
 *
 * What it does, the way the iOS app will, with the Node `JsonRpcGatewayClient` from
 * `vendor/hermes-shared.mjs` over `wss://<box>/gw/<id>/api/ws`:
 *   1. connect, then `client.capabilities`: records the methods the backend will send and whether it
 *      reports `declines_not_shown` (Q5);
 *   2. listens on the socket BEFORE any resume for WATCH_SECONDS and counts the events it receives, by
 *      type (Q3). The answer is only meaningful if something happens in that window: start a turn from
 *      the desktop right after this probe prints "listening";
 *   3. `session.resume` of the bot's canonical Bot Chat, counting `open_requests`;
 *   4. `session.events.since` and `subagent.list` for that session.
 *
 * Safe by construction: it never sends a prompt, never answers a request (any server request it
 * receives is declined with the NOT_SHOWN frame, which is silent on a backend that would settle on the
 * first error), starts no voice session, and prints counts and field names only: no message text, no
 * command text, no token. It does attach to the session for a few seconds.
 * Paste the final RECORD lines into the Status log of specs/S18-ios-app.md.
 */

import { JsonRpcGatewayClient } from '../../call/vendor/hermes-shared.mjs'
import { deriveSessionRefs, isBotProfile } from '../snapshot.mjs'

const base = (process.env.BFF_URL || '').replace(/\/$/, '')
const gatewayId = process.env.BFF_GATEWAY_ID || 'oracle'
const watchSeconds = Math.max(0, Number(process.env.WATCH_SECONDS ?? 20))

if (!base) {
  console.error('Set BFF_URL=https://<box>.<tailnet>.ts.net first.')
  process.exit(2)
}

let failures = 0
const check = (name, ok, detail = '') => {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : `  ${detail}`}`)
  if (!ok) failures++
}
const record = (line) => console.log(`RECORD ${line}`)
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const countBy = (items, key) =>
  Object.fromEntries(Object.entries(items.reduce((acc, item) => ({ ...acc, [key(item)]: (acc[key(item)] ?? 0) + 1 }), {})).sort())
const brief = (err) => String(err?.message ?? err).replace(/token=[^\s&"']+/gi, 'token=<redacted>').slice(0, 160)

async function getJson(path) {
  const res = await fetch(`${base}${path}`, { headers: { accept: 'application/json' } })
  if (!res.ok) throw new Error(`${path} answered HTTP ${res.status}`)
  return res.json()
}

/** Find the gateway, the Bot and its canonical Bot Chat through the same routes the app uses. */
async function findTarget() {
  const { gateways } = await getJson('/bff/gateways')
  const gateway = gateways.find((g) => g.id === gatewayId)
  check(`gateway ${gatewayId} is listed and live`, gateway?.mode === 'live', JSON.stringify(gateway ?? null))
  if (gateway?.mode !== 'live') return null
  const { profiles } = await getJson(`/gw/${gatewayId}/api/profiles`)
  const bots = (profiles ?? []).filter(isBotProfile)
  const profile = process.env.BFF_PROFILE ? bots.find((p) => p.name === process.env.BFF_PROFILE) : bots[0]
  check('a Bot profile was found', Boolean(profile), `bots=${bots.map((b) => b.name).join(',') || 'none'}`)
  if (!profile) return null
  const { sessions } = await getJson(`/gw/${gatewayId}/api/sessions?profile=${encodeURIComponent(profile.name)}`)
  const canonical = deriveSessionRefs(sessions).canonicalSession
  check('the Bot has a canonical Bot Chat', Boolean(canonical), 'no session titled "Bot Chat"')
  return canonical ? { profile: profile.name, storedSessionId: canonical.id } : null
}

async function main() {
  const target = await findTarget()
  if (!target) return
  record(`gateway=${gatewayId} profile=${target.profile}`)

  const wsUrl = `${base.replace(/^http/, 'ws')}/gw/${gatewayId}/api/ws`
  const events = []
  const requests = []
  const client = new JsonRpcGatewayClient({ requestIdPrefix: 'probe-', connectTimeoutMs: 15_000 })
  client.onAny((event) => events.push({ type: event.type, sessionId: event.session_id ?? null, seq: event.seq ?? null }))
  client.onRequest((request) => {
    requests.push(request.method)
    request.decline?.('probe is read only') // never a choice, never an answer
    return true
  })

  try {
    await client.connect(wsUrl)
  } catch (err) {
    check('connect through /gw/<id>/api/ws', false, brief(err))
    return
  }
  check('connect through /gw/<id>/api/ws', true)

  try {
    // 1. Capabilities (the shared client already advertised once on gateway.ready; asking again returns the answer).
    const caps = await client.request('client.capabilities', { server_requests: true }, 10_000)
    check('client.capabilities completes', Array.isArray(caps?.server_requests), JSON.stringify(Object.keys(caps ?? {})))
    record(`server_requests=[${(caps?.server_requests ?? []).join(',')}]`)
    record(`declines_not_shown=${caps?.declines_not_shown === true ? 'true' : caps?.declines_not_shown === false ? 'false' : 'absent'}`)

    // 2. Q3: events on a connection that has not resumed any session.
    if (watchSeconds > 0) {
      console.log(`listening for ${watchSeconds}s on an UNRESUMED socket: start a turn from the desktop now`)
      const before = events.length
      await wait(watchSeconds * 1000)
      const heard = events.slice(before)
      const sessionEvents = heard.filter((e) => e.sessionId)
      record(`unresumed_events_total=${heard.length} by_type=${JSON.stringify(countBy(heard, (e) => e.type))}`)
      record(
        sessionEvents.length
          ? 'Q3 answer: an unresumed connection DOES receive session events'
          : 'Q3 answer: no session event arrived (inconclusive unless a turn ran during the window; rerun with a turn)',
      )
    }

    // 3. Resume the canonical Bot Chat. Metadata only: no transcript is requested.
    const resumed = await client.request(
      'session.resume',
      { session_id: target.storedSessionId, profile: target.profile, omit_messages: true, defer_history: true },
      30_000,
    )
    check('session.resume completes', Boolean(resumed?.session_id), JSON.stringify(Object.keys(resumed ?? {})))
    const open = Array.isArray(resumed?.open_requests) ? resumed.open_requests : null
    check('session.resume carries open_requests', open !== null, 'field missing')
    record(`open_requests=${open?.length ?? 'absent'} kinds=${JSON.stringify(countBy(open ?? [], (r) => r.method))}`)
    record(`resume running=${resumed?.running ?? 'absent'} message_count=${resumed?.message_count ?? 'absent'}`)

    // 4. Replay and delegation reads for the runtime session.
    const since = await client.request('session.events.since', { session_id: resumed.session_id, profile: target.profile, last_seen: 0 }, 30_000)
    check('session.events.since completes', Array.isArray(since?.events), JSON.stringify(Object.keys(since ?? {})))
    check('session.events.since carries open_requests', Array.isArray(since?.open_requests), 'field missing')
    record(`events_since count=${since?.count ?? 'absent'} latest_seq=${since?.latest_seq ?? 'absent'} truncated=${since?.truncated ?? 'absent'}`)

    const subagents = await client.request('subagent.list', { session_id: resumed.session_id }, 30_000)
    check('subagent.list completes', Array.isArray(subagents?.subagents), JSON.stringify(Object.keys(subagents ?? {})))
    const rows = subagents?.subagents ?? []
    record(`subagents=${rows.length} with_child_session_id=${rows.filter((r) => r.child_session_id).length} statuses=${JSON.stringify(countBy(rows, (r) => r.status ?? 'unknown'))}`)

    record(`server requests received (all declined): ${requests.length} ${JSON.stringify(countBy(requests, (m) => m))}`)
  } catch (err) {
    check('contract calls complete', false, brief(err))
  } finally {
    client.close()
  }
}

try {
  await main()
} catch (err) {
  check('probe ran to the end', false, brief(err))
}
console.log(failures ? `\n${failures} check(s) failed` : '\nall checks passed')
process.exit(failures ? 1 : 0)
