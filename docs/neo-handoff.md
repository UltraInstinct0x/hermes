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

### Neo autonomy PR 1: pilot acceptance (observation only)

The PR does not install, restart, dispatch, classify, recover, change permissions or retire
anything on Oracle/Box. Complete these steps **after merge and separate approval** for the
existing `hermesbot` pilot profile, its approved Board, and the exact test providers/models.
Do not enroll another profile or change an approval mode to make the checks pass.

1. **Baseline and cleanup inventory.** From the Neo checkout, run
   `python Tools/hermes-bot-harness/baseline.py --agent "$AGENT_SRC" --profile-home "$PILOT_HOME" --json`
   and retain its content-free output privately. Separately compare the *running* old bot-app,
   BFF and call-hub service and hook registries, active cron jobs, push-sender and Needs You
   ownership, and last successful ticks with the intended registry. Record unknown or unavailable
   separately from inactive; list potential leftovers and owners without removing them. Check
   session heartbeat separately from the cron ticker and Kanban dispatcher: an advancing cron
   stamp proves neither the idle-session heartbeat nor the Board dispatcher.
2. **Record the pilot manifest.** Under the existing harness's settings for the pilot only, set
   `autonomy_observation: true` and `kanban_board: <approved-board>`. It records opaque session
   and run joins and request tool names/schema digests, not tool args, prompts, claim locks or
   responses. A null schema list means unavailable, not no tools. Compare the first usable
   request on each of two approved providers and a small model. After reviewing the inventory,
   the optional `autonomy_inventory` setting attaches it to each session manifest:
   `project` and `mem0_route` (hashed), `skills` (name → version), `plugins`
   (name → enabled/disabled/unavailable), `supersaiyan_tools` (offered MCP name → read/write),
   and `neo_surfaces` (surface → available/unavailable/unverified). Its `read_only_sources`
   entries (`ledger`, `board`, `open_decisions`, `vault`) take `status`
   (available/unavailable/unverified); available entries may include `id`, `revision`
   (both hashed), `checked_at` (epoch seconds) and `freshness` (fresh/stale/unknown).
   The manifest tags them with the pilot profile and does not read these sources, grant rights,
   or inject metadata into the model prompt. Never supply source content, connection details or
   credentials. Do not treat a configured source or offered tool as handler access evidence.
3. **Trace one synthetic card.** On the approved Board, use the native dispatcher for a single
   harmless pilot card; expect one claim, one run and one spawn. Separately exercise a goal-mode
   card with a controlled judge `BLOCKED` outcome. Run
   `python -m Tools.hermes-bot-harness.autonomy --database "$BOARD_DB" --board "$BOARD_SLUG" --pilot-card "$CARD_ID"`.
   Match its opaque run to the `autonomy-run` receipt cursor, then match the session account
   to `autonomy-manifest`. Record the block kind, native notifier delivery, Neo Board/Tasks and
   Needs You appearance, and count cards/dispatches/sends for the same occurrence. An untyped
   block can appear in Neo today; record what happened, do not reclassify it or create a new notifier.
4. **Permission evidence.** On each approved model, exercise a safe in-workspace terminal read
   and a denied out-of-scope call, an authorized read-only MCP handler and a denied profile/source,
   a harmless cron invocation under its existing unattended policy, and the matching Neo approval
   prompt and handler. Verify the handler result or absence of side effects, not the model's claim.
   Record the session/card/run and hook or handler outcome; permission escapes and double dispatch
   must both be zero. If a live route cannot be safely tested, mark it unverified.
5. **Off-box liveness.** In the root gateway profile, enable only the existing harness with
   `autonomy_dispatch_tick: true` and the same `kanban_board`. This opt-in registers just a tick
   observer there (no policy hooks). Export only the timestamp from successful non-dry-run
   native dispatch to a remote host using an **existing approved private transport**:
   `python -m Tools.hermes-bot-harness.autonomy --database "$DISPATCH_RECEIPTS_DB" --board "$BOARD_SLUG" --dispatch-tick --supervisor-ledger "$RECOVERY_LEDGER"`,
   with `DISPATCH_RECEIPTS_DB` the root's
   `plugin-data/hermes-bot-harness/dispatcher/receipts.sqlite3` and `RECOVERY_LEDGER` the pilot
   profile's `plugin-data/hermes-bot-harness/hermesbot/recovery/ledger.sqlite3` under the Hermes
   root. Transfer the JSON atomically and
   keep its original timestamp; never refresh it with a cron heartbeat or file mtime. On a different
   machine, schedule:

   ```sh
   python Tools/hermes-bot-harness/gateway_watch.py --health-url "$GATEWAY_HEALTH_URL" \
     --tick-file "$TICK_JSON" --state "$WATCH_STATE" --max-tick-age 180
   ```

   Use the approved private gateway health URL and an independently hosted HTTPS alert receiver in
   `NEO_WATCH_ALERT_URL` (optional bearer via `NEO_WATCH_ALERT_TOKEN`). Keep the local state under a
   private writable directory, one state database per target. A healthy poll does not alert; missing
   or stale tick JSON and unreachable gateway generate distinct down/recovered transitions. The
   receiver must deduplicate by `Idempotency-Key` if a send succeeded just before a connection or
   local crash. Verify both outages and recovery in a disposable setup, not by stopping the real
   gateway. The watcher neither restarts anything nor uses Hermes to send alerts. It also reads the
   `last_supervisor_run` timestamp from the same JSON when present and raises one `supervisor`
   down/recovered notice when the Recovery supervisor has not had a successful tick within
   `--max-tick-age`; a tick file without that key leaves the supervisor check off. If a private
   route or independent receiver is not already available, stop before creating one. Rollback:
   stop the watcher and turn off the two observer settings; native execution is unchanged.

