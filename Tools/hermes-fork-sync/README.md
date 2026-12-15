# hermes-fork-sync

Moved from hermes-bot-app@c2862193 on 2026-12-09.

A daily, non-destructive routine that keeps the fork branch `hermes-bot` close to upstream
(`NousResearch/hermes-agent` `main`) without ever risking our patches.

It never changes `hermes-bot`. It builds a disposable branch `hermes-bot-next` (= `hermes-bot`
rebased onto upstream `main`), tests it, pushes **only that branch** to the fork, and posts a
notice with the exact promotion commands. Promotion is always your explicit step.

## What a run does

Everything happens in the scratch clone `~/sbx-sync` (created on the first run). Never in
`~/.hermes/hermes-agent` (the live checkout) and never in `~/sbx-fork`.

1. Fetch the fork's `hermes-bot` and upstream `main`.
2. Silent exit if `hermes-bot` already contains upstream `main`, or nothing changed since the last
   successful run.
3. Reset the local scratch branch `hermes-bot-next` to `origin/hermes-bot` and rebase it onto
   `upstream/main` (our commits stay separate commits). On any conflict: `git rebase --abort`,
   report which commit and files conflicted, exit 1. The same conflict is reported once (then a
   reminder after 7 days).
4. Run the regression set (below) with the newest interpreter under
   `~/.hermes/installs/*/environments/*/venv/bin/python`, `PYTHONPATH=$HOME/pytest-site:.`, a
   throwaway `HERMES_HOME`, and a minimal environment (`env -i`: no live home, no secrets, no live
   `hermes` wrapper). The sibling harness's Neo autonomy contract is a hard gate on every rebased
   update candidate. Other failures that also fail on
   pristine upstream `main` are ignored (the pristine run happens only when something fails,
   and is cached per upstream SHA). Then
   `scripts/gen_gateway_contracts.py` must not change any generated file.
5. If green: `git push --force-with-lease=refs/heads/hermes-bot-next:<seen sha> origin
   refs/heads/hermes-bot-next:refs/heads/hermes-bot-next`, then print the notice. That push is the
   only push in the script. If red: no push, one calm report.
6. Keep the last 7 logs in `~/sbx-sync/logs`, secrets redacted.

Remote naming in `~/sbx-sync`: `origin` = the fork, `upstream` = NousResearch (same as the live
checkout; `~/sbx-fork` is the opposite). The script verifies both URLs and refuses to run otherwise.

### Regression set

`tests/tools`: `test_delegate_resume`, `test_delegate_resume_model_shapes`, `test_subagent_steer`,
`test_delegate_kanban_isolation`, `test_kanban_live_comments`, `test_subagent_redirect_timing`,
`test_delegate`, `test_delegate_control_actions`, `test_app_action_tool`,
`test_transcription_streaming_plugin_discovery` (the stt plugin discovery test).
`tests/tui_gateway`: `test_subagent_resume_and_redirect_rpc`, `test_app_action_bridge`,
`test_subagent_snapshot`, `test_bot_live_owner_delivery`, `contracts/`.
`tests/cron` (includes the bot-chat notice tests).
The groups run as three separate pytest processes (tools, tui, cron), which also sidesteps the
`hermes_time` first-importer problem in `tests/home_io_guard.py`. Edit `default_groups` in the
script to change the set.

## Exit codes and delivery

| code | meaning | cron job shows |
| --- | --- | --- |
| 0, empty stdout | nothing to do, or a problem already reported | nothing |
| 0, text | success notice with the promotion commands | the notice |
| 1 | new conflict or new test failure | an alert with the text |
| 2 | setup or infrastructure problem (fetch failed, wrong remotes, no interpreter) | an alert, every time |

## Deploy

On the box (as the Hermes user):

From the Neo checkout root, install the contract alongside the existing cron script:

    mkdir -p ~/.hermes/profiles/hermesbot/scripts
    cp Tools/hermes-fork-sync/hermes-fork-sync.sh ~/.hermes/profiles/hermesbot/scripts/hermes-fork-sync.sh
    cp Tools/hermes-bot-harness/tests/agent_autonomy_contract.py ~/.hermes/profiles/hermesbot/scripts/agent_autonomy_contract.py
    chmod +x ~/.hermes/profiles/hermesbot/scripts/hermes-fork-sync.sh

Try it without pushing: `DRY_RUN=1 ~/.hermes/profiles/hermesbot/scripts/hermes-fork-sync.sh`.
A dry run pushes nothing, writes no state, and prefixes its output with `[DRY RUN]`.

