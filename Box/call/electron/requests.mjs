// electron/requests.mjs — pure helpers for the blocking-input server requests (clarify /
// approval) the renderer answers. No Electron, no socket: main.mjs passes the decoded frame in
// and forwards the returned payload over the ONE owned connection. Kept pure so the routing and
// the exact wire field names are unit-testable without an Electron app.
//
// Wire contract (confirmed against the backend, not guessed):
//   - clarify server request: tui_gateway/server.py::_clarify_block sends method `clarify` with
//     `questions=[{qid, question, choices, multi_select}]`; a batch is answered one question at a
//     time through `clarify.lock` (tui_gateway/methods_prompt.py::clarify.lock) params
//     `{request_id, question_id, answer}` — the LAST lock resolves the blocked request.
//   - approval server request: tui_gateway/server.py::_emit_approval_request sends method
//     `approval` with `{command, description, request_id, choices?, allow_permanent?, smart_denied?}`;
//     it is resolved through `approval.respond` (methods_prompt.py::approval.respond) params
//     `{session_id, request_id, choice, all?}` where choice is once|session|always|deny.
//   - a timed-out / cancelled / interrupted request is withdrawn with ONE `request.cancel`
//     notification `{id, method, reason}` on the event stream.

/** The strings tools/clarify_tool.py::mark_recommended appends to the FIRST choice. */
export const RECOMMENDED_LABEL = '(Recommended)'

/** Remove the recommendation label so presentation never leaks into the answer the agent sees. */
export function stripRecommended(text) {
  const value = String(text ?? '')
  const labelled = ` ${RECOMMENDED_LABEL}`
  if (value.endsWith(labelled)) return value.slice(0, -labelled.length)
  return value === RECOMMENDED_LABEL ? '' : value
}

/**
 * Normalize the wire `questions` array into the renderer's typed shape. Keeps entries with a
 * non-blank `qid` and `question`; a question with no usable choices renders open-ended, and
 * `multiSelect` is only honored when choices exist (mirrors tools/clarify_tool.py). Bounded to 5
 * (the backend cap) so a malformed producer cannot grow the card without bound.
 */
export function normalizeClarifyQuestions(raw) {
  if (!Array.isArray(raw)) return []
  const out = []
  for (const entry of raw) {
    if (!entry || typeof entry !== 'object') continue
    const qid = String(entry.qid ?? '').trim()
    const question = String(entry.question ?? '').trim()
    if (!qid || !question) continue
    const choices = Array.isArray(entry.choices)
      ? entry.choices.filter((c) => typeof c === 'string' && c.trim().length > 0)
      : []
    out.push({
      qid,
      question,
      choices: choices.length ? choices : null,
      multiSelect: Boolean(entry.multi_select) && choices.length > 0,
    })
    if (out.length >= 5) break
  }
  return out
}

/** The renderer event for a parked clarify request (answers ride `clarify.lock`, not this frame). */
export function clarifyRequestPayload(botId, requestId, params) {
  return {
    type: 'clarify.request',
    botId,
    requestId: String(requestId),
    questions: normalizeClarifyQuestions(params?.questions),
  }
}

/** The renderer event for a parked approval request (answers ride `approval.respond`). */
export function approvalRequestPayload(botId, requestId, params) {
  const command = typeof params?.command === 'string' ? params.command : ''
  const description =
    typeof params?.description === 'string' && params.description ? params.description : 'dangerous command'
  return {
    type: 'approval.request',
    botId,
    // `requestId` is THIS server request's id (the card's lifecycle key); `approvalId` is the
    // approval queue's own id that `approval.respond` keys on.
    requestId: String(requestId),
    approvalId: typeof params?.request_id === 'string' ? params.request_id : '',
    command,
    description,
    allowPermanent: params?.allow_permanent !== false,
    sessionId: typeof params?.session_id === 'string' ? params.session_id : '',
  }
}

/**
 * The approvals the gateway still holds for a session (`approval.pending`), as renderer events, for
 * a client that just (re)attached and so never saw the original request: an app restart while the
 * agent was waiting. `knownApprovalIds` are the approvals this client already shows; each approval
 * is raised once. The card key is `pending:<approval id>`, the approval id is what `approval.respond`
 * needs, so answering works exactly like a live request.
 */
