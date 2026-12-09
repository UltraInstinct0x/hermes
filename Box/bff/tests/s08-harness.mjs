/**
 * tests/s08-harness.mjs - a real BFF fronting two fake gateways (oracle + mac) on ephemeral loopback
 * ports. Fakes only: no network, no DNS, no tailnet. The mac token lives in a temp mode-600 file.
 */

import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { createServer } from '../server.mjs'
import { createFakeGateway } from './helpers.mjs'

export const OWNER_LOGIN = 'owner@example.com'
export const ownerHeaders = { 'tailscale-user-login': OWNER_LOGIN }
export const ORACLE_TOKEN = 'sk-test-oracle-0000'
export const MAC_TOKEN = 'sk-test-mac-0000'
export const MAC_HOST_HEADER = '127.0.0.1:9120'

export function writeTokenFile(dir, value = MAC_TOKEN) {
  const file = path.join(dir, 'gateway-mac.token')
  fs.writeFileSync(file, `${value}\n`, { mode: 0o600 })
  return file
}

/**
 * Start oracle + mac fakes and a BFF in front of them. `mac` / `oracle` options go to
 * createFakeGateway; `macUrl` overrides the mac URL (a TLS fixture); `macExtra` merges into the mac descriptor.
 */
export async function startTwoGateways({
  oracle = {},
  mac = {},
  macUrl,
  macExtra = {},
  tokenFile = true,
  bffOverrides = {},
} = {}) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'bff-s08-'))
  const logs = []
  const oracleGw = createFakeGateway({ token: ORACLE_TOKEN, requireToken: true, ...oracle })
  const macGw = createFakeGateway({ token: MAC_TOKEN, requireToken: true, ...mac })
  const oraclePort = await oracleGw.listen()
  const macPort = macUrl ? null : await macGw.listen()
  const gateways = [
    { id: 'oracle', label: 'Oracle', url: `http://127.0.0.1:${oraclePort}` },
    {
      id: 'mac',
      label: 'Mac',
      url: macUrl ?? `http://127.0.0.1:${macPort}`,
      hostHeader: MAC_HOST_HEADER,
      tokenFile: tokenFile ? writeTokenFile(home) : path.join(home, 'absent.token'),
      ...macExtra,
    },
  ]
  const bff = createServer({
    hermesHome: home,
    stateDir: path.join(home, 'runtime', 'bff'),
    gateways,
    gatewayUrl: gateways[0].url,
    gatewayToken: ORACLE_TOKEN,
    allowedLogin: OWNER_LOGIN,
    staticDir: '',
    log: (line) => logs.push(String(line)),
    ...bffOverrides,
  })
  const addr = await bff.listen(0)
  return {
    port: addr.port,
    home,
    logs,
    oracle: oracleGw,
    mac: macGw,
    bff,
    async close() {
      await bff.close()
      await oracleGw.close()
      await macGw.close()
    },
  }
}
