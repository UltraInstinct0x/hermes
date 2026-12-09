/**
 * Box/bff/push-planner.mjs: what to push to which device, and when (S22).
 *
 * Inputs are small events (`request.opened`, `request.resolved`, `call.state`) and the BFF's own knowledge
 * (gateways up or down, the presence file). Outputs are APNs sends through an injected `client`:
 *
 *   approvals bubble  request opened   -> update the running activity, else push-to-start, else (nobody is
 *                                         looking) an alert with action buttons
 *                     request closed   -> update to the next request, or `end` with the final line
 *   base bubble       any change       -> one update per device at most every 30 s, coalesced; a heartbeat
 *                                         every 10 min keeps `stale-date` honest; push-to-start renews it at
 *                                         7.5 h (iOS ends an activity after about 8 h); it is restarted after
 *                                         a loss but NEVER after the owner dismissed it
 *   call morph        call.state       -> the base bubble becomes the call bubble and returns afterwards; the
 *                                         phone that owns the call morphs it locally, so it gets no push
 *                                         while it talks
 *
 * Time and timers are injected so the tests run on a fake clock. Content states are real data only: no text
 * that was not read from the ledger or the hub. Nothing here logs a token.
 */

import { visibleBotName } from './bot-name.mjs'
import { PHONE_DEVICE_PATTERN } from './apns-registry.mjs'
import { sealForPhone } from './phone-seal.mjs'
import { classifyResponse, MAX_PAYLOAD_BYTES } from './apns-client.mjs'
import { coalesceRunning, summarizeRunning } from './running-summary.mjs'

/** ActivityKit decodes a pushed `content-state` Date as seconds since 2001-01-01 (default Codable). */
export const REFERENCE_EPOCH_S = 978_307_200
export const BASE_MIN_GAP_MS = 30_000
export const BASE_URGENT_GAP_MS = 5_000
export const BASE_HEARTBEAT_MS = 3 * 60_000
export const BASE_STALE_AFTER_S = 20 * 60
export const BASE_RENEW_AFTER_MS = 7.5 * 3_600_000
export const RESTART_BACKOFF_MS = 10 * 60_000
export const FINAL_LINE_SECONDS = 8
export const REQUEST_GRACE_S = 10
export const REQUEST_MAX_AGE_S = 24 * 3600
const START_WAIT_MS = 60_000
const REQUEST_ACTIVITY_MAX_AGE_MS = 8 * 3_600_000
const DETAIL_LIMIT = 120
const NEO_TOPIC = 'dev.supersaiyan.hermesneo'
/** A proactive message's alert body: the start of what the bot wrote, one line. */
export const PROACTIVE_BODY_LIMIT = 140
/** A proactive alert stays deliverable for a phone that is asleep; it is still worth reading hours later. */
export const PROACTIVE_TTL_S = 4 * 3600
const LAST_EVENT_LIMIT = 60
/** hermes-bot-phone: the changes a Bot can ask the owner's iPhone for (Tools/hermes-bot-phone/store.py CHANGE_KINDS). */
export const PHONE_CHANGE_KINDS = ['add_event', 'update_event', 'delete_event', 'add_reminder', 'update_reminder',
  'complete_reminder', 'delete_reminder', 'set_alarm', 'set_timer', 'cancel_alarm', 'run_shortcut']
/** Neo's notification categories for a phone change (Neo/App/Phone/NeoPhoneNotifications.swift). */
export const PHONE_CATEGORIES = { change: 'neo.phone.change', run: 'neo.phone.run' }
/**
 * What a phone change's alert shows in the clear, the only words Apple's push service sees: its kind, never the
 * change. The Bot, the event, the time, the list, the Shortcut and its input travel sealed (`neoPhone.sealed`).
 */
export const PHONE_CLEAR_ALERT = {
  change: { title: 'A Bot wants to change your phone', body: 'Open Neo to see it.' },
  run: { title: 'A Bot wants to run a shortcut', body: 'Open Neo to see it.' },
}
export const PHONE_BODY_LIMIT = 160
/** A change waits a week on the box; its alert is still worth showing for a day. */
export const PHONE_TTL_S = 24 * 3600
const CALL_FINAL = new Set(['ended', 'failed'])
/** S25: a plugin source that has not reported for this long is gone (its process died); its rows are dropped. */
export const RUNNING_SOURCE_TTL_MS = 3 * 60_000
/**
 * S25: a phone's foreground mark (from its presence beat, every 30 s) lapses after this without a beat: 1.5 beats.
 * A locked phone that never got its `active:false` out (22 Oct 19:02: beat at :04, turn ended at :28, no away) kept
 * the box off its bubble for the full window, so the lock screen said "working" until the 19:03:47 heartbeat.
 */
export const FOREGROUND_TTL_MS = 45_000
const RUNNING_ROWS_PER_SOURCE = 20
const TASK_COUNT_MAX = 99

export const BASE_ATTRIBUTES_TYPE = 'BaseActivityAttributes'
export const REQUEST_ATTRIBUTES_TYPE = 'RequestActivityAttributes'
/** The iOS app's own notification categories (HermesKit `NotificationRouting`); a sudo prompt has no buttons. */
export const CATEGORIES = { approval: 'hermes.request.approval', question: 'hermes.request.question', computerOnly: undefined }

const toRef = (epochSeconds) => epochSeconds - REFERENCE_EPOCH_S

/** Collapse whitespace and cut on a word boundary with one ASCII ellipsis (same rule as the app). */
export function clip(text, limit) {
  const clean = String(text ?? '').split(/\s+/).filter(Boolean).join(' ')
  if (clean.length <= limit) return clean
  const cut = clean.slice(0, limit)
  const space = cut.lastIndexOf(' ')
  return `${(space > 0 ? cut.slice(0, space) : cut).replace(/^[ ,;:.]+|[ ,;:.]+$/g, '')}...`
}

const profileOf = (botKey) => String(botKey).split('::').pop() || 'Hermes'


const OUTCOME_LINES = {
  allowedOnce: 'Allowed once',
  allowedForSession: 'Allowed for the session',
  allowedAlways: 'Always allowed',
  denied: 'Denied',
  answered: 'Answered',
  answeredElsewhere: 'Answered on another device',
  expired: 'Expired',
  noLongerWaiting: 'No longer waiting',
}
export const OUTCOMES = Object.keys(OUTCOME_LINES)

