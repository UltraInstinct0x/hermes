# Neo handoff

Start here when picking up Neo work in Fable, Codex, or Claude Code. Read the relevant spec, take one item from the queue, and report what you verified separately from what still needs a device or live service.

## 1. Repo & architecture map

| Repository | Start here |
| --- | --- |
| `UltraInstinct0x/hermes:neo` | Neo's iPhone app and embedded Watch companion (`dev.supersaiyan.hermesneo` and `.watchkitapp`). Generate `Neo.xcodeproj` with `xcodegen generate --spec neo.yml`; use the `Hermes` or `HermesWatch` scheme. Keep Neo behavior in `Neo/` behind small seams in shared code. |
| `vburojevic/hermes` | Upstream SwiftUI app and HermesKit. Fork `main` mirrors upstream; sync into `neo` via merge commits. Keep `Hermes.xcodeproj` and `project.yml` identical to upstream. |
| `UltraInstinct0x/hermes:neo` `Box/` and `Tools/` | Box-side code, moved from `hermes-bot-app` on 2026-12-09 (see [Box](../Box/README.md)). `Box/bff/` is the backend for frontend. `Box/call/` holds server-held calls: the hub in `Box/call/box/call-hub/` and the voice modules it imports, laid out like the box's `~/hermes-bot/call-hub`. `Box/scripts/` holds the BFF and harness deploy scripts and the Oracle scripts. The box's Hermes plugins (`hermes-bot-*`, `box-voice`, `mem0-goku`, `telegram-bridge`, `hermes-fork-sync`, `serve-restart-guard`, `human-input-notify`) are in `Tools/<plugin>/`, next to upstream's `Tools/hermes-app-push`. |
| `UltraInstinct0x/hermes-bot-app` | Being retired. Read-only for box code from 2026-12-09: change `Box/` and `Tools/` here instead. Still the only home of the persona sources (`box/hermes-persona`, kept private) and the specs, for example [S35: Bot architecture](https://github.com/UltraInstinct0x/hermes-bot-app/blob/main/specs/S35-hermes-neo-bot-architecture.md) and [S36: UX drift](https://github.com/UltraInstinct0x/hermes-bot-app/blob/main/specs/S36-hermes-neo-ux-drift.md). |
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

Last updated 2026-12-10.

**Shipped**

- `hermes` into `neo`: [#34](https://github.com/UltraInstinct0x/hermes/pull/34) queued-turn call fix, [#36](https://github.com/UltraInstinct0x/hermes/pull/36) Codex-lane results spoken whole, [#38](https://github.com/UltraInstinct0x/hermes/pull/38) Talk screen and Bot hang-up, [#40](https://github.com/UltraInstinct0x/hermes/pull/40) Board cards in Needs You and on the Watch (S35 Phase 1), [#41](https://github.com/UltraInstinct0x/hermes/pull/41) Grok Live as a Talk engine, [#42](https://github.com/UltraInstinct0x/hermes/pull/42) Realtime captions, [#43](https://github.com/UltraInstinct0x/hermes/pull/43) This App filter, [#44](https://github.com/UltraInstinct0x/hermes/pull/44) sidebar: Tasks renamed Routines, All Bots and Skills in the gateway menu.
- `hermes-bot-app`: [#174](https://github.com/UltraInstinct0x/hermes-bot-app/pull/174) SOUL rich output, [#179](https://github.com/UltraInstinct0x/hermes-bot-app/pull/179) call-hub archive via `session.mutate`, [#180](https://github.com/UltraInstinct0x/hermes-bot-app/pull/180) Twenty mail and calendar feed (S35 Phase 2, deployed), [#181](https://github.com/UltraInstinct0x/hermes-bot-app/pull/181) harness rules (S35 Phase 3, deployed 2026-12-09, all rules in `shadow`), [#183](https://github.com/UltraInstinct0x/hermes-bot-app/pull/183) disposable-gateway S35 probes, [#185](https://github.com/UltraInstinct0x/hermes-bot-app/pull/185) Grok Live relay (deployed 2026-12-09).
- Still waiting on Goku's real-device checks: the `hermesbot` call (#34), and the Talk changes above.

**Shipped since (2026-12-09)**

- `hermes` into `neo`: [#39](https://github.com/UltraInstinct0x/hermes/pull/39) phone for your Bots (sealed phone-change pushes, "Phone change alerts" setting), [#45](https://github.com/UltraInstinct0x/hermes/pull/45) queue docs, [#46](https://github.com/UltraInstinct0x/hermes/pull/46) Tasks feed v1, [#47](https://github.com/UltraInstinct0x/hermes/pull/47) Tasks v2 ("Sent you", "Couldn't send", "Follow-up it set itself"), [#48](https://github.com/UltraInstinct0x/hermes/pull/48) honest coverage lines and Routines for every Bot, [#49](https://github.com/UltraInstinct0x/hermes/pull/49) bottom nav with pinned slots, [#50](https://github.com/UltraInstinct0x/hermes/pull/50) script-run output inline, run chats on top, one title and scroll memory per place, [#53](https://github.com/UltraInstinct0x/hermes/pull/53) nav cleanup (filter pills, one stack per slot, "Search or ask Hermes").
- `hermes-bot-app` (deployed 2026-12-09): [#184](https://github.com/UltraInstinct0x/hermes-bot-app/pull/184) phone plugin and BFF sealing, [#186](https://github.com/UltraInstinct0x/hermes-bot-app/pull/186) harness runs route (`delivery_outcome`, no fork PR needed).

**In flight**

1. **Tasks fixes** (`neo-tasks-chats-output`): chats from Discord, Telegram and the app leave Tasks (only `cron`, `kanban` and `subagent` sessions count, [Neo tasks](neo-tasks.md) §2); #53's two stale UI tests use the pills and slot 1's pin.
   - **Full script output: done, without box code.** No cron route serves an output doc, but the dashboard's own file preview (`GET /api/fs/read-text`, which the Inspector already uses) reads it at `<hermes_home>/cron/output/<job>/<stem>.md`, the home from `GET /api/cron/jobs/{id}`; refusals keep the preview ([Neo tasks](neo-tasks.md) §4a). No `hermes-bot-harness` route is needed.
2. **Library v1** (`neo-library-v1`, in review): slot 3's default, the search-or-ask results hand off to it, artifacts, media and files from the newest page of each recent chat indexed on the device (metadata only, per gateway), and the nav's Tasks dot lit only by Tasks' allowlist ([Neo library](neo-library.md); what's left in its §6).
3. **Box code into this repo** (`neo-box-move`, in review): `box/` of `hermes-bot-app`@c2862193 copied to `Box/` and `Tools/`, plus the box-only plugins `hermes-bot-fleet` and `hermes-bot-vault-secret` and the Mac plugin `human-input-notify`, with personal values replaced by env placeholders. After it lands, make the next box PRs here, then retire `hermes-bot-app`. Before you deploy from the new paths, read the PR's "Open for Goku" list (the call-hub hotfix `030f27cd` and the clipboard env).
4. **Fixes from Goku's 2026-12-09 phone test** ([#58](https://github.com/UltraInstinct0x/hermes/pull/58), `neo-cards-compact-phone`, in review): a card's Open Chat opens the chat in the profile that made it, and Inspect opens the card; the chat badge and Needs You share one rule (`BoardCardAttention`: a `transient` or gave-up card is "Stopped", with Retry and Mark Done) and the badge's panel is full width; `/compact` and `/new` go through `session.mutate` on the session authority; the Board pin opens the gateway's default board, then the last one used; a Bot-to-Bot message reads "Waiting for a reply", Stop ends it, and it ends after 30 minutes; a waiting phone change is an Approve/Decline card in Needs You and in the asking Bot's chat. Left for later: the phone plugin records no requester, and the box doesn't route a `message_agent` reply back to the asker.

5. **Chat fixes from Goku's 2026-12-10 phone test** (`neo-chat-fixes-1210`, in review): new Bot Chats are created as the desktop (`gui` on the session authority), so a Bot is told Markdown renders; a `message_agent` delivery is never a Terminal job and its step opens the other Bot's chat; a phone change keeps its state on the asking step (waiting, then Approved, Declined or Applied with the time) and stacks over other requests; the chat list's keyboard goes away with a button, a tap or a drag. Existing Bot Chats filed as `cli` are fixed box-side.

**Decided (2026-12-10)**

These are settled; build to them, don't reopen them.

- **(a) Answers in Needs You reach the asking Bot at once.** An answer Goku gives in Needs You, a phone change's Approve or Decline included, reaches the Bot that asked immediately and starts a turn in its chat; the Bot may answer `[SILENT]`. Built box-side: box PR #63 (phone outcomes; Board-card answers still don't wake the asking chat).
- **(b) A Bot closes what a chat already answered.** When a chat has already answered a pending Needs You item, the Bot closes that item itself. Built box-side with (a): box PR #63 (phone outcomes; Board-card answers still don't wake the asking chat).
- **(c) The phone card stays in the chat with its answer.** The asking step keeps the change's state for good ([Neo phone](neo-phone.md) §2); the app side shipped in `neo-chat-fixes-1210`.
- **(d) Bot-to-Bot messages are never terminal jobs.** Not in the Terminal, its count or the composer's chip, in any state; their step opens the other Bot's chat ([Background processes](background-processes.md) §4); shipped in `neo-chat-fixes-1210`.

**Next, in order**

1. **Harness rules out of shadow:** from 2026-12-16, count hits (`receipts.sqlite3`, `source='rule'`) and enable in this order: `clarify_unanswered`, `completion_evidence`, `external_action` (#181's runbook).
2. **Drift down:** shared-file drift is over target; shrink it where a Neo seam can replace an edit.
3. **Optional:** test the `hermes-live-voice` Codex OAuth GPT Live plugin; get Goku's approval before using credentials or paid resources.

**Waiting on Goku**

- Real-device checks: the `hermesbot` call (#34), the Talk changes (#38, #41, #42), the first real phone change through `hermesbot`.
- Upstream compare branches to open: [`command_is_exact`](https://github.com/vburojevic/hermes/compare/main...UltraInstinct0x:hermes-app-push-command-is-exact) and the [`CFBundleDisplayName` brand seam](https://github.com/vburojevic/hermes/compare/main...UltraInstinct0x:app-display-name-seam). Also the `CronRun` script-output fix from #50, which fixes the same bug in upstream's Tasks.
- `hermes-bot-app` open PRs: #176 (push plugins counted by role) and #153 (Bloub vendor, idle since 2026-10-25): merge, rework or close.
