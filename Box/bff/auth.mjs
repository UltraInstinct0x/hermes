/**
 * Box/bff/auth.mjs — tailnet-identity authentication.
 *
 * Threat model: the phone reaches the BFF through `tailscale serve`, which
 * terminates TLS on the box's `*.ts.net` name and forwards to
 * 127.0.0.1:<port>, injecting the `Tailscale-User-Login` / `Tailscale-User-Id`
 * headers for the authenticated tailnet device. The login is a SINGLE owner,
 * held in env `BFF_ALLOWED_LOGIN` (fail closed when unset).
 *
 * The header is only trustworthy when the request arrives from loopback — a
 * forged header on a directly-reachable socket (someone reaching the box port
 * without going through `tailscale serve`) must be rejected. We test both the
 * pure decision and the live HTTP path.
 */

export const IDENTITY_LOGIN_HEADER = 'tailscale-user-login'
export const IDENTITY_ID_HEADER = 'tailscale-user-id'

export function headerValue(headers, name) {
  if (!headers) return undefined
  const value = headers[name] ?? headers[name.toLowerCase()]
  if (Array.isArray(value)) return value[0]
  return value
}

export function isLoopback(address) {
  if (!address) return false
  const addr = String(address)
  return (
    addr === '127.0.0.1' ||
    addr === '::1' ||
    addr === '::ffff:127.0.0.1' ||
    addr.startsWith('127.') ||
    addr === '::ffff:7f00:1'
  )
}

/**
 * Pure decision. Returns {ok:true, login} or {ok:false, status:403, reason}.
 */
export function authorize({ remoteAddress, login, allowedLogin }) {
  if (!allowedLogin) {
    return { ok: false, status: 403, reason: 'no allowlist configured (BFF_ALLOWED_LOGIN unset)' }
  }
  if (!isLoopback(remoteAddress)) {
    return { ok: false, status: 403, reason: 'request did not arrive from loopback (use tailscale serve)' }
  }
  if (!login) {
    return { ok: false, status: 403, reason: 'missing Tailscale-User-Login header' }
  }
  if (login !== allowedLogin) {
    return { ok: false, status: 403, reason: 'login not in allowlist' }
  }
  return { ok: true, login }
}

/** Decision straight from a node request/socket. */
export function authorizeRequest(req, { allowedLogin }) {
  const login = headerValue(req.headers, IDENTITY_LOGIN_HEADER)
  const remoteAddress = req.socket?.remoteAddress
  return authorize({ remoteAddress, login, allowedLogin })
}
