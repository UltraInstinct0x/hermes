/**
 * Box/bff/bot-name.mjs: the name a person reads for a bot in a push, a Live Activity or the always-on bubble.
 *
 * The BFF only knows a bot's key (`gatewayId::profile`), and a profile id is not a name: the primary bot's profile is `hermesbot` but
 * it is called "Hermes Bot" everywhere (the desktop's `displayNameFor` in electron/runtime-core.mjs and the iPhone's RosterMapping).
 * Without this the end of every call, every approval title and every proactive alert read "hermesbot" while the app said "Hermes Bot"
 * (seen 2026-10-14: the Live Activity went back to "hermesbot" after a call). The BFF is deployed on its own, so it cannot import
 * electron/: the three canonical constants are copied and `tests/bff-bot-name.test.mjs` pins them to runtime-core.
 */

export const CANONICAL_PROFILE_KEY = 'hermesbot'
export const CANONICAL_PROFILE_ALIASES = Object.freeze(['alan', 'hermes'])
export const CANONICAL_DISPLAY_NAME = 'Hermes Bot'

const profileOf = (botKey) => String(botKey ?? '').split('::').pop() || ''

/** `title` when a sender gave one (and it is not a stale alias of the primary bot), else a readable name made from the bot key. */
export function visibleBotName(botKey, title) {
  const profile = profileOf(botKey).trim()
  const lower = profile.toLowerCase()
  if (lower === CANONICAL_PROFILE_KEY || CANONICAL_PROFILE_ALIASES.includes(lower)) return CANONICAL_DISPLAY_NAME
  const given = String(title ?? '').trim()
  if (given) {
    const givenLower = given.toLowerCase()
    return givenLower === CANONICAL_PROFILE_KEY || CANONICAL_PROFILE_ALIASES.includes(givenLower) ? CANONICAL_DISPLAY_NAME : given
  }
  return profile || 'Hermes'
}