/**
 * Validate and bound an intake event. Returns `{ ok:true, event }` with only known fields, or
 * `{ ok:false, reason }`. The text fields are clipped here, so nothing long reaches a payload.
 */
export function normalizeEvent(raw) {
  if (!raw || typeof raw !== 'object') return { ok: false, reason: 'not_an_object' }
  const str = (v, n) => (typeof v === 'string' ? v.slice(0, n) : '')
  const num = (v) => (Number.isFinite(v) ? v : null)
  const id = (v) => (typeof v === 'string' && /^[A-Za-z0-9_.:-]{1,80}$/.test(v) ? v : '')
  switch (raw.type) {
    case 'request.opened': {
      const requestId = id(raw.requestId)
      const kind = ['approval', 'clarify', 'sudo', 'secret', 'other'].includes(raw.kind) ? raw.kind : 'other'
      if (!requestId) return { ok: false, reason: 'bad_request_id' }
      const botKey = str(raw.botKey, 120) || (raw.profile ? `${str(raw.gatewayId, 40) || 'oracle'}::${str(raw.profile, 60)}` : '')
      if (!botKey) return { ok: false, reason: 'bad_bot' }
      const hidden = kind === 'sudo' || kind === 'secret' || kind === 'other'
      const offered = Array.isArray(raw.choices) ? raw.choices : []
      const safeChoices = offered.length <= 6 && offered.every((c) => typeof c === 'string' && c.trim() && c.length <= 40)
      return {
        ok: true,
        event: {
          type: 'request.opened',
          requestId,
          kind,
          botKey,
          botName: clip(visibleBotName(botKey, str(raw.botName, 60)), 40),
          detail: hidden ? '' : clip(str(raw.prompt, 2000), DETAIL_LIMIT),
          toolName: hidden ? null : clip(str(raw.toolName, 60), 40) || null,
          choices: hidden || !safeChoices ? [] : offered,
          questionId: hidden ? null : id(raw.questionId) || null,
          ...(!hidden && typeof raw.sessionId === 'string' && raw.sessionId.trim() && raw.sessionId.length <= 256 ? { sessionId: raw.sessionId } : {}),
          ...(!hidden && Number.isSafeInteger(raw.executionGeneration) && raw.executionGeneration >= 0 ? { executionGeneration: raw.executionGeneration } : {}),
          ...(kind === 'approval' ? {
            approvalKind: raw.approvalKind === 'command' ? 'command' : 'restricted',
            ...(typeof raw.command === 'string' && raw.command.trim() && Buffer.byteLength(JSON.stringify(raw.command)) <= MAX_PAYLOAD_BYTES ? { command: raw.command } : {}),
          } : {}),
          needsApp: raw.needsApp === true || (!hidden && !safeChoices),
          deadline: num(raw.expiresAt),
          since: num(raw.createdAt),
        },
      }
    }
    case 'request.resolved': {
      const requestId = id(raw.requestId)
      if (!requestId) return { ok: false, reason: 'bad_request_id' }
      return {
        ok: true,
        event: {
          type: 'request.resolved',
          requestId,
          outcome: OUTCOMES.includes(raw.outcome) ? raw.outcome : 'noLongerWaiting',
          answeredBy: clip(str(raw.answeredBy, 60), 40) || null,
        },
      }
    }
    case 'call.state': {
      const callId = id(raw.callId)
      const botKey = str(raw.botKey, 120)
      const state = ['starting', 'active', 'handover', 'ended', 'failed'].includes(raw.state) ? raw.state : ''
      if (!callId || !botKey || !state) return { ok: false, reason: 'bad_call' }
      return {
        ok: true,
        event: {
          type: 'call.state',
          callId,
          botKey,
          botName: clip(visibleBotName(botKey, str(raw.botName, 60)), 40),
          state,
          ownerHandle: id(raw.ownerHandle) || null,
          ownerName: clip(str(raw.ownerName, 60), 40) || null,
          startedAt: num(raw.startedAt),
        },
      }
    }
    case 'running.state': {
      // S25: everything that runs in ONE Hermes process right now (the plugin's full snapshot, not a delta).
      const source = id(raw.source)
      if (!source) return { ok: false, reason: 'bad_source' }
      const botKey = str(raw.botKey, 120) || (raw.profile ? `${str(raw.gatewayId, 40) || 'oracle'}::${str(raw.profile, 60)}` : '')
      if (!botKey) return { ok: false, reason: 'bad_bot' }
      const count = (v) => (Number.isInteger(v) && v > 0 ? Math.min(v, TASK_COUNT_MAX) : 0)
      const rows = []
      for (const row of Array.isArray(raw.rows) ? raw.rows.slice(0, RUNNING_ROWS_PER_SOURCE) : []) {
        if (!row || typeof row !== 'object' || !['turn', 'tasks'].includes(row.kind) || num(row.startedAt) === null) continue
        if (row.kind === 'turn') {
          rows.push({
            kind: 'turn',
            startedAt: Math.floor(row.startedAt),
            tool: /^[A-Za-z0-9_.:-]{1,60}$/.test(row.tool ?? '') ? row.tool : null,
            // The plugin's phase (speaking while assistant text streams). An older plugin sends none: thinking.
            phase: row.phase === 'speaking' ? 'speaking' : 'thinking',
            since: num(row.since) === null ? Math.floor(row.startedAt) : Math.floor(row.since),
          })
        } else {
          const tasks = { kind: 'tasks', startedAt: Math.floor(row.startedAt), working: count(row.working), done: count(row.done), failed: count(row.failed) }
          // a goal only for a single task: several are counted, never listed
          rows.push(tasks.working + tasks.done + tasks.failed <= 1 ? { ...tasks, goal: str(row.goal, 2000) || null } : tasks)
        }
      }
      return { ok: true, event: { type: 'running.state', source, botKey, botName: clip(visibleBotName(botKey, str(raw.botName, 60)), 40), rows } }
    }
    case 'message.proactive': {
      // The box Companion: the bot wrote into its Bot Chat on its own (a check-in reply, an open-issue update).
      const messageId = id(raw.messageId)
      const botKey = str(raw.botKey, 120) || (raw.profile ? `${str(raw.gatewayId, 40) || 'oracle'}::${str(raw.profile, 60)}` : '')
      const text = clip(str(raw.text, 2000), PROACTIVE_BODY_LIMIT)
      if (!messageId) return { ok: false, reason: 'bad_message_id' }
      if (!botKey) return { ok: false, reason: 'bad_bot' }
      if (!text) return { ok: false, reason: 'empty_message' }
      return { ok: true, event: { type: 'message.proactive', messageId, botKey, botName: clip(visibleBotName(botKey, str(raw.botName, 60)), 40), text } }
    }
    case 'phone.changes': {
      // hermes-bot-phone: a Bot queued a change for the owner's iPhone (calendar, reminder, alarm, Shortcut run).
      // Neo fetches the change itself by id. The title and summary only ever leave the box sealed (phoneChange).
      const changeId = /^ch_[A-Za-z0-9_-]{8,64}$/.test(raw.changeId ?? '') ? raw.changeId : ''
      const kind = PHONE_CHANGE_KINDS.includes(raw.kind) ? raw.kind : ''
      const botKey = str(raw.botKey, 120) || (raw.profile ? `${str(raw.gatewayId, 40) || 'oracle'}::${str(raw.profile, 60)}` : '')
      const summary = clip(str(raw.summary, 2000), PHONE_BODY_LIMIT)
      if (!changeId) return { ok: false, reason: 'bad_change_id' }
      if (!kind) return { ok: false, reason: 'bad_kind' }
      if (!botKey) return { ok: false, reason: 'bad_bot' }
      if (!summary) return { ok: false, reason: 'empty_summary' }
      return {
        ok: true,
        event: {
          type: 'phone.changes',
          changeId,
          kind,
          // A Shortcut run never goes silently: iOS opens Shortcuts only for an app on screen.
          auto: raw.auto === true && kind !== 'run_shortcut',
          botKey,
          botName: clip(visibleBotName(botKey, str(raw.botName, 60)), 40),
          title: clip(str(raw.title, 80), 60) || 'has a change for your phone',
          summary,
          deviceId: PHONE_DEVICE_PATTERN.test(raw.deviceId ?? '') ? raw.deviceId : null,
          // When the box stops offering the change (store.py expires_at, epoch seconds): the push never outlives it.
          expiresAt: Number.isFinite(raw.expiresAt) && raw.expiresAt > 0 ? Math.floor(raw.expiresAt) : null,
        },
      }
    }
    default:
      return { ok: false, reason: 'unknown_type' }
  }
}

