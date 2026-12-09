/**
 * Isolated BFF for the phone-alerts end-to-end check: the real server.mjs on its own port and state dir, a real
 * `hermes serve --isolated` behind it, and a FAKE APNs (HTTP/2) that records every push instead of reaching Apple.
 * Nothing here touches the live BFF (8791), its state or its devices.
 *
 *   E2E_DIR=<scratch> E2E_PORT=8891 E2E_GATEWAY=http://127.0.0.1:9219 E2E_TOKEN_FILE=<file> node isolated-bff.mjs
 *
 * Every BFF log line goes to <E2E_DIR>/bff.log; every fake-APNs push to <E2E_DIR>/apns.jsonl.
 */
import fs from 'node:fs'
import path from 'node:path'

import { createServer } from '../../server.mjs'
import { KEY_ID, TEAM_ID, TOPIC, createFakeApns, makeKeyFile } from '../apns-harness.mjs'

const dir = process.env.E2E_DIR
const port = Number(process.env.E2E_PORT || 8891)
const stateDir = path.join(dir, 'bffstate')
const logFile = path.join(dir, 'bff.log')
const apnsFile = path.join(dir, 'apns.jsonl')
const stamp = () => new Date().toISOString().slice(11, 23)
const log = (line) => fs.appendFileSync(logFile, `${stamp()} ${line}\n`)

const key = makeKeyFile()
const fake = createFakeApns({
  respond: (req) => {
    fs.appendFileSync(apnsFile, `${JSON.stringify({ at: stamp(), token: String(req.token).slice(0, 6), pushType: req.headers['apns-push-type'], body: req.body })}\n`)
    return { status: 200 }
  },
})
const authority = await fake.listen()
const bff = createServer({
  hermesHome: path.join(dir, 'profiles', 'e2ebot'),
  stateDir,
  gatewayUrl: process.env.E2E_GATEWAY,
  gatewayToken: fs.readFileSync(process.env.E2E_TOKEN_FILE, 'utf8').trim(),
  allowedLogin: 'owner@example.com',
  log,
  apns: { enabled: true, keyFile: key.file, keyId: KEY_ID, teamId: TEAM_ID, topic: TOPIC, environment: 'sandbox', intakeSecretFile: path.join(stateDir, 'push-intake-secret') },
  apnsAuthorityFor: () => authority,
})
await bff.listen(port, '127.0.0.1')
log(`[e2e] isolated bff on 127.0.0.1:${port} -> ${process.env.E2E_GATEWAY}`)
