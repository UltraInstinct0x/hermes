#!/usr/bin/env node
/**
 * S18 live probe A11 (deploy truth). NOT run in cloud sessions: it needs the deployed box on the
 * tailnet. The owner runs it from the Mac after a BFF deploy.
 *
 *   BFF_URL=https://<box>.<tailnet>.ts.net node Box/bff/probes/probe-live-bff-current.mjs
 *
 * Optional:
 *   EXPECT_SHA=<commit>   the commit the box should run (default: the tip of origin/neo, read with
 *                         `git ls-remote`, so run it from a checkout with network access)
 *
 * It asks `GET /bff/health` which build runs and checks `build.sha` equals the expected commit.
 * `/bff/health` answers only a loopback peer, which `tailscale serve` is. It prints the build sha, the
 * time it was built and PASS or FAIL. It sends no credential and never prints a token.
 */

import { execFileSync } from 'node:child_process'

const base = (process.env.BFF_URL || '').replace(/\/$/, '')
if (!base) {
  console.error('Set BFF_URL=https://<box>.<tailnet>.ts.net first.')
  process.exit(2)
}

function git(...args) {
  try {
    return execFileSync('git', args, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim()
  } catch {
    return ''
  }
}

function expectedSha() {
  const fromEnv = (process.env.EXPECT_SHA || '').trim().toLowerCase()
  if (fromEnv) return { sha: fromEnv, source: 'EXPECT_SHA' }
  const remote = git('ls-remote', 'origin', 'refs/heads/neo').split(/\s+/)[0]
  return remote ? { sha: remote.toLowerCase(), source: 'origin/neo' } : { sha: '', source: 'unavailable' }
}

let failures = 0
const check = (name, ok, detail = '') => {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : `  ${detail}`}`)
  if (!ok) failures++
}

let health = null
try {
  const res = await fetch(`${base}/bff/health`, { headers: { accept: 'application/json' } })
  const text = await res.text()
  check('health answers 200', res.status === 200, `HTTP ${res.status}`)
  try {
    health = JSON.parse(text)
  } catch {
    check('health is JSON', false, text.slice(0, 80))
  }
} catch (err) {
  check('health is reachable', false, String(err?.cause?.code ?? err?.message ?? err).slice(0, 120))
}

if (health) {
  check('health ok:true', health.ok === true)
  const build = health.build ?? null
  check(
    'health carries build {sha, builtAt} (null means the deploy step did not write the build file, or the BFF predates it)',
    Boolean(build?.sha),
    `build=${JSON.stringify(build)}`,
  )
  const expected = expectedSha()
  if (!expected.sha) {
    check('expected commit is known (set EXPECT_SHA, or run with network access to origin)', false)
  } else if (build?.sha) {
    const same = build.sha === expected.sha || expected.sha.startsWith(build.sha) || build.sha.startsWith(expected.sha)
    check(`box build.sha equals ${expected.source}`, same, `box=${build.sha} expected=${expected.sha}`)
    if (!same) {
      const behind = git('rev-list', '--count', `${build.sha}..${expected.sha}`)
      if (behind) console.log(`      the box build is ${behind} commit(s) behind ${expected.source}`)
    }
  }
  console.log(`RECORD build.sha=${build?.sha ?? 'null'} builtAt=${build?.builtAt ?? 'null'} uptime=${health.uptime ?? '?'}s`)
}

console.log(failures ? `\n${failures} check(s) failed` : '\nall checks passed')
process.exit(failures ? 1 : 0)