function urgencyKey(request) {
  const hidden = request.style === 'computerOnly' ? 1 : 0
  const known = request.deadline === null ? 1 : 0
  return [hidden, known, request.deadline ?? 0, request.since]
}

export function mostUrgent(requests) {
  return [...requests].sort((a, b) => {
    const ka = urgencyKey(a)
    const kb = urgencyKey(b)
    for (let i = 0; i < ka.length; i += 1) if (ka[i] !== kb[i]) return ka[i] - kb[i]
    return 0
  })[0]
}

/** The `RequestActivityAttributes.ContentState` JSON for the head request. */
export function requestContentState(head, moreWaiting, { outcome = null, answeredBy = null } = {}) {
  return {
    botKey: head.botKey,
    requestId: head.requestId,
    botName: head.botName,
    style: head.style,
    detail: head.style === 'computerOnly' ? '' : head.detail,
    ...(head.toolName ? { toolName: head.toolName } : {}),
    ...(head.deadline !== null ? { deadline: toRef(head.deadline) } : {}),
    since: toRef(head.since),
    choices: head.choices,
    needsApp: head.needsApp,
    ...(head.questionId ? { questionId: head.questionId } : {}),
    moreWaiting,
    ...(outcome ? { outcome } : {}),
    ...(answeredBy ? { answeredBy } : {}),
  }
}

/** The `BaseActivityAttributes.ContentState` JSON. Dates are whole epoch seconds. */
export function baseContentState({ mode, machinesOnline, machinesTotal, waiting, lastEvent, nowS, call, running = [], runningMore = 0 }) {
  return {
    mode,
    machinesOnline,
    machinesTotal,
    waiting,
    ...(lastEvent ? { lastEvent: lastEvent.text, lastEventAt: lastEvent.at } : {}),
    updatedAt: nowS,
    ...(call ? { call } : {}),
    // S25, optional keys: absent when nothing runs, so an idle state is byte for byte the S22 one
    ...(running.length ? { running } : {}),
    ...(running.length && runningMore > 0 ? { runningMore } : {}),
  }
}

const signature = (state) => JSON.stringify({ ...state, updatedAt: 0 })

const defaultTimers = {
  setTimer: (fn, ms) => {
    const handle = setTimeout(fn, ms)
    handle.unref?.()
    return handle
  },
  clearTimer: (handle) => clearTimeout(handle),
}

/**
 * @param {object} o
 * @param {{ send: Function }} o.client                the APNs client (or a fake)
 * @param {ReturnType<import('./apns-registry.mjs').createApnsRegistry>} o.registry
 * @param {string} [o.defaultTopic]                    bundle id for registrations without a topic
 * @param {() => boolean} [o.presenceFresh]            true when a surface is in front of the owner
 * @param {() => number} [o.now]                       epoch ms
 */
