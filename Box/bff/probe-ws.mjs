import { createServer } from './server.mjs'
import { createFakeGateway, wsConnect } from './tests/helpers.mjs'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const LOGIN = 'owner@example.com'
const home = mkdtempSync(join(tmpdir(), 'probe-ws-'))
const gateway = createFakeGateway({ token: 'T' })
const gwPort = await gateway.listen()
console.log('gateway on', gwPort)
const bff = createServer({
  hermesHome: home,
  stateDir: join(home, 'runtime', 'bff'),
  gatewayUrl: `http://127.0.0.1:${gwPort}`,
  gatewayToken: 'T',
  allowedLogin: LOGIN,
  staticDir: '',
})
const addr = await bff.listen(0)
console.log('bff on', addr.port)

try {
  const ws = await Promise.race([
    wsConnect(addr.port, '/api/ws?replay=true', { 'tailscale-user-login': LOGIN }),
    new Promise((_, r) => setTimeout(() => r(new Error('wsConnect timeout')), 5000)),
  ])
  console.log('connected')
  ws.send(JSON.stringify({ jsonrpc: '2.0', id: 7, method: 'profiles.list' }))
  const reply = await Promise.race([
    ws.nextMessage(),
    new Promise((_, r) => setTimeout(() => r(new Error('nextMessage timeout')), 5000)),
  ])
  console.log('reply', reply)
  console.log('gateway seen', JSON.stringify(gateway.seen.map((s) => ({ upgrade: s.upgrade, url: s.url })), null, 0))
  ws.close()
} catch (e) {
  console.log('ERROR', e.message)
}
const t = (ms) => new Promise((_, r) => setTimeout(() => r(new Error('close timeout')), ms))
console.log('closing bff')
await Promise.race([bff.close(), t(3000)]).then(() => console.log('bff closed')).catch((e) => console.log('bff close', e.message))
console.log('closing gateway')
await Promise.race([gateway.close(), t(3000)]).then(() => console.log('gw closed')).catch((e) => console.log('gw close', e.message))
process.exit(0)
