# Neo handoff

Start here when picking up Neo work in Fable, Codex, or Claude Code. Read the relevant spec, take one item from the queue, and report what you verified separately from what still needs a device or live service.

## 1. Repo & architecture map

| Repository | Start here |
| --- | --- |
| `UltraInstinct0x/hermes:neo` | Neo's iPhone app and embedded Watch companion (`dev.supersaiyan.hermesneo` and `.watchkitapp`). Generate `Neo.xcodeproj` with `xcodegen generate --spec neo.yml`; use the `Hermes` or `HermesWatch` scheme. Keep Neo behavior in `Neo/` behind small seams in shared code. |
| `vburojevic/hermes` | Upstream SwiftUI app and HermesKit. Fork `main` mirrors upstream; sync into `neo` via merge commits. Keep `Hermes.xcodeproj` and `project.yml` identical to upstream. |
| `UltraInstinct0x/hermes-bot-app` | Box-side backend for frontend (`box/bff/`), server-held calls (`box/call-hub/`), push and harness plugins (`box/hermes-bot-push/`, `box/hermes-bot-harness/`), and Oracle scripts (`box/scripts/`). Start with [S35: Bot architecture](https://github.com/UltraInstinct0x/hermes-bot-app/blob/main/specs/S35-hermes-neo-bot-architecture.md) and [S36: UX drift](https://github.com/UltraInstinct0x/hermes-bot-app/blob/main/specs/S36-hermes-neo-ux-drift.md). |
| `UltraInstinct0x/hermes-agent` | Gateway/runtime reference `eb729a56`. Never split Oracle's shared `hermes-gateway.service` multiplexer or patch `~/.hermes/hermes-agent` directly. Put box-specific behavior in plugins, config, or repo-owned `box/` code. |
| `UltraInstinct0x/hermes-mcp` | MCP bridge pinned to `6ae4887`. `mac-hermes` uses `poke-mac` (read/write); other clients use `poke` (read-only). |
| `UltraInstinct0x/hermes-voice-mode` | Agent `app_voice` tool and Desktop plugin for selecting the engine for the next call (`gpt-live` or `chained`). |

**Push boundary:** Keep upstream `hermes-app-push` unforked for notices. Use `hermes-bot-push` + BFF for Lock Screen clarify. Lock Screen approval waits on [NousResearch/hermes-agent#161474](https://github.com/NousResearch/hermes-agent/pull/161474).

## 2. PR quality, verification & upstream standard

- **One purpose per PR.** Neo PRs target `UltraInstinct0x/hermes:neo`, never `main`. List every upstream file touched (or “None”) in the PR body. Use the measurement command in [Neo drift](neo-drift.md) with `U=upstream/main N=HEAD` to check shared-file drift. No force-push, secrets, or changes to the store app (`co.caffeinatedcode.hermes`).
- **Verify on macOS.** Run these from the repo root. Use Xcode 27.2 for a clean iOS build: the 27.0 SDK lacks `GeometryProxy.reservedRegions` and newer toolbar APIs. Mac Debug and `swift test` work on 27.0; do not call a shimmed iOS build clean or commit a shim.

  ```sh
  (cd Packages/HermesKit && swift test)
  xcodegen generate --spec neo.yml
  xcodebuild -project Neo.xcodeproj -scheme Hermes -configuration Debug \
    -destination 'platform=macOS' -jobs 5 CODE_SIGNING_ALLOWED=NO build
  python3 -I Tools/mock-hermes/backend.py --port 19119 --gateway-port 18642
  ```

- **Prove the changed flow.** Run the Debug app end to end against the local mock with `-HERMES_BOOTSTRAP_URL http://127.0.0.1:18642`, `-HERMES_BOOTSTRAP_KEY dev-key-0123456789abcdef` (mock only), and `-HERMES_BOOTSTRAP_BACKEND http://127.0.0.1:19119`. See [mock scenarios](development.md). Attach light/dark screenshots and a walkthrough recording to UI PRs; state what is blocked or not applicable. Never point automated tests at a real gateway. Goku owns physical iPhone/Watch checks and installs Debug builds from Xcode; no TestFlight or Xcode Cloud.
- **Review and land.** Verify small changes locally with `[skip ci]`; run heavy CI only when ready and not while Goku is live testing (box runners share CPU with voice). Run Devin Review and resolve findings before pinging Goku. Use `command git commit` and check `git log -1 --format=%B` for AI `Co-authored-by` trailers before pushing. Goku squash merges into `neo` and removes any GitHub-added `Co-authored-by` lines from the squash message.
- **Upstream fixes and sync are separate.** Prove fixes in Neo first, then prepare one branch per fix from `vburojevic/hermes:main`, following its PR template and tests. The session token cannot open PRs there: hand Goku compare links and ready PR text. For an upstream sync, fast-forward fork `main` to upstream, then open a dedicated `main` → `neo` sync PR and land it as a **merge commit**, not a squash, to preserve ancestry.
- **Ask Goku first** before a merge, new network exposure, paid resources, credential changes, gateway restart, data deletion, release, global MCP/service changes, or upstream PR/issue. No NousResearch PRs until Goku says to open them.

## 3. Ordered remaining work queue

**Shipped**

- [`hermes` #34](https://github.com/UltraInstinct0x/hermes/pull/34): `hermesbot` queued-turn call fix merged into `neo`. Goku's real-device `hermesbot` call check is still pending.

**In flight / ready for review**

1. `hermes-bot-app`: call-hub archive fix, `session.archive` → `session.mutate` with `archive`.
2. [`hermes-bot-app` #174](https://github.com/UltraInstinct0x/hermes-bot-app/pull/174): SOUL iPhone rich-output source.
3. Upstream compare branches ready for Goku to open: [`command_is_exact`](https://github.com/vburojevic/hermes/compare/main...UltraInstinct0x:hermes-app-push-command-is-exact) and the [`CFBundleDisplayName` brand seam](https://github.com/vburojevic/hermes/compare/main...UltraInstinct0x:app-display-name-seam).

**Next, in order**

1. **S35 Phase 1:** Surface durable Kanban `blocked` / `needs_input` cards in Neo's top-level **Needs You** hub and on Watch. Use the Kanban cards rather than a second inbox store; answers go back as a comment and unblock.
2. **S35 Phases 2–3:** Wire the Twenty email/calendar cron feed and implement the Phase 3 harness rules. Goku's correction: an unattended session must decide, delegate, defer via `needs_input`, or continue other work. Do not implement a blanket ban on `clarify`.
3. **Isolated gateway fixture:** Run the three fixture-blocked S35 `not_run` probes in `box/hermes-bot-harness/probe_s35.py`: `clarify_timeout_prose_stop`, `approval_always_rule_key`, and `restart_open_prompt`. Use a disposable gateway, never the shared Oracle service.
4. **Optional:** Test the `hermes-live-voice` Codex OAuth GPT Live plugin; get Goku's approval before using credentials or paid resources.
