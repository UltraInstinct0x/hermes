// The deployment kit (S19 phase 2): the file set the box needs, the systemd unit and the deploy script.
// Nothing here touches a box: the script runs with `--dry-run` and with fake ssh and rsync on the PATH.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { execFileSync, spawnSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..')
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), 'utf8')
const manifest = () => read('box/call-hub/deploy-files.txt').split('\n').filter((l) => l.trim() && !l.trim().startsWith('#'))

/** Every file reachable from `entries` through relative static imports and `import()` of a literal path. */
function importGraph(entries) {
  const seen = new Set()
  const visit = (rel) => {
    if (seen.has(rel)) return
    seen.add(rel)
    const src = read(rel)
    const dir = path.posix.dirname(rel)
    for (const m of src.matchAll(/(?:from|import\()\s*['"](\.[^'"]+)['"]/g)) visit(path.posix.normalize(path.posix.join(dir, m[1])))
    // the process entry loads the vendored client with a computed path: name it here so it is in the set
    if (rel === 'box/call-hub/server.mjs' && /'vendor',\s*'hermes-shared\.mjs'/.test(src)) visit('vendor/hermes-shared.mjs')
  }
  entries.forEach(visit)
  return [...seen].sort()
}

test('the deploy manifest is exactly the import graph of the hub entry, plus the greeting pools and the two reference files', () => {
  const code = manifest().filter((f) => f.endsWith('.mjs'))
  assert.deepEqual(code, importGraph(['box/call-hub/server.mjs']), 'deploy-files.txt drifted from what server.mjs imports')
  assert.deepEqual(manifest().filter((f) => !f.endsWith('.mjs')).sort(), ['box/call-hub/README.md', 'box/call-hub/hermes-bot-call-hub.service', 'electron/voice-fillers.pools.json'])
  for (const f of manifest()) assert.ok(fs.existsSync(path.join(ROOT, f)), `${f} is in the manifest but not in the repo`)
})

test('the manifest never ships tests, dependencies, env files or anything that looks like a secret', () => {
  for (const f of manifest()) {
    assert.equal(/(^|\/)tests?\/|node_modules|\.test\.|\.env|secret|^\.|\.\./.test(f), false, f)
  }
})

test('the hub code needs nothing from node_modules: every non-relative import is a node: builtin', () => {
  for (const f of manifest().filter((x) => x.endsWith('.mjs'))) {
    for (const m of read(f).matchAll(/(?:from|import\()\s*['"]([^.'"][^'"]*)['"]/g)) assert.match(m[1], /^node:/, `${f} imports ${m[1]}`)
  }
})

test('the systemd unit: service node, loopback hub on its own port, secrets by file only, restart policy', () => {
  const unit = read('box/call-hub/hermes-bot-call-hub.service')
  assert.match(unit, /^ExecStart=\/home\/ubuntu\/\.hermes\/tools\/node-26\.7\.0-linux-arm64\/bin\/node \/home\/ubuntu\/hermes-bot\/call-hub\/box\/call-hub\/server\.mjs$/m)
  assert.match(unit, /^Environment=HERMES_BOT_HUB_PORT=8792$/m, 'the BFF already owns 8791 on the box')
  assert.match(unit, /^Environment=HERMES_BOT_HUB_GATEWAY_URL=http:\/\/127\.0\.0\.1:9130$/m)
  assert.match(unit, /^Environment=HERMES_BOT_HUB_STATE_DIR=\/home\/ubuntu\/\.hermes\/runtime\/bot-hub$/m)
  assert.match(unit, /^EnvironmentFile=\/home\/ubuntu\/\.secrets\/hermes-serve\.env$/m)
  assert.match(unit, /^Restart=on-failure$/m)
  assert.match(unit, /^WantedBy=default\.target$/m)
  // no secret value and no widening of the bind
  assert.equal(/HERMES_BOT_HUB_SECRET=[0-9a-f]{16,}|TOKEN=\S{8,}/.test(unit), false)
  assert.equal(/0\.0\.0\.0|HOST=/.test(unit), false)
  // the active (non-comment) lines never set the secret itself
  assert.equal(unit.split('\n').some((l) => /^Environment=HERMES_BOT_HUB_SECRET/.test(l)), false)
})

test('deploy-call-hub.sh parses, and a dry run makes no ssh or rsync call and prints the commands without running them', () => {
  assert.doesNotThrow(() => execFileSync('bash', ['-n', path.join(ROOT, 'scripts/deploy-call-hub.sh')]))
  const bin = fs.mkdtempSync(path.join(os.tmpdir(), 'deploy-fakes-'))
  const marker = path.join(bin, 'called')
  for (const name of ['ssh', 'rsync', 'scp', 'systemctl']) {
    fs.writeFileSync(path.join(bin, name), `#!/bin/sh\necho "${name} $*" >> "${marker}"\nexit 1\n`, { mode: 0o755 })
  }
  const run = spawnSync('bash', [path.join(ROOT, 'scripts/deploy-call-hub.sh'), '--dry-run', '--allow-dirty', '--host', 'fake-box'], {
    cwd: ROOT,
    env: { ...process.env, PATH: `${bin}${path.delimiter}${process.env.PATH}` },
    encoding: 'utf8',
  })
  assert.equal(run.status, 0, run.stderr)
  assert.equal(fs.existsSync(marker), false, `the dry run must not call ssh or rsync: ${fs.existsSync(marker) ? fs.readFileSync(marker, 'utf8') : ''}`)
  for (const f of manifest()) assert.ok(run.stdout.includes(f), `${f} missing from the plan`)
  assert.match(run.stdout, /\{"sha":"[0-9a-f]{7}","builtAt":"\d{4}-\d\d-\d\dT[\d:]+Z"\}/)
  assert.match(run.stdout, /Nothing below was run/)
  assert.match(run.stdout, /systemctl --user restart hermes-bot-call-hub/)
  assert.match(run.stdout, /BFF_CALL_HUB_URL=http:\/\/127\.0\.0\.1:8792/)
  assert.equal(/TOKEN=|HERMES_BOT_HUB_SECRET=/.test(run.stdout), false)
})

test('the deploy script syntax-checks with the service node, stages before it promotes, and restarts nothing itself', () => {
  const script = read('scripts/deploy-call-hub.sh')
  const lines = script.split('\n').filter((l) => !l.trim().startsWith('#'))
  const body = lines.join('\n')
  assert.match(body, /\$SERVICE_NODE --check/)
  assert.match(body, /\$SERVICE_NODE --input-type=module -e .*import\('\.\/box\/call-hub\/server\.mjs'\)/)
  assert.ok(body.indexOf('--files-from') < body.indexOf('--check') && body.indexOf('--check') < body.indexOf('rsync -a --delete'), 'stage, then check, then promote')
  assert.match(body, /build\.json/)
  // restart commands appear only inside the printed heredoc after the deploy, never as executed statements
  const executed = body.slice(0, body.indexOf('cat <<EOF'))
  assert.equal(/systemctl/.test(executed), false)
})

test('build.json: the hub health reads {sha, builtAt} the way the BFF does and ignores anything else', async () => {
  const { readBuildInfo } = await import('../server.mjs')
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'hub-build-'))
  const file = path.join(dir, 'build.json')
  fs.writeFileSync(file, '{"sha":"ABCDEF1","builtAt":"2026-10-12T10:00:00Z","token":"never"}')
  assert.deepEqual(readBuildInfo(file), { sha: 'abcdef1', builtAt: '2026-10-12T10:00:00Z' })
  fs.writeFileSync(file, '{"sha":"not a sha"}')
  assert.equal(readBuildInfo(file), null)
  assert.equal(readBuildInfo(path.join(dir, 'missing.json')), null)
})