export function replayedApprovalRequests(botId, sessionId, approvals, knownApprovalIds = []) {
  const seen = new Set(knownApprovalIds)
  const out = []
  for (const a of Array.isArray(approvals) ? approvals : []) {
    const approvalId = typeof a?.request_id === 'string' ? a.request_id : ''
    if (!approvalId || seen.has(approvalId)) continue
    seen.add(approvalId)
    const requestId = `pending:${approvalId}`
    out.push({ requestId, event: approvalRequestPayload(botId, requestId, { ...a, session_id: sessionId }) })
  }
  return out
}

/** Route an inbound server request to its kind + renderer payload, or null when we don't handle it. */
export function routeServerRequest(method, params) {
  if (method === 'clarify') return { kind: 'clarify' }
  if (method === 'approval') return { kind: 'approval' }
  return null
}

/** `clarify.lock` params exactly as tui_gateway/methods_prompt.py expects them. */
export function clarifyLockParams(requestId, questionId, answer) {
  return {
    request_id: String(requestId ?? ''),
    question_id: String(questionId ?? ''),
    answer,
  }
}

/** `approval.respond` params. `choice` is once|session|always|deny. */
export function approvalRespondParams({ sessionId, approvalId, choice, all }) {
  return {
    session_id: typeof sessionId === 'string' ? sessionId : '',
    request_id: typeof approvalId === 'string' ? approvalId : '',
    choice: typeof choice === 'string' && choice ? choice : 'deny',
    all: all === true,
  }
}

/** Map the UI's Allow / Deny to the queue's choice vocabulary. */
export function approvalChoice(allow) {
  return allow === true ? 'once' : 'deny'
}

/**
 * The renderer event for a withdrawn request (`request.cancel`), or null when the frame carries
 * no id (nothing to tear down). `method`/`reason` are advisory copy only.
 */
export function requestCancelPayload(botId, payload) {
  const id = typeof payload?.id === 'string' ? payload.id : ''
  if (!id) return null
  return {
    type: 'request.cancel',
    botId,
    requestId: id,
    method: typeof payload?.method === 'string' ? payload.method : '',
    reason: typeof payload?.reason === 'string' ? payload.reason : '',
  }
}

// ---------------------------------------------------------------------------
// The server's human-request ledger (request.list / request.history / request.resolved).
//
// Wire contract, read from the fork source (tui_gateway/human_requests.py, methods_human_requests.py,
// contracts/human_requests.py), not guessed:
//   - `request.list {profile, answered_limit}` -> `{open: Row[], recent: Row[], open_count}`;
//     `request.history {profile, session_id?, states?, limit?, before?}` -> `{requests: Row[], next_before}`.
//   - A Row's `request_id` IS the server request id the live `clarify` / `approval` frame carried, so a
//     card raised live and the same request read from the ledger share one key.
//   - timestamps are epoch SECONDS (floats); `answered_by` is `{client_id, label, kind}`.
//   - sudo and secret rows keep no prompt, choices or answer anywhere; they are redacted here too.
//   - `request.resolved {id, method, kind, session_id, outcome, choice, answers, answered_by, at}` is sent
//     to every client attached to the session, the answerer included.
//   - `request.answer {id, result, profile}` answers an open request from a client that did not receive
//     the frame: approval result `{choice}`, answered with `{status: 'ok' | 'expired'}`.
// ---------------------------------------------------------------------------

const REDACTED_KINDS = new Set(['sudo', 'secret'])
const LEDGER_KINDS = new Set(['approval', 'clarify', 'sudo', 'secret'])

/** The closed states a chat shows as a card (a withdrawn or cancelled request left nothing to show). */
export const LEDGER_CARD_STATES = ['answered', 'expired', 'lost_on_restart']

const toMs = (seconds) => (typeof seconds === 'number' && Number.isFinite(seconds) ? Math.round(seconds * 1000) : null)

/** Who answered, for display: `own` is true when this desktop's own client id answered. */
export function answeredByDto(raw, ownClientId = '') {
  if (!raw || typeof raw !== 'object') return null
  const clientId = typeof raw.client_id === 'string' ? raw.client_id : ''
  const label = typeof raw.label === 'string' && raw.label.trim() ? raw.label.trim() : null
  return {
    label,
    kind: typeof raw.kind === 'string' && raw.kind ? raw.kind : null,
    own: Boolean(ownClientId) && clientId === ownClientId,
  }
}

