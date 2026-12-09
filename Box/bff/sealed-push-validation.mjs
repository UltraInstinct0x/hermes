import { MAX_PAYLOAD_BYTES } from './apns-client.mjs'

// Keep in sync with UltraInstinct0x/hermes Relay/convex/validate.ts.
const TITLES = new Set([
  'Hermes needs your OK', 'Hermes has a question', 'Hermes needs a password', 'Hermes replied',
  'A scheduled task finished', 'A scheduled task failed', 'New message', 'Background work finished',
  'Push notifications are on', 'Hermes wants to remember something', 'A card needs you',
  'A card is ready for review', 'A card stopped', 'A card is done', 'Hermes tidied its skills',
])
const BODIES = new Set(['Open Hermes to see it.', 'Open Hermes to answer.'])
const CATEGORIES = new Set(['APPROVAL', 'QUESTION', 'REPLY', 'MESSAGE', 'TASK', 'OPEN', 'MEMORY', 'CARD', 'BOARD'])
const LEVELS = new Set(['passive', 'active', 'time-sensitive'])
const PUSH_FIELDS = ['token', 'environment', 'topic', 'push_type', 'priority', 'collapse_id', 'expiration', 'payload']
const ALERT_FIELDS = ['alert', 'mutable-content', 'category', 'interruption-level', 'relevance-score', 'sound']
const isObject = (value) => value !== null && typeof value === 'object' && !Array.isArray(value)
const only = (value, fields) => isObject(value) && Object.keys(value).every((key) => fields.includes(key))
const validSound = (sound) => sound === undefined || sound === 'default'
const optionalNumber = (value) => value === undefined || Number.isFinite(value)
const reject = (error) => ({ error })

function base64Bytes(value) {
  if (typeof value !== 'string' || !/^[A-Za-z0-9+/]+={0,2}$/.test(value) || value.length % 4 !== 0) return -1
  return Buffer.byteLength(value, 'base64')
}

function sealed(value) {
  return only(value, ['v', 'epk', 'box']) && value.v === 1 && base64Bytes(value.epk) === 32 && base64Bytes(value.box) >= 28
}

function alertShape(alert) {
  return only(alert, ['title', 'body']) && TITLES.has(alert.title) && BODIES.has(alert.body)
}

function validatePayload(payload, type, priority) {
  const aps = payload.aps
  if (!isObject(aps)) return 'payload.aps is required'
  if (type === 'alert' && aps.badge !== undefined) {
    if (!only(payload, ['aps']) || !only(aps, ['badge'])) return 'a badge-only alert holds aps.badge and nothing else'
    if (!Number.isInteger(aps.badge) || aps.badge < 0 || aps.badge > 9999) return 'badge must be a whole number from 0 to 9999'
    return priority === 5 ? null : 'a badge-only alert uses priority 5'
  }
  if (!only(payload, ['aps', 'hermes']) || !sealed(payload.hermes)) return 'payload must hold aps and a sealed envelope'
  if (type === 'background') {
    return only(aps, ['content-available']) && aps['content-available'] === 1 ? null : 'background aps must be {content-available: 1}'
  }
  if (!only(aps, ALERT_FIELDS)) return 'aps holds an unsupported field'
  if (!alertShape(aps.alert)) return 'aps.alert must contain kind-only text'
  if (aps['mutable-content'] !== 1 || !CATEGORIES.has(aps.category) || !LEVELS.has(aps['interruption-level']))
    return 'invalid alert options'
  return validSound(aps.sound) && optionalNumber(aps['relevance-score']) ? null : 'invalid alert sound or relevance'
}

/** Validate the supported fork push types and produce the shared sender's arguments. */
export function validateSealedPush(body, topics) {
  if (!only(body, PUSH_FIELDS)) return reject('body must be a JSON object with only supported fields')
  const { token, environment, topic, push_type: pushType, expiration, collapse_id: collapseId, payload } = body
  if (typeof token !== 'string' || !/^[0-9a-f]{64,400}$/i.test(token)) return reject('token must be hex')
  if (!['development', 'production'].includes(environment)) return reject('environment must be development or production')
  if (!['alert', 'background'].includes(pushType)) return reject('push_type must be alert or background')
  if (!topics.has(topic)) return reject('topic is not a Hermes app')
  const priority = body.priority ?? (pushType === 'background' ? 5 : 10)
  if (![5, 10].includes(priority) || (pushType === 'background' && priority !== 5)) return reject('invalid priority')
  if (collapseId !== undefined && (typeof collapseId !== 'string' || !/^[\x20-\x7e]{0,64}$/.test(collapseId)))
    return reject('collapse_id must be a printable ASCII string of at most 64 bytes')
  if (expiration !== undefined && (!Number.isSafeInteger(expiration) || expiration < 0)) return reject('expiration must be unix seconds')
  if (!isObject(payload) || Buffer.byteLength(JSON.stringify(payload)) > MAX_PAYLOAD_BYTES) return reject('invalid or oversized payload')
  const problem = validatePayload(payload, pushType, priority)
  if (problem) return reject(problem)
  return { push: { token: token.toLowerCase(), environment: environment === 'development' ? 'sandbox' : 'production',
    topic, pushType, priority, expiration, collapseId, payload } }
}
