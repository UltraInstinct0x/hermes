// Timed e2e for the home card: real BFF + the real plugin board in wall time + a phone poller reading
// /bff/running every 1.5 s (BotListView's beat) and mapping states the way the home card does.
// Run: node Box/bff/tests/e2e/drive-home-phase.mjs
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { request } from '../helpers.mjs'
import { jsonHeaders, ownerHeaders, startBff } from '../s07-harness.mjs'
import { KEY_ID, TEAM_ID, TOPIC, createFakeApns, makeKeyFile } from '../apns-harness.mjs'
import { INTAKE_PATH, INTAKE_SECRET_HEADER } from '../../apns-push.mjs'

const key = makeKeyFile(); const fake = createFakeApns(); const authority = await fake.listen()
const secretFile = path.join(key.dir, 'intake-secret')
const s = await startBff({ apns: { enabled: true, keyFile: key.file, keyId: KEY_ID, teamId: TEAM_ID, topic: TOPIC, environment: 'sandbox', intakeSecretFile: secretFile }, apnsAuthorityFor: () => authority })
const secret = fs.readFileSync(secretFile, 'utf8').trim()
const create = await request(s.port, '/bff/pair/create', { method: 'POST', headers: ownerHeaders })
const token = JSON.parse(create.text).url.split('#')[1]
const dev = JSON.parse((await request(s.port, '/bff/pair/redeem', { method: 'POST', headers: jsonHeaders, body: JSON.stringify({ token, deviceLabel: 'e2e', client: 'ios' }) })).text)
const bearer = { authorization: 'Bearer ' + dev.deviceToken, connection: 'close' }
const home = (st) => (st === 'speaking' ? 'speaking' : st === 'thinking' ? 'thinking' : st === 'waiting' ? 'waiting' : 'idle')
const polls = []; const hooks = []
let stop = false
// The phone: long poll (known + wait), then the 600 ms speaking hold every surface applies (SteadyAvatar).
let version = null
let shown = 'idle'; let holdTimer = null
const show = (raw) => {
  if (shown === 'speaking' && raw !== 'speaking') {
    if (!holdTimer) holdTimer = setTimeout(() => { holdTimer = null; shown = raw; polls.push({ at: Date.now() / 1000, card: shown }) }, 600)
    return
  }
  if (holdTimer) { clearTimeout(holdTimer); holdTimer = null }
  if (raw !== shown) { shown = raw; polls.push({ at: Date.now() / 1000, card: shown }) }
}
;(async () => { while (!stop) {
  const q = version ? `?known=${version}&wait=2` : ''
  const b = JSON.parse((await request(s.port, '/bff/running' + q, { method: 'GET', headers: bearer })).text)
  version = b.version
  show(home(b.states?.['oracle::hermesbot']?.state))
} })()
const py = spawn('python3', [new URL('./drive-home-phase.py', import.meta.url).pathname, `http://127.0.0.1:${s.port}${INTAKE_PATH}`, secret, INTAKE_SECRET_HEADER])
py.stderr.on('data', (d) => process.stderr.write(d))
for await (const chunk of py.stdout) for (const l of String(chunk).split('\n').filter(Boolean)) hooks.push(JSON.parse(l))
stop = true; await new Promise((r) => setTimeout(r, 1600))
const t0 = hooks[0].at
const firstCard = (state, after) => polls.find((p) => p.card === state && p.at >= after)
const at = (n) => hooks.find((h) => h.hook === n).at
const report = {
  hooks: hooks.map((h) => `${h.hook} +${(h.at - t0).toFixed(2)} s`),
  polls: polls.map((p) => `+${(p.at - t0).toFixed(2)} s card=${p.card}`),
  latency: {
    thinking: +(firstCard('thinking', t0).at - at('turn start')).toFixed(2),
    speaking: +(firstCard('speaking', at('first token')).at - at('first token')).toFixed(2),
    idle: +(firstCard('idle', at('turn end')).at - at('turn end')).toFixed(2),
    lastDeltaToSpeakingEnd: +(polls.find((p) => p.card !== 'speaking' && p.at > at('last delta')).at - at('last delta')).toFixed(2),
  },
  speakingBeforeEnd: polls.some((p) => p.card === 'speaking' && p.at < at('stream end')),
  droppedDuringPauses: polls.some((p) => p.card !== 'speaking' && p.at > at('first token') + 0.5 && p.at < at('last delta')),
}
console.log(JSON.stringify(report, null, 2))
await s.bff.close(); await fake.close()
const ok = report.speakingBeforeEnd && !report.droppedDuringPauses && report.latency.lastDeltaToSpeakingEnd >= 0.6 && report.latency.lastDeltaToSpeakingEnd <= 0.9
process.exit(ok ? 0 : 1)