/** A ledger Row as the renderer's DTO, or null for a kind the app has no card for. */
export function ledgerRequestDto(row, { ownClientId = '' } = {}) {
  const requestId = typeof row?.request_id === 'string' ? row.request_id : ''
  const kind = typeof row?.kind === 'string' ? row.kind : ''
  if (!requestId || !LEDGER_KINDS.has(kind)) return null
  const redacted = REDACTED_KINDS.has(kind)
  const state = typeof row.state === 'string' ? row.state : 'open'
  const questions = kind === 'clarify' && !redacted ? normalizeClarifyQuestions(row.choices) : null
  const answers =
    kind === 'clarify' && row.answers && typeof row.answers === 'object'
      ? Object.fromEntries(Object.entries(row.answers).filter(([, v]) => typeof v === 'string'))
      : null
  return {
    requestId,
    kind,
    state,
    redacted,
    sessionId: typeof row.session_id === 'string' && row.session_id ? row.session_id : null,
    sessionKey: typeof row.session_key === 'string' && row.session_key ? row.session_key : null,
    prompt: redacted || typeof row.prompt !== 'string' ? null : row.prompt,
    questions: questions && questions.length ? questions : null,
    outcome: redacted || typeof row.outcome !== 'string' ? null : row.outcome,
    answers: redacted ? null : answers,
    createdAt: toMs(row.created_at),
    answeredAt: toMs(row.answered_at),
    answeredBy: answeredByDto(row.answered_by, ownClientId),
  }
}

/** The `ledger.sync` renderer event: rows normalized, `authoritativeOpen` true for a `request.list` read. */
export function ledgerSyncPayload(botId, rows, { ownClientId = '', authoritativeOpen = false } = {}) {
  const dtos = []
  const seen = new Set()
  for (const row of Array.isArray(rows) ? rows : []) {
    const dto = ledgerRequestDto(row, { ownClientId })
    if (!dto || seen.has(dto.requestId)) continue
    seen.add(dto.requestId)
    dtos.push(dto)
  }
  return { type: 'ledger.sync', botId, authoritativeOpen, rows: dtos }
}

/** The renderer event for `request.resolved`; the secret kinds never carry a choice or answers. */
export function requestResolvedPayload(botId, payload, { ownClientId = '' } = {}) {
  const id = typeof payload?.id === 'string' ? payload.id : ''
  if (!id) return null
  const kind = typeof payload.kind === 'string' ? payload.kind : ''
  const redacted = REDACTED_KINDS.has(kind)
  return {
    type: 'request.resolved',
    botId,
    requestId: id,
    kind,
    choice: !redacted && typeof payload.choice === 'string' ? payload.choice : null,
    answers: !redacted && payload.answers && typeof payload.answers === 'object' ? payload.answers : null,
    answeredBy: answeredByDto(payload.answered_by, ownClientId),
    at: toMs(payload.at) ?? Date.now(),
  }
}

/** `request.answer` params for an approval this client holds no live frame for (a ledger-only card). */
export function approvalAnswerParams({ requestId, allow, profile }) {
  return {
    id: String(requestId ?? ''),
    result: { choice: approvalChoice(allow === true) },
    ...(profile ? { profile } : {}),
  }
}

/** True when a gateway error means the method does not exist (a gateway without the ledger). */
export function isMethodMissing(err) {
  const code = err?.code
  return code === -32601 || /unknown method|method not found/i.test(String(err?.message ?? ''))
}

/**
 * Read one profile's ledger over an RPC client: `request.list` for the open requests of every session
 * plus a page of recent closed ones, then (when the bot's current chat is known) `request.history` for
 * that chat's closed cards. Returns `{ supported, events }`; never throws. `supported` is false only when
 * the gateway has no ledger methods, so the caller keeps today's behaviour for it.
 */
export async function readRequestLedger(client, { botId, profile, storedSessionId = '', ownClientId = '', answeredLimit = 50 }) {
  const events = []
  let listed
  try {
    listed = await client.request('request.list', { profile, answered_limit: answeredLimit }, 6000)
  } catch (err) {
    return { supported: !isMethodMissing(err), events }
  }
  const open = Array.isArray(listed?.open) ? listed.open : []
  const recent = Array.isArray(listed?.recent) ? listed.recent : []
  events.push(ledgerSyncPayload(botId, [...open, ...recent], { ownClientId, authoritativeOpen: true }))
  if (storedSessionId) {
    try {
      const page = await client.request(
        'request.history',
        { profile, session_id: storedSessionId, states: LEDGER_CARD_STATES, limit: 200 },
        10000,
      )
      events.push(ledgerSyncPayload(botId, page?.requests, { ownClientId }))
    } catch {
      // the list above already carries the most recent closed requests; history is the deeper read
    }
  }
  return { supported: true, events }
}
