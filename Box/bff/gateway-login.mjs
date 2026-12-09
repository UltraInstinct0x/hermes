// Box/bff/gateway-login.mjs: pairing a native app by its HERMES GATEWAY login instead of a one-time code.
//
// Hermes Neo (the owner's fork of vburojevic's Hermes app) already signs in to the gateway it talks to
// (`hermes serve`, gated: dashboard session cookies or `X-Hermes-Session-Token`). Anyone holding that login
// already controls every bot on the gateway, so letting it also receive calls from those bots adds no power.
// `POST /bff/pair/gateway` carries the caller's own gateway credential; the BFF asks the gateway (loopback)
// whether it is valid and, if so, mints the same device record a redeem would (`pairing.mintForGateway`).
// Only the credential headers are forwarded, nothing else of the request, and never to another host.

export const GATEWAY_PAIR_PATH = '/bff/pair/gateway'
/** An authenticated gateway read that answers 401 without a login (measured on the box, 2026-11-26). */
const PROBE_PATH = '/api/sessions?limit=1'
// over gated HTTPS the gateway names them `__Host-…` (`__Secure-…` behind a path prefix) and reads all three
// variants (hermes_cli/dashboard_auth/cookies.py `_NAME_VARIANTS`); Hermes Neo reaches it through tailscale https
const SESSION_COOKIE = /^(__Host-|__Secure-)?hermes_session_(at|rt)=/
const FAIL_MAX = 5
const FAIL_WINDOW_MS = 10 * 60_000

/** The gateway credential in a request: its session token header and the dashboard session cookies, nothing else. */
export function gatewayCredentialHeaders(headers = {}) {
  const out = {}
  const token = headers['x-hermes-session-token']
  if (typeof token === 'string' && token.trim()) out['X-Hermes-Session-Token'] = token.trim().slice(0, 1024)
  const cookie =
    typeof headers.cookie === 'string'
      ? headers.cookie
          .split(';')
          .map((part) => part.trim())
          .filter((part) => SESSION_COOKIE.test(part))
          .join('; ')
      : ''
  if (cookie) out.Cookie = cookie.slice(0, 4096)
  return out
}

/**
 * Ask the gateway whether the caller's credential is a valid login. `{ ok: true }`, or `{ ok: false, reason }` with
 * `no_credential`, `refused` (401/403) or `unavailable` (anything else, a timeout, no answer). Never throws.
 */
export async function verifyGatewayLogin({ gatewayUrl, headers, fetchImpl = globalThis.fetch, timeoutMs = 8000 }) {
  const credential = gatewayCredentialHeaders(headers)
  if (!Object.keys(credential).length) return { ok: false, reason: 'no_credential' }
  try {
    const res = await fetchImpl(new URL(PROBE_PATH, gatewayUrl), { headers: credential, redirect: 'manual', signal: AbortSignal.timeout(timeoutMs) })
    if (res.status === 200) return { ok: true }
    if (res.status === 401 || res.status === 403) return { ok: false, reason: 'refused' }
    return { ok: false, reason: 'unavailable' }
  } catch {
    return { ok: false, reason: 'unavailable' }
  }
}

/** Refused logins are counted (a guessing guard): five inside ten minutes close the route until the window moves. */
export function createGatewayPairGuard({ now = Date.now } = {}) {
  const fails = []
  const prune = (at) => {
    while (fails.length && at - fails[0] > FAIL_WINDOW_MS) fails.shift()
  }
  return {
    allowed() {
      prune(now())
      return fails.length < FAIL_MAX
    },
    fail() {
      const at = now()
      prune(at)
      fails.push(at)
    },
  }
}