Registering the cron job is left to the owner. The job shape matches `stack-watchdog.sh`: see the
PR description for the exact `jobs.json` entry. The script can run for many minutes (the first run
clones about a gigabyte); the scheduler's script timeout is one hour.

Settings (environment variables, all optional): `FORK_URL`, `UPSTREAM_URL`, `SYNC_DIR`,
`DRY_RUN=1`, `PYTHON`, `GIT_NAME`, `GIT_EMAIL`, `KEEP_LOGS`, `REMIND_DAYS`, `GROUP_TIMEOUT`.
`NEXT_BRANCH` must start with `hermes-bot-next`; the script refuses `hermes-bot`, `main`, `master`.

## Promotion (always yours)

The notice prints these with real SHAs filled in:

1. Check no delegation is running (restarts kill running children):
   `for d in ~/.hermes/state.db ~/.hermes/profiles/*/state.db; do sqlite3 -readonly "$d" "select '$d', count(*) from async_delegations where state='running'"; done`
   Every count must be 0 (also glance at `systemctl --user list-units 'hermes-worker*'`).
2. Back up, then move `hermes-bot` (the lease fails if `hermes-bot` moved since the notice):

       cd ~/sbx-sync
       git push origin <hermes-bot sha>:refs/heads/backup/hermes-bot-pre-sync-<short sha>
       git push --force-with-lease=hermes-bot:<hermes-bot sha> origin hermes-bot-next:hermes-bot

   If you push from another clone where the fork is called `fork`, use that name instead of `origin`.
3. Update the live checkout, never plain `hermes update`:
   `hermes update --branch hermes-bot --yes`
   (`updates.auto_switch_parked_branch=false` makes a plain update refuse, on purpose.)
4. Restart the units with the guarded script, which refuses while a delegation is running (a restart
   kills running children): `~/.local/bin/hermes-restart --check`, then `~/.local/bin/hermes-restart`.
   The script text must never contain a raw gateway lifecycle command (a `systemctl ... restart` of a
   Hermes gateway unit): Hermes' own cron guard (`cron/lifecycle_guard.py`) refuses to register a job
   whose script contains one, and a test pins this.

## Restore: getting `hermes-bot` back if something goes wrong

The routine itself cannot damage `hermes-bot`. Only step 2 above (your force push) moves it, and
it makes a backup branch first. To recover:

- **Backup branch from the promotion step.** `git push --force-with-lease origin
  origin/backup/hermes-bot-pre-sync-<short sha>:hermes-bot` (from `~/sbx-sync` after
  `git fetch origin`). Or simply `git push origin <old sha>:hermes-bot --force`.
- **Old SHA from the notice or the logs.** Every notice and `~/sbx-sync/logs/run-*.log` records
  the `hermes-bot` SHA the run started from. A SHA reachable on the fork can be restored with
  `git push --force origin <sha>:refs/heads/hermes-bot`. GitHub keeps unreferenced commits for a
  while; if the SHA is no longer fetchable, open it on github.com (`/commit/<sha>`) and create a
  branch from it there.
- **The box already has `backup/pre-hermes-bot-ac1674c297`** (a local branch in the live
  checkout) and `hermes update` leaves `refs/hermes-update-backups/*`. List them with
  `git -C ~/.hermes/hermes-agent for-each-ref refs/hermes-update-backups 'refs/heads/backup/*'`,
  inspect one with `git log --oneline -3 <ref>`, and publish it with
  `git -C ~/.hermes/hermes-agent push --force-with-lease origin <ref>:refs/heads/hermes-bot`
  (check `git remote -v` first: in the live checkout `origin` is the fork).
- **Local reflogs.** `git -C ~/.hermes/hermes-agent reflog show hermes-bot` and
  `git -C ~/sbx-sync reflog show origin/hermes-bot` list earlier positions of the branch.
- **Live checkout broken after an update.** `cd ~/.hermes/hermes-agent && git switch hermes-bot &&
  git reset --hard <good sha>` (only when you are sure; this moves the local branch), then restart
  the units after checking for running delegations.

Do not delete `hermes-bot-next` or the backup branches; they are cheap and the script replaces
`hermes-bot-next` itself.

## Tests

`python -m pytest -q` in this folder. They build a bare `upstream` and `fork` in a temp dir and
cover: clean rebase pushes only `hermes-bot-next`; a conflict aborts, leaves `hermes-bot`
untouched and is reported once; no new upstream commits is silent; failing tests do not push;
dry run; wrong remotes; protected branch names; log rotation; pristine-failure comparison. CI
picks the folder up automatically (it has a `pytest.ini`).
