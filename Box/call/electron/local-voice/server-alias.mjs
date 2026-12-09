/**
 * electron/local-voice/server-alias.mjs: what a gateway STT final says about the box's alias table.
 *
 * The box-voice provider corrects the final transcript with the server-owned table and tells the
 * client, so the client never applies a table a second time. Two carriers, read in this order:
 *
 *  1. structured fields on the `final` frame (`alias_table`, `aliased`, `alias_rules`,
 *     `raw_transcript`): present once the gateway forwards them
 *     (Tools/box-voice/gateway-patch/audio-final-extras.patch);
 *  2. the provider name, which the stock gateway always forwards:
 *     `zipformer+alias(<table version>)[:rule,rule]`.
 *
 * Returns null when the box did not run a table (another provider, an older box, aliasing off).
 * Pure; no I/O.
 */

const PROVIDER_ALIAS = /^([A-Za-z0-9_.-]+)\+alias\(([^)]*)\)(?::([A-Za-z0-9_,-]*))?$/

/** The provider name without the alias mark ("zipformer+alias(v1):a" -> "zipformer"). */
export function baseProvider(provider) {
  const p = String(provider ?? '')
  const m = PROVIDER_ALIAS.exec(p)
  return m ? m[1] : p
}

/**
 * @param {{ transcript?: unknown, provider?: unknown, raw_transcript?: unknown, aliased?: unknown,
 *           alias_rules?: unknown, alias_table?: unknown }} frame  a gateway `final` frame
 * @returns {{ table: string, aliased: boolean, rules: string[], raw?: string, text: string } | null}
 */
export function readServerAlias(frame) {
  if (!frame || typeof frame !== 'object') return null
  const text = String(frame.transcript ?? '')
  if (typeof frame.alias_table === 'string' && frame.alias_table) {
    const rules = Array.isArray(frame.alias_rules) ? frame.alias_rules.filter((r) => typeof r === 'string') : []
    const aliased = frame.aliased === true
    const out = { table: frame.alias_table, aliased, rules, text }
    if (aliased && typeof frame.raw_transcript === 'string') out.raw = frame.raw_transcript
    return out
  }
  const m = PROVIDER_ALIAS.exec(String(frame.provider ?? ''))
  if (!m) return null
  const rules = m[3] ? m[3].split(',').filter(Boolean) : []
  return { table: m[2], aliased: rules.length > 0, rules, text }
}