export function createPushPlanner({ client, registry, defaultTopic, presenceFresh = () => false, now = Date.now, setTimer = defaultTimers.setTimer, clearTimer = defaultTimers.clearTimer, log = () => {}, exactIdLockScreenAnswers = false, neoOnlyRequests = false }) {
  const requests = new Map()
  let call = null
  let gateways = { online: 0, total: 0 }
  let lastEvent = null
  /** S25: source (one Hermes process) -> { botKey, botName, rows, receivedAt } */
  const running = new Map()
  /** S25: device handle -> epoch ms until which its app is in the foreground and drives its own bubble */
  const foreground = new Map()
  /** per device handle: scheduling memory that is not worth persisting */
  const memory = new Map()
  const nowS = () => Math.floor(now() / 1000)
  const isNeo = (record) => (record.topic ?? defaultTopic) === NEO_TOPIC

  const mem = (handle) => {
    if (!memory.has(handle)) memory.set(handle, { lastBaseAt: 0, lastBaseSig: '', timer: null, requestsStartedAt: null, requestsStartExpiresAt: 0, pendingRequests: new Set(), endOnRegister: null, lastStartAttempt: 0, renewedAt: 0 })
    return memory.get(handle)
  }

  const activityOf = (record, kind) => {
    const found = Object.entries(record.activities ?? {}).find(([, a]) => a.kind === kind)
    return found ? { id: found[0], ...found[1] } : null
  }

  function noteEvent(text) {
    lastEvent = { text: clip(text, LAST_EVENT_LIMIT), at: nowS() }
  }

  /** Send one push, drop dead tokens, remember what happened for the diagnostics. Never throws. */
  async function push(handle, token, args, kind) {
    const record = registry.get(handle)
    let result
    try {
      // `topic`: the app that registered these tokens when it is not the box default (Hermes Neo)
      result = await client.send({ token, environment: record?.environment, ...(record?.topic ? { topic: record.topic } : {}), ...args })
    } catch {
      result = { ok: false, status: 0, reason: 'TransportError', drop: false }
    }
    if (result.drop) registry.dropToken(handle, token)
    registry.patch(handle, { lastPushAt: nowS(), lastPushKind: kind, lastPushStatus: result.status })
    // One journal line per bubble push: what it carried, in numbers only (never a goal, a name or a token).
    const carried = args?.payload?.aps?.['content-state']
    if (carried && String(kind).startsWith('base.')) {
      log(`apns ${kind} ${result.status} mode=${carried.mode} running=${carried.running?.length ?? 0} more=${carried.runningMore ?? 0} waiting=${carried.waiting ?? 0}`)
    }
    return result
  }

  // ------------------------------------------------------------------ requests (approvals bubble)

  const requestEnvelope = (event, state, extra = {}) => ({
    aps: { timestamp: nowS(), event, 'content-state': state, ...extra },
  })

  function requestAlert(request) {
    const hidden = request.style === 'computerOnly'
    const title = { approval: `${request.botName} needs your approval`, question: `${request.botName} has a question`, computerOnly: `${request.botName} needs you at the computer` }[request.style]
    return { title, body: hidden ? 'Answer on the computer.' : request.detail || 'Open Hermes Bot to answer.' }
  }

  function requestPayload(record, request, build) {
    if (!exactIdLockScreenAnswers || !isNeo(record) || request.style === 'computerOnly') return build(null)
    const { sessionId, executionGeneration, approvalKind, command, choices, questionId } = request
    const identity = sessionId && executionGeneration != null ? { sessionId, executionGeneration } : null
    const approval = request.style === 'approval'
    const canAnswer = identity && (approval
      ? approvalKind === 'command' && command && !request.needsApp && choices.includes('once') && choices.includes('deny')
      : !request.needsApp && questionId && choices.length)
    const fallback = {
      fields: approval ? { approvalKind: 'restricted', needsApp: true } : { ...identity, choices: [], needsApp: true },
      category: undefined,
    }
    if (!canAnswer) return build(fallback)
    const payload = build({
      fields: { ...identity, ...(approval ? { approvalKind, command } : { choices, questionId }), needsApp: false },
      category: CATEGORIES[request.style],
    })
    return Buffer.byteLength(JSON.stringify(payload)) <= MAX_PAYLOAD_BYTES ? payload : build(fallback)
  }

  const waitingForRequestToken = (m) => m.requestsStartedAt !== null && now() - m.requestsStartedAt < START_WAIT_MS

  async function pushRequests(handle, record, { newRequest = null } = {}) {
    // Answer-from-the-lock-screen only exists in Neo, so an approval card sent to any other app is a dead end:
    // it shows a request the phone cannot answer and leaves it there after the gateway drops it.
    if (!record || (neoOnlyRequests && !isNeo(record))) return
    const m = mem(handle)
    const head = mostUrgent([...requests.values()])
    if (!head) return
    const state = requestContentState(head, requests.size - 1)
    const active = activityOf(record, 'requests')
    const expiration = head.deadline ? Math.floor(head.deadline) + 30 : nowS() + 600
    if (record.prefs.approvals && active) {
      const alert = newRequest ? requestAlert(head) : null
      await push(handle, active.token, {
        pushType: 'liveactivity',
        priority: 10,
        expiration,
        collapseId: `req-${handle.slice(0, 8)}`,
        payload: requestPayload(record, head, (answer) => requestEnvelope('update', { ...state, ...answer?.fields }, { 'stale-date': head.deadline ?? nowS() + 600, ...(alert ? { alert } : {}) })),
      }, 'requests.update')
      return
    }
    if (record.prefs.approvals && waitingForRequestToken(m)) {
      if (newRequest) m.pendingRequests.add(newRequest.requestId)
      return
    }
    if (record.prefs.approvals && record.pushToStart?.requests && (m.requestsStartedAt === null || now() >= m.requestsStartExpiresAt)) {
      const startedAt = now()
      m.requestsStartedAt = startedAt
      m.requestsStartExpiresAt = expiration * 1000 + REQUEST_ACTIVITY_MAX_AGE_MS
      m.pendingRequests.clear()
      m.endOnRegister = null
      const result = await push(handle, record.pushToStart.requests, {
        pushType: 'liveactivity',
        priority: 10,
        expiration,
        payload: requestPayload(record, head, (answer) => requestEnvelope('start', { ...state, ...answer?.fields }, {
          'stale-date': head.deadline ?? nowS() + 600,
          'attributes-type': REQUEST_ATTRIBUTES_TYPE,
          attributes: { title: 'Waiting for you' },
          alert: requestAlert(head),
        })),
      }, 'requests.start')
      if (result.ok || (!result.status && !result.drop) || m.requestsStartedAt !== startedAt) return
      m.requestsStartedAt = null
      m.endOnRegister = null
      if (!newRequest || requests.get(newRequest.requestId) !== newRequest) return
      record = registry.get(handle)
      if (!record || (neoOnlyRequests && !isNeo(record))) return
    }
    // A start without a token may already be visible. Fall back to an alert, not a second start.
    const neoRequestAlert = isNeo(record) && record.prefs.approvals && newRequest?.style !== 'computerOnly'
    if (newRequest && record.deviceToken && !presenceFresh() && (record.prefs.notifications || neoRequestAlert)) {
      await push(handle, record.deviceToken, {
        pushType: 'alert',
        priority: 10,
        expiration: newRequest.deadline ? Math.floor(newRequest.deadline) + 30 : nowS() + 600,
        collapseId: newRequest.requestId.slice(0, 60),
        payload: requestPayload(record, newRequest, (answer) => {
          const category = answer ? answer.category : CATEGORIES[newRequest.style]
          const alert = requestAlert(newRequest)
          if (answer?.fields.command) alert.body = answer.fields.command
          return {
            aps: { alert, sound: 'default', ...(category ? { category } : {}), 'thread-id': newRequest.botKey },
            botKey: newRequest.botKey,
            requestId: newRequest.requestId,
            ...answer?.fields,
          }
        }),
      }, 'requests.alert')
    }
  }

  /**
   * The bot spoke on its own. The base bubble's last line says so; a phone gets an alert only when nobody
   * is looking at a Hermes surface (the same rule as a request alert) and its owner allowed notifications.
   * One alert per message id (`collapseId`), grouped per bot (`thread-id`), tapping opens that bot.
   */
  async function proactiveMessage(event) {
    noteEvent(`${event.botName} wrote to you`)
    for (const record of registry.all()) {
      const current = registry.get(record.handle)
      // A skipped alert is otherwise invisible: say why, so "my phone never buzzes" is one journal grep.
      const why = !current?.prefs.notifications ? 'notifications_off' : !current.deviceToken ? 'no_device_token' : presenceFresh() ? 'desktop_active' : null
      if (why) log(`apns message.alert skipped reason=${why}`)
      if (!why) {
        await push(record.handle, current.deviceToken, {
          pushType: 'alert',
          priority: 5,
          expiration: nowS() + PROACTIVE_TTL_S,
          collapseId: `msg-${event.messageId}`.slice(0, 60),
          payload: {
            aps: { alert: { title: event.botName, body: event.text }, sound: 'default', 'thread-id': event.botKey },
            botKey: event.botKey,
            kind: 'reply',
          },
        }, 'message.alert')
      }
      scheduleBase(record.handle)
    }
  }

  /**
   * hermes-bot-phone: wake Neo about a change a Bot queued. Only Neo registrations take it (the other app has no
   * phone sharing), whatever the chat-notification preference or presence: the change happens on the phone, so the
   * phone has to hear about it. A change that asks is an alert with Neo's Approve / Decline category; an add the
   * owner lets Bots make without asking is a silent background push, and Neo applies it and says so.
   *
   * Nothing Apple can read names the change. The alert's own text is kind-level (`PHONE_CLEAR_ALERT`); the Bot's name,
   * the line it asks with and the summary (an event's title and time, a list, a Shortcut and its input) are sealed to
   * the key the phone registered with its sharing id (`phoneKey`, phone-seal.mjs), and Neo's notification service
   * opens them. A registration without a key gets the kind-level alert alone. The background wake carries ids only.
   *
   * It goes only to the install that shares under the change's device id (its registration's `phoneDevice`), never
   * to the owner's other phones: no device id or no matching registration means no push, and Neo picks the change up
   * when it opens. It never outlives the change either: its APNs expiration is capped at the box's `expiresAt`, and a
   * change already past it is not sent.
   */
  async function phoneChange(event) {
    const clear = event.kind === 'run_shortcut' ? PHONE_CLEAR_ALERT.run : PHONE_CLEAR_ALERT.change
    // The base bubble's last line is pushed in the clear too: kind-level text only.
    noteEvent(clear.title)
    const now = nowS()
    const skip = event.expiresAt !== null && event.expiresAt <= now ? 'expired' : !event.deviceId ? 'no_phone_device' : null
    if (skip) {
      log(`apns phone.change skipped reason=${skip}`)
      return
    }
    const expiration = Math.min(now + PHONE_TTL_S, event.expiresAt ?? Infinity)
    for (const record of registry.all()) {
      const current = registry.get(record.handle)
      const why = !isNeo(current) ? 'not_neo' : current.phoneDevice !== event.deviceId ? 'other_phone' : !current.deviceToken ? 'no_device_token' : null
      if (why) {
        log(`apns phone.change skipped reason=${why}`)
        continue
      }
      const ids = { changeId: event.changeId, deviceId: event.deviceId }
      if (event.auto) {
        await push(record.handle, current.deviceToken, {
          pushType: 'background',
          priority: 5,
          expiration,
          payload: { aps: { 'content-available': 1 }, neoPhone: ids },
        }, 'phone.wake')
        continue
      }
      const sealed = current.phoneKey
        ? sealForPhone(current.phoneKey, { changeId: event.changeId, kind: event.kind, title: `${event.botName} ${event.title}`, body: event.summary })
        : null
      if (!sealed) log('apns phone.alert kind-only reason=no_phone_key')
      await push(record.handle, current.deviceToken, {
        pushType: 'alert',
        priority: 10,
        expiration,
        collapseId: `phone-${event.changeId}`.slice(0, 60),
        payload: {
          aps: {
            alert: { ...clear },
            sound: 'default',
            category: event.kind === 'run_shortcut' ? PHONE_CATEGORIES.run : PHONE_CATEGORIES.change,
            'thread-id': 'neo.phone',
            // Neo's notification service runs and opens `neoPhone.sealed`; without it the kind-level text stays.
            'mutable-content': 1,
            'content-available': 1,
          },
          neoPhone: sealed ? { ...ids, sealed } : ids,
        },
      }, 'phone.alert')
    }
  }

  async function openRequest(event) {
    if (requests.has(event.requestId)) return
    const since = event.since ?? nowS()
    const style = event.kind === 'approval' ? 'approval' : event.kind === 'clarify' ? 'question' : 'computerOnly'
    const request = { ...event, style, since }
    requests.set(event.requestId, request)
    noteEvent(style === 'approval' ? `${request.botName} asked for approval` : style === 'question' ? `${request.botName} asked a question` : `${request.botName} needs you at the computer`)
    for (const record of registry.all()) {
      await pushRequests(record.handle, registry.get(record.handle), { newRequest: request })
      scheduleBase(record.handle)
    }
  }

  async function closeRequest(event) {
    const request = requests.get(event.requestId)
    if (!request) return
    requests.delete(event.requestId)
    noteEvent(`${event.outcome === 'answeredElsewhere' && event.answeredBy ? `Answered on ${event.answeredBy}` : OUTCOME_LINES[event.outcome]} (${request.botName})`)
    for (const record of registry.all()) {
      const handle = record.handle
      const current = registry.get(handle)
      const m = mem(handle)
      m.pendingRequests.delete(request.requestId)
      const active = activityOf(current, 'requests')
      if (current.prefs.approvals) {
        if (requests.size > 0 && active) {
          await pushRequests(handle, current)
        } else if (requests.size === 0) {
          const finalState = requestContentState(request, 0, { outcome: event.outcome, answeredBy: event.answeredBy })
          if (active) {
            await endRequests(handle, active, finalState)
          } else if (m.requestsStartedAt !== null) {
            m.endOnRegister = finalState // the started activity has no token yet: end it when it reports one
          }
        }
      }
      scheduleBase(handle)
    }
  }

  async function endRequests(handle, active, finalState) {
    await push(handle, active.token, {
      pushType: 'liveactivity',
      priority: 10,
      collapseId: `req-${handle.slice(0, 8)}`,
      payload: requestEnvelope('end', finalState, { 'dismissal-date': nowS() + FINAL_LINE_SECONDS }),
    }, 'requests.end')
    mem(handle).requestsStartedAt = null
    registry.unregister(handle, { activityId: active.id })
  }

  // ------------------------------------------------------------------ base bubble

  function callIsLiveFor(record) {
    return Boolean(call && !CALL_FINAL.has(call.state) && record.prefs.call)
  }

  function buildBase(record) {
    const morph = callIsLiveFor(record)
    const summary = summarizeRunning(coalesceRunning([...running.values()].flatMap((s) => s.rows.map((r) => ({ ...r, botKey: s.botKey, botName: s.botName })))))
    return baseContentState({
      running: summary.running,
      runningMore: summary.runningMore,
      mode: morph ? 'call' : 'idle',
      machinesOnline: gateways.online,
      machinesTotal: gateways.total,
      waiting: requests.size,
      lastEvent,
      nowS: nowS(),
      call: morph
        ? {
            botKey: call.botKey,
            botName: call.botName,
            stateLine: { starting: 'Connecting', active: 'On a call', handover: 'Handing over' }[call.state] ?? 'On a call',
            startedAt: Math.floor((call.startedAt ?? now()) / 1000),
            ownerHere: false, // set per device below
            ...(call.ownerName ? { ownerName: call.ownerName } : {}),
          }
        : null,
    })
  }

  /** The phone that owns the call morphs the bubble itself (it is alive and knows mute): no push to it. */
  const appDrivesBase = (handle, record) => callIsLiveFor(record) && call.ownerHandle === handle
  /** S25: an app in the foreground updates its bubble itself (its open chat); the box takes over when it leaves. */
  const inForeground = (handle) => (foreground.get(handle) ?? 0) > now()

  function scheduleBase(handle, { urgent = false } = {}) {
    const record = registry.get(handle)
    if (!record?.prefs.alwaysOn) return
    const m = mem(handle)
    if (m.timer) return
    const gap = urgent ? BASE_URGENT_GAP_MS : BASE_MIN_GAP_MS
    const wait = Math.max(0, m.lastBaseAt + gap - now())
    m.timer = setTimer(() => {
      m.timer = null
      void sendBase(handle)
    }, wait)
  }

  async function sendBase(handle, { force = false, test = false } = {}) {
    // A heartbeat that sends nothing says why (once per call, no ids): a long quiet gap can then be explained from the journal.
    const skip = (reason) => {
      if (force && !test) log(`apns base.heartbeat skipped reason=${reason}`)
      return { sent: false }
    }
    const record = registry.get(handle)
    if (!record?.prefs.alwaysOn && !test) return skip('always_on_off')
    if (appDrivesBase(handle, record)) return skip('app_drives_base')
    if (!test && inForeground(handle)) {
      // measurable: a change the box holds back because the app says it draws the bubble itself
      if (!force) {
        // Queued, not dropped: handOver() forces this state out the moment the app leaves the foreground
        // (POST presence phone=false, or its beat lapsing), which is why the bubble jumps at lock time.
        mem(handle).queuedBase = true
        log('apns base.update queued reason=app_in_foreground')
      }
      return skip('app_in_foreground')
    }
    const m = mem(handle)
    const state = buildBase(record)
    if (state.call) state.call.ownerHere = false
    if (test) {
      state.lastEvent = 'Test push'
      state.lastEventAt = nowS()
    }
    const sig = signature(state)
    if (!force && sig === m.lastBaseSig) return { sent: false }
    const active = activityOf(record, 'base')
    m.lastBaseAt = now()
    m.lastBaseSig = sig
    m.queuedBase = false
    if (active) {
      const result = await push(handle, active.token, {
        pushType: 'liveactivity',
        priority: 5,
        expiration: nowS() + 3600,
        collapseId: `base-${handle.slice(0, 8)}`,
        payload: { aps: { timestamp: nowS(), event: 'update', 'content-state': state, 'stale-date': nowS() + BASE_STALE_AFTER_S } },
      }, 'base.update')
      return { sent: true, via: 'update', result }
    }
    if (record.pushToStart?.base && (test || (record.baseLostAt && !record.baseDismissedByUser))) {
      return { sent: true, via: 'start', result: await startBase(handle, record, state) }
    }
    return skip('no_activity')
  }

  async function startBase(handle, record, state) {
    mem(handle).lastStartAttempt = now()
    return push(handle, record.pushToStart.base, {
      pushType: 'liveactivity',
      priority: 5,
      expiration: nowS() + 3600,
      payload: {
        aps: {
          timestamp: nowS(),
          event: 'start',
          'content-state': state,
          'stale-date': nowS() + BASE_STALE_AFTER_S,
          'attributes-type': BASE_ATTRIBUTES_TYPE,
          attributes: { title: 'Hermes Bot', startedAt: nowS() },
          alert: { title: 'Hermes Bot', body: 'Hermes Bot is back on your lock screen.' },
        },
      },
    }, 'base.start')
  }

  // ------------------------------------------------------------------ call + gateways

  function handleCall(event) {
    const wasLive = call && !CALL_FINAL.has(call.state)
    if (CALL_FINAL.has(event.state)) {
      if (call && call.callId === event.callId) {
        noteEvent(`Call with ${call.botName} ${event.state === 'failed' ? 'failed' : 'ended'}`)
        call = { ...call, state: event.state }
      } else if (call?.callId !== event.callId) {
        return
      }
    } else {
      call = { callId: event.callId, botKey: event.botKey, botName: event.botName, state: event.state, ownerHandle: event.ownerHandle, ownerName: event.ownerName, startedAt: event.startedAt }
      if (!wasLive || call.callId !== event.callId) noteEvent(`Call with ${event.botName} started`)
    }
    for (const record of registry.all()) {
      const m = mem(record.handle)
      // a device that was talking and is now free needs its base back at once
      if (CALL_FINAL.has(event.state)) m.lastBaseSig = ''
      scheduleBase(record.handle, { urgent: true })
    }
    if (CALL_FINAL.has(event.state)) call = null
  }

  // ------------------------------------------------------------------ running sessions (S25)

  /** Every reported row, folded per bot across processes (the desktop's serve session and the profile's gateway
   *  can both report the same turn; one bot reads as one line). */
  function foldedRunningRows() {
    return coalesceRunning([...running.values()].flatMap((entry) => entry.rows.map((r) => ({ ...r, botKey: entry.botKey }))))
  }

  /**
   * The bots whose running turn has NO tool step in flight: the model is producing text right now. The home
   * cards have no reply stream, so this is the only honest "speaking" signal they can get, and it costs one
   * derived field instead of a new plugin event.
   */
  function foldedSpeakingBots() {
    const keys = new Set()
    for (const row of foldedRunningRows()) {
      if (row.kind === 'turn' && row.phase === 'speaking') keys.add(row.botKey)
    }
    return [...keys].filter(Boolean).sort()
  }

  /** The bots that have a turn or a delegation running, from the folded rows. */
  function foldedRunningBots() {
    const rows = foldedRunningRows()
    const keys = new Set()
    for (const row of rows) if (row.kind === 'turn' || (row.working ?? 0) > 0) keys.add(row.botKey)
    return [...keys].filter(Boolean).sort()
  }

  /** A process's full snapshot replaces its earlier one; an empty one removes it. Every bubble is rescheduled. */
  function handleRunning(event) {
    // numbers only, never a goal or a name: what one Hermes process says it is running
    log(`apns running.state source=${String(event.source).split(':').pop()} rows=${event.rows.length} kinds=${event.rows.map((r) => `${r.kind}${r.kind === 'tasks' ? `(${r.working}w/${r.done}d)` : ''}`).join(',') || '-'}`)
    // Compare the folded rows, not just the bot keys: a tool change inside the same turn is still a change.
    const foldedBefore = JSON.stringify(foldedRunningRows())
    if (event.rows.length) running.set(event.source, { botKey: event.botKey, botName: event.botName, rows: event.rows, receivedAt: now() })
    else running.delete(event.source)
    // Compare the folded, per-bot view: the second source of the same turn must not look like a change.
    if (JSON.stringify(foldedRunningRows()) === foldedBefore) return
    for (const handle of registry.handles()) scheduleBase(handle)
  }

  /** Drop the rows of a process that stopped reporting (it died without saying so). True when something went. */
  function expireRunning() {
    let dropped = false
    for (const [source, entry] of running) {
      if (now() - entry.receivedAt > RUNNING_SOURCE_TTL_MS) {
        running.delete(source)
        dropped = true
      }
    }
    return dropped
  }

  /** The box takes the bubble back from an app that left the foreground: its own state goes out at once. */
  function handOver(handle) {
    foreground.delete(handle)
    const m = mem(handle)
    m.lastBaseSig = ''
    // a routine update may be waiting out the 30 s gap: the hand-over replaces it with the 5 s one
    if (m.timer) {
      clearTimer(m.timer)
      m.timer = null
    }
    scheduleBase(handle, { urgent: true })
  }

  // ------------------------------------------------------------------ public

  return {
    /**
     * The bots with a turn or delegation running now, from the same `running.state` rows the Live Activity draws.
     * Keys only (`gateway::profile`), never a goal or a tool. Stale sources are dropped first.
     */
    runningBots() {
      expireRunning()
      return foldedRunningBots()
    },

    /** Bots whose turn is generating text (a turn row with no tool): "speaking" on the home cards. */
    speakingBots() {
      expireRunning()
      return foldedSpeakingBots()
    },

    /**
     * Per running bot: since when (the oldest running row) and the tool in use (the newest turn row's tool).
     * Tool names only, never a goal or arguments.
     */
    runningDetail() {
      expireRunning()
      const out = new Map()
      for (const entry of running.values()) {
        for (const row of entry.rows) {
          if (!(row.kind === 'turn' || (row.working ?? 0) > 0) || !entry.botKey) continue
          const cur = out.get(entry.botKey) ?? { bot: entry.botKey, startedAt: row.startedAt, tool: null, delegations: 0, phase: 'thinking', since: row.startedAt }
          cur.startedAt = Math.min(cur.startedAt, row.startedAt)
          if (row.kind === 'turn' && row.tool) cur.tool = row.tool
          if (row.kind === 'turn' && row.phase === 'speaking' && cur.phase !== 'speaking') {
            cur.phase = 'speaking'
            cur.since = row.since ?? row.startedAt
          }
          if (row.kind === 'tasks') cur.delegations += row.working ?? 0
          out.set(entry.botKey, cur)
        }
      }
      return [...out.values()].sort((x, y) => x.bot.localeCompare(y.bot))
    },

    /**
     * THE bot state every client draws, one map keyed by bot: waiting (an open approval or question) beats the
     * running phase (speaking / thinking). A bot absent here is idle; error and sleeping are each client's own link
     * and banner facts, and the shared table (`docs`/tests) maps them the same way on every surface.
     */
    botStates() {
      expireRunning()
      const out = {}
      for (const row of this.runningDetail()) out[row.bot] = { state: row.phase === 'speaking' ? 'speaking' : 'thinking', since: row.since }
      for (const request of requests.values()) {
        if (!request.botKey) continue
        if (request.style === 'approval' || request.style === 'question') out[request.botKey] = { state: 'waiting', since: request.since }
      }
      return out
    },

    /** Apply one validated intake event. Never throws. */
    async handle(event) {
      try {
        if (event.type === 'request.opened') await openRequest(event)
        else if (event.type === 'request.resolved') await closeRequest(event)
        else if (event.type === 'call.state') handleCall(event)
        else if (event.type === 'running.state') handleRunning(event)
        else if (event.type === 'message.proactive') await proactiveMessage(event)
        else if (event.type === 'phone.changes') await phoneChange(event)
      } catch (err) {
        log(`error internal: push planner failed: ${err?.message ?? err}`)
      }
    },

    /** The BFF's own probe result: how many machines answer, and what changed. */
    setGateways({ online, total, changes = [] }) {
      const changed = online !== gateways.online || total !== gateways.total
      gateways = { online, total }
      for (const text of changes) noteEvent(text)
      if (changed || changes.length) for (const handle of registry.handles()) scheduleBase(handle)
    },

    /**
     * S25: a phone's presence beat (`POST /bff/presence`, surface `phone`, with its device credential). While its app
     * is in the foreground it updates its own bubble; when it leaves (or its beats stop) the box takes over at once.
     */
    setForeground(handle, active) {
      if (!handle || !registry.get(handle)) return
      if (active) foreground.set(handle, now() + FOREGROUND_TTL_MS)
      else if (foreground.has(handle)) handOver(handle)
    },

    /** A device registered something new: flush what was waiting on a token, refresh its bubble. */
    async onRegistered(handle, { activityKind = null } = {}) {
      const record = registry.get(handle)
      if (!record) return
      const m = mem(handle)
      if (activityKind === 'requests') {
        const active = activityOf(record, 'requests')
        if (active) {
          const timedOut = m.requestsStartedAt !== null && !waitingForRequestToken(m)
          const { endOnRegister } = m
          const hasPendingRequests = m.pendingRequests.size > 0
          m.requestsStartedAt = null
          m.endOnRegister = null
          m.pendingRequests.clear()
          if ((hasPendingRequests || timedOut) && requests.size) {
            const newRequest = hasPendingRequests && endOnRegister ? mostUrgent([...requests.values()]) : null
            await pushRequests(handle, record, { newRequest })
          } else if (endOnRegister) await endRequests(handle, active, endOnRegister)
        }
      }
      if (activityKind === 'base') {
        m.lastBaseSig = ''
        await sendBase(handle, { force: true })
      }
      if (record.prefs.alwaysOn && !activityKind) scheduleBase(handle)
    },

    /**
     * The periodic pass (every 15 s: a dead request is closed within REQUEST_GRACE_S plus one tick): drop requests that outlived their deadline, heartbeat each
     * base bubble, renew it before the 8 hour limit, restart a lost one (never one the owner dismissed).
     */
    async tick() {
      for (const request of [...requests.values()]) {
        const age = nowS() - request.since
        const overdue = request.deadline !== null && nowS() > request.deadline + REQUEST_GRACE_S
        if (overdue || age > REQUEST_MAX_AGE_S) await closeRequest({ type: 'request.resolved', requestId: request.requestId, outcome: overdue ? 'expired' : 'noLongerWaiting', answeredBy: null })
      }
      const runningDropped = expireRunning()
      for (const [handle, until] of [...foreground]) if (until <= now()) handOver(handle)
      for (const record of registry.all()) {
        const handle = record.handle
        const current = registry.get(handle)
        if (!current) continue
        const m = mem(handle)
        if (m.pendingRequests.size && !waitingForRequestToken(m)) {
          const pending = [...m.pendingRequests]
          m.pendingRequests.clear()
          for (const id of pending) {
            const newRequest = requests.get(id)
            const latest = registry.get(handle)
            if (newRequest && latest?.prefs.approvals) await pushRequests(handle, latest, { newRequest })
          }
        }
        if (!current.prefs.alwaysOn) continue
        if (runningDropped) scheduleBase(handle)
        const base = activityOf(current, 'base')
        if (base) {
          if (now() - base.startedAt * 1000 >= BASE_RENEW_AFTER_MS && current.pushToStart?.base && now() - m.renewedAt >= RESTART_BACKOFF_MS) {
            m.renewedAt = now()
            const state = buildBase(current)
            const started = await startBase(handle, current, state)
            if (started.ok) {
              await push(handle, base.token, {
                pushType: 'liveactivity',
                priority: 5,
                payload: { aps: { timestamp: nowS(), event: 'end', 'content-state': state, 'dismissal-date': nowS() } },
              }, 'base.end')
              registry.unregister(handle, { activityId: base.id, byUser: false })
              registry.patch(handle, { baseLostAt: undefined })
            }
          } else if (now() - m.lastBaseAt >= BASE_HEARTBEAT_MS) {
            await sendBase(handle, { force: true })
          }
        } else if (current.baseLostAt && !current.baseDismissedByUser && current.pushToStart?.base && now() - m.lastStartAttempt >= RESTART_BACKOFF_MS) {
          await sendBase(handle, { force: true })
        }
      }
    },

    /** "Test push": a fixed alert and a base activity update (or start), only to this device. */
    async sendTest(handle) {
      const record = registry.get(handle)
      if (!record) return { ok: false, reason: 'not_registered' }
      const out = { ok: true, alert: { sent: false }, activity: { sent: false } }
      if (record.deviceToken) {
        const r = await push(handle, record.deviceToken, {
          pushType: 'alert',
          priority: 10,
          collapseId: 'hermes-test',
          payload: { aps: { alert: { title: 'Hermes Bot', body: 'Test notification' }, sound: 'default' } },
        }, 'test.alert')
        out.alert = { sent: r.ok, status: r.status }
      }
      const sent = await sendBase(handle, { force: true, test: true })
      if (sent.sent) out.activity = { sent: Boolean(sent.result?.ok), via: sent.via, status: sent.result?.status }
      return out
    },

    /** For the status route and the tests: the planner's view, no tokens. */
    snapshot() {
      return { waiting: requests.size, call: call ? { state: call.state } : null, gateways: { ...gateways }, runningSources: running.size }
    },
  }
}

export { classifyResponse }