Run the synthetic baseline with `python Tools/hermes-bot-harness/eval_wakes.py`. The existing
offline thresholds are ≥60 cases, ≥90% precision, ≥90% recall, ≥95% restraint, and no reason
mismatches; the report includes correct/false/missed interventions and correct silences. These are
synthetic thresholds, not a measured live acceptance rate. The fork-sync gate tests each rebased
Agent candidate; any manual update path must run the same contract in an isolated home:

```sh
test_home=$(mktemp -d)
env -i PATH="$PATH" HOME="$test_home" HERMES_HOME="$test_home" HERMES_RUNTIME_DIR="$test_home/runtime" \
  HERMES_DISABLE_LAZY_INSTALLS=1 PYTHONPATH="$AGENT_SRC" \
  "$AGENT_PYTHON" -B Tools/hermes-bot-harness/tests/agent_autonomy_contract.py
```

Last updated 2026-12-10.

**Shipped**

- `hermes` into `neo`: [#34](https://github.com/UltraInstinct0x/hermes/pull/34) queued-turn call fix, [#36](https://github.com/UltraInstinct0x/hermes/pull/36) Codex-lane results spoken whole, [#38](https://github.com/UltraInstinct0x/hermes/pull/38) Talk screen and Bot hang-up, [#40](https://github.com/UltraInstinct0x/hermes/pull/40) Board cards in Needs You and on the Watch (S35 Phase 1), [#41](https://github.com/UltraInstinct0x/hermes/pull/41) Grok Live as a Talk engine, [#42](https://github.com/UltraInstinct0x/hermes/pull/42) Realtime captions, [#43](https://github.com/UltraInstinct0x/hermes/pull/43) This App filter, [#44](https://github.com/UltraInstinct0x/hermes/pull/44) sidebar: Tasks renamed Routines, All Bots and Skills in the gateway menu.
- `hermes-bot-app`: [#174](https://github.com/UltraInstinct0x/hermes-bot-app/pull/174) SOUL rich output, [#179](https://github.com/UltraInstinct0x/hermes-bot-app/pull/179) call-hub archive via `session.mutate`, [#180](https://github.com/UltraInstinct0x/hermes-bot-app/pull/180) Twenty mail and calendar feed (S35 Phase 2, deployed), [#181](https://github.com/UltraInstinct0x/hermes-bot-app/pull/181) harness rules (S35 Phase 3, deployed 2026-12-09, all rules in `shadow`), [#183](https://github.com/UltraInstinct0x/hermes-bot-app/pull/183) disposable-gateway S35 probes, [#185](https://github.com/UltraInstinct0x/hermes-bot-app/pull/185) Grok Live relay (deployed 2026-12-09).
- Still waiting on Goku's real-device checks: the `hermesbot` call (#34), and the Talk changes above.

**Shipped since (2026-12-09)**

- `hermes` into `neo`: [#39](https://github.com/UltraInstinct0x/hermes/pull/39) phone for your Bots (sealed phone-change pushes, "Phone change alerts" setting), [#45](https://github.com/UltraInstinct0x/hermes/pull/45) queue docs, [#46](https://github.com/UltraInstinct0x/hermes/pull/46) Tasks feed v1, [#47](https://github.com/UltraInstinct0x/hermes/pull/47) Tasks v2 ("Sent you", "Couldn't send", "Follow-up it set itself"), [#48](https://github.com/UltraInstinct0x/hermes/pull/48) honest coverage lines and Routines for every Bot, [#49](https://github.com/UltraInstinct0x/hermes/pull/49) bottom nav with pinned slots, [#50](https://github.com/UltraInstinct0x/hermes/pull/50) script-run output inline, run chats on top, one title and scroll memory per place, [#53](https://github.com/UltraInstinct0x/hermes/pull/53) nav cleanup (filter pills, one stack per slot, "Search or ask Hermes").
- `hermes-bot-app` (deployed 2026-12-09): [#184](https://github.com/UltraInstinct0x/hermes-bot-app/pull/184) phone plugin and BFF sealing, [#186](https://github.com/UltraInstinct0x/hermes-bot-app/pull/186) harness runs route (`delivery_outcome`, no fork PR needed).

**Shipped 2026-12-09/10** (all merged into `neo`; box parts deployed, app installed on Goku's iPhone)

- [#54](https://github.com/UltraInstinct0x/hermes/pull/54) Tasks only Bot work + full script output; [#55](https://github.com/UltraInstinct0x/hermes/pull/55) Library v1; [#56](https://github.com/UltraInstinct0x/hermes/pull/56) box code into `Box/` and `Tools/`; [#57](https://github.com/UltraInstinct0x/hermes/pull/57) call-hub lazy resume.
- [#58](https://github.com/UltraInstinct0x/hermes/pull/58) cards open in their profile, `/compact` on the session authority, phone changes in Needs You; [#61](https://github.com/UltraInstinct0x/hermes/pull/61) Bot Chats created as `gui`, Bot messages not Terminal jobs, phone card stays in the chat, keyboard hides; [#62](https://github.com/UltraInstinct0x/hermes/pull/62) Library to the design, read back through past chats; [#67](https://github.com/UltraInstinct0x/hermes/pull/67) desktop surface (`MEDIA:` and `::preview` cards, desktop requests answered).
- Box: [#59](https://github.com/UltraInstinct0x/hermes/pull/59)/[#60](https://github.com/UltraInstinct0x/hermes/pull/60) mem0 supersede judge, lost-write retry, `mem0-goku` at official-plugin parity (box and Mac, not `hermesvoice`); [#63](https://github.com/UltraInstinct0x/hermes/pull/63) phone outcome starts a turn, app-surface prompt section, Bots close settled items; [#65](https://github.com/UltraInstinct0x/hermes/pull/65) a Board answer wakes the chat that raised the card.

**In flight**

- Nothing.

**Decided (2026-12-10)**

These are settled; build to them, don't reopen them.

- **(a) Answers in Needs You reach the asking Bot at once.** An answer Goku gives in Needs You, a phone change's Approve or Decline included, reaches the Bot that asked immediately and starts a turn in its chat; the Bot may answer `[SILENT]`. Built box-side: box PRs #63 (phone outcomes) and #65 (Board-card answers wake the chat that raised the card).
- **(b) A Bot closes what a chat already answered.** When a chat has already answered a pending Needs You item, the Bot closes that item itself. Built box-side with (a): box PR #63.
- **(c) The phone card stays in the chat with its answer.** The asking step keeps the change's state for good ([Neo phone](neo-phone.md) §2); the app side shipped in `neo-chat-fixes-1210`.
- **(d) Bot-to-Bot messages are never terminal jobs.** Not in the Terminal, its count or the composer's chip, in any state; their step opens the other Bot's chat ([Background processes](background-processes.md) §4); shipped in `neo-chat-fixes-1210`.

**Next, in order**

1. **Harness rules:** on hermesbot `clarify_unanswered` and `external_action` enforce since 2026-12-09; `completion_evidence` stays in shadow until a few real Kanban completions show its hits (`receipts.sqlite3`, `source='rule'`), then enforce it.
2. **Drift down:** shared-file drift is over target; shrink it where a Neo seam can replace an edit.
3. **Optional:** test the `hermes-live-voice` Codex OAuth GPT Live plugin; get Goku's approval before using credentials or paid resources.
4. **Board decisions as choices (requested 2026-12-15).** A card blocked with `needs_input` carries only a free-text reason (`block_task` has no choices field), so Needs You asks Goku for typed answers. A running card should ask its decision with `clarify` and choices instead, and Needs You should show those choices as a choice widget. Fold into the Decision bridge (autonomy PR 3) unless it lands earlier; until then, whoever creates a card that needs Goku's input asks the questions with choices outside the card and records the answers on it.

**Waiting on Goku**

- Real-device checks, none done yet: the `hermesbot` call (#34); the Talk changes (#38, #41, #42); `/compact` once in hermesbot's Bot Chat (picks up #63's prompt sections); a phone change approved, expecting the Bot to hear it (#63); a new Board card answered in Needs You, expecting the raising chat to wake (#65; cards made before 2026-12-10 08:34Z wake nothing); Library, file and preview cards (#62, #67).
- Memory: grade the baseline (`~/.hermes-memory-eval/baseline-2026-12-09.json`, on the Mac, not in git), then ask hermesbot to plan and run the mem0 cleanup; after it, rerun the same 20 questions and compare. Known gap: a sentence split into two rows can leave the old value in the sibling row.
- Decisions: `display.in_app_tips: false` on the box (also affects any official desktop on that gateway); delete hermesbot's leftover `plugins/treg` folder (may hold an old token; treg removed from `plugins.enabled` 2026-12-10); mem0 on `hermesvoice` (adds up to 3 s recall per voice turn).
- Upstream compare branches to open: [`command_is_exact`](https://github.com/vburojevic/hermes/compare/main...UltraInstinct0x:hermes-app-push-command-is-exact) and the [`CFBundleDisplayName` brand seam](https://github.com/vburojevic/hermes/compare/main...UltraInstinct0x:app-display-name-seam). Also the `CronRun` script-output fix from #50, which fixes the same bug in upstream's Tasks.
- `hermes-bot-app` open PRs: #176 (push plugins counted by role) and #153 (Bloub vendor, idle since 2026-10-25): merge, rework or close.
