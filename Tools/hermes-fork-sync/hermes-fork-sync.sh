#!/usr/bin/env bash
# hermes-fork-sync: keep the fork branch `hermes-bot` close to upstream without ever risking it.
#
# Each run, inside a dedicated scratch clone ($SYNC_DIR, default ~/sbx-sync):
#   1. fetch the fork and upstream
#   2. exit silently when upstream has nothing new
#   3. rebuild the DISPOSABLE branch `hermes-bot-next` = origin/hermes-bot rebased onto upstream/main
#   4. run the regression set (and compare failures with a pristine upstream run)
#   5. push `hermes-bot-next` (and nothing else) to the fork, then print a notice
#
# stdout is the notice that the Hermes no_agent cron job delivers; an empty stdout is a silent run.
# Everything verbose goes to $SYNC_DIR/logs/run-*.log (secrets redacted, last 7 kept).
#
# Exit codes: 0 silent, notice, or an already-reported problem; 1 new conflict or test failure;
# 2 setup or infrastructure problem (reported every time).
#
# Non-destructive by construction: the only ref this script ever writes on the fork is
# refs/heads/$NEXT_BRANCH (push_next below is the single push in the file). It never touches the
# live checkout, ~/sbx-fork, `hermes-bot` or `main`, never deletes a branch, never restarts a unit.
#
# Settings (environment, all optional): FORK_URL UPSTREAM_URL SYNC_DIR DRY_RUN=1 PYTHON
# PROD_BRANCH NEXT_BRANCH UPSTREAM_BRANCH GIT_NAME GIT_EMAIL KEEP_LOGS REMIND_DAYS GROUP_TIMEOUT
# REGRESSION_GROUPS (test hook, lines of "name|path path ...") REGRESSION_CMD (test hook).

set -u -o pipefail

FORK_URL=${FORK_URL:-https://github.com/UltraInstinct0x/hermes-agent.git}
UPSTREAM_URL=${UPSTREAM_URL:-https://github.com/NousResearch/hermes-agent.git}
SYNC_DIR=${SYNC_DIR:-$HOME/sbx-sync}
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
PROD_BRANCH=${PROD_BRANCH:-hermes-bot}
NEXT_BRANCH=${NEXT_BRANCH:-hermes-bot-next}
UPSTREAM_BRANCH=${UPSTREAM_BRANCH:-main}
DRY_RUN=${DRY_RUN:-0}
GIT_NAME=${GIT_NAME:-UltraInstinct0x}
GIT_EMAIL=${GIT_EMAIL:-63316492+UltraInstinct0x@users.noreply.github.com}
KEEP_LOGS=${KEEP_LOGS:-7}
REMIND_DAYS=${REMIND_DAYS:-7}
GROUP_TIMEOUT=${GROUP_TIMEOUT:-1500}

LOG_DIR=$SYNC_DIR/logs
STATE_DIR=$SYNC_DIR/.sync-state
LOG=$LOG_DIR/run-$(date +%Y%m%d-%H%M%S)-$$.log
WORK=""

export GIT_TERMINAL_PROMPT=0 GIT_EDITOR=true GIT_MERGE_AUTOSTASH=false

# ---------------------------------------------------------------------------------------------
# logging, output, cleanup
# ---------------------------------------------------------------------------------------------

# Strip URL credentials, well-known token shapes and key=value secrets from anything we persist.
redact() {
  sed -E \
    -e 's#(https?://)[^/@[:space:]]+@#\1***@#g' \
    -e 's/(gh[pousr]_|github_pat_|sk-|xox[bap]-)[A-Za-z0-9_-]{8,}/\1***/g' \
    -e 's/((API|api|SECRET|secret|TOKEN|token|PASSWORD|password|KEY|key)[A-Za-z_]*[=:][[:space:]]*)[^[:space:]]+/\1***/g'
}

log() { printf '%s %s\n' "$(date +%H:%M:%S)" "$*" | redact >>"$LOG"; }

# Print a line of the notice (stdout is what the cron job delivers).
say() { printf '%s\n' "$*" | redact; }

# A dry run explains silent outcomes on stdout; a real run stays empty.
say_dry() { [ "$DRY_RUN" = 1 ] && say "[DRY RUN] $*"; return 0; }

g() { git -C "$SYNC_DIR" "$@"; }

# git with its output appended to the log; returns git's exit status.
glog() { g "$@" 2>&1 | redact >>"$LOG"; return "${PIPESTATUS[0]}"; }

rotate_logs() {
  [ -d "$LOG_DIR" ] || return 0
  ls -1t "$LOG_DIR"/run-*.log 2>/dev/null | tail -n +"$((KEEP_LOGS + 1))" | while IFS= read -r old; do
    rm -f -- "$old"
  done
}

cleanup() {
  case "$WORK" in /*/hfs.*) rm -rf -- "$WORK" ;; esac
  [ -d "$STATE_DIR/lock.d" ] && [ "$(cat "$STATE_DIR/lock.d/pid" 2>/dev/null)" = "$$" ] && rm -rf -- "$STATE_DIR/lock.d"
  rotate_logs
}
trap cleanup EXIT

die() { # exit 2: setup or infrastructure problem
  log "FATAL: $*"
  say "Hermes fork sync could not run: $*"
  say "Nothing was changed on the fork. Log: $LOG"
  exit 2
}

# ---------------------------------------------------------------------------------------------
# guards
# ---------------------------------------------------------------------------------------------

check_config() {
  case "$NEXT_BRANCH" in
    hermes-bot-next*) ;;
    *) die "NEXT_BRANCH must start with hermes-bot-next (got '$NEXT_BRANCH')" ;;
  esac
  for protected in "$PROD_BRANCH" "$UPSTREAM_BRANCH" main master; do
    [ "$NEXT_BRANCH" = "$protected" ] && die "NEXT_BRANCH must differ from $protected"
  done
  case "$NEXT_BRANCH" in
    *[!A-Za-z0-9._/-]*) die "NEXT_BRANCH has unusual characters" ;;
  esac
  # Never operate in the live checkout or the older scratch clone.
  local real
  mkdir -p "$SYNC_DIR" "$LOG_DIR" || die "cannot create $SYNC_DIR"
  real=$(cd "$SYNC_DIR" && pwd -P)
  case "$real" in
    "$HOME/.hermes"|"$HOME/.hermes/"*|"$HOME/sbx-fork"|"$HOME/sbx-fork/"*)
      die "SYNC_DIR points at the live checkout or ~/sbx-fork ($real)" ;;
  esac
}

acquire_lock() {
  mkdir -p "$STATE_DIR" "$LOG_DIR" || die "cannot create state directories under $SYNC_DIR"
  if ! mkdir "$STATE_DIR/lock.d" 2>/dev/null; then
    local other
    other=$(cat "$STATE_DIR/lock.d/pid" 2>/dev/null || true)
    if [ -n "$other" ] && kill -0 "$other" 2>/dev/null; then
      log "another run is active (pid $other); exiting"
      say_dry "another run is active"
      exit 0
    fi
    rm -rf -- "$STATE_DIR/lock.d"
    mkdir "$STATE_DIR/lock.d" 2>/dev/null || die "cannot take the run lock"
  fi
  printf '%s' "$$" >"$STATE_DIR/lock.d/pid"
}

ensure_clone() {
  if [ ! -d "$SYNC_DIR/.git" ]; then
    log "first run: creating scratch clone in $SYNC_DIR"
    glog init -q || die "git init failed in $SYNC_DIR"
    glog remote add origin "$FORK_URL" || die "cannot add remote origin"
    glog remote add upstream "$UPSTREAM_URL" || die "cannot add remote upstream"
    printf 'logs/\n.sync-state/\n' >>"$SYNC_DIR/.git/info/exclude"
  fi
  # Remote naming here is origin = fork, upstream = NousResearch (the live checkout's naming; the
  # older ~/sbx-fork clone uses the opposite). A mismatch means this is the wrong repository.
  [ "$(g remote get-url origin 2>/dev/null)" = "$FORK_URL" ] \
    || die "remote origin in $SYNC_DIR is not the fork ($FORK_URL)"
  [ "$(g remote get-url upstream 2>/dev/null)" = "$UPSTREAM_URL" ] \
    || die "remote upstream in $SYNC_DIR is not the upstream repository ($UPSTREAM_URL)"
  g config --local user.name "$GIT_NAME"
  g config --local user.email "$GIT_EMAIL"
  g config --local rerere.enabled false
  g config --local commit.gpgsign false
}

# ---------------------------------------------------------------------------------------------
# state: last success key, last reported problem (so one problem is reported once)
# ---------------------------------------------------------------------------------------------

state_get() { cat "$STATE_DIR/$1" 2>/dev/null || true; }
state_put() { [ "$DRY_RUN" = 1 ] || printf '%s\n' "$2" >"$STATE_DIR/$1"; }

key_of() { printf '%s' "$*" | cksum | cut -d' ' -f1; }

# Report a problem once. The same key stays silent (exit 0) until REMIND_DAYS have passed.
report_problem() { # key, message
  local key=$1 message=$2 now last_key last_at
  now=$(date +%s)
  last_key=$(state_get last_reported_key)
  last_at=$(state_get last_reported_at)
  if [ "$DRY_RUN" != 1 ] && [ "$last_key" = "$key" ] && [ -n "$last_at" ] \
     && [ $((now - last_at)) -lt $((REMIND_DAYS * 86400)) ]; then
    log "same problem as already reported (key $key); staying silent"
    exit 0
  fi
  state_put last_reported_key "$key"
  state_put last_reported_at "$now"
  [ "$DRY_RUN" = 1 ] && printf '[DRY RUN] '
  say "$message"
  say "Nothing was pushed and $PROD_BRANCH is untouched. Log: $LOG"
  exit 1
}

# ---------------------------------------------------------------------------------------------
# regression set
# ---------------------------------------------------------------------------------------------

default_groups() {
  cat <<'EOF'
tools|tests/tools/test_delegate_resume.py tests/tools/test_delegate_resume_model_shapes.py tests/tools/test_subagent_steer.py tests/tools/test_delegate_kanban_isolation.py tests/tools/test_kanban_live_comments.py tests/tools/test_subagent_redirect_timing.py tests/tools/test_delegate.py tests/tools/test_delegate_control_actions.py tests/tools/test_app_action_tool.py tests/tools/test_transcription_streaming_plugin_discovery.py
tui|tests/tui_gateway/test_subagent_resume_and_redirect_rpc.py tests/tui_gateway/test_app_action_bridge.py tests/tui_gateway/test_subagent_snapshot.py tests/tui_gateway/test_bot_live_owner_delivery.py tests/tui_gateway/contracts
cron|tests/cron
EOF
}

pick_python() {
  if [ -n "${PYTHON:-}" ]; then printf '%s' "$PYTHON"; return; fi
  local newest
  newest=$(ls -dt "$HOME"/.hermes/installs/*/environments/*/venv 2>/dev/null | head -n 1)
  if [ -n "$newest" ] && [ -x "$newest/bin/python" ]; then printf '%s' "$newest/bin/python"; fi
}

TIMEOUT_BIN=""
command -v timeout >/dev/null 2>&1 && TIMEOUT_BIN=timeout
[ -z "$TIMEOUT_BIN" ] && command -v gtimeout >/dev/null 2>&1 && TIMEOUT_BIN=gtimeout

# The minimal environment every Python the script starts gets (env -i drops everything else). Loader
# variables are passed through only when set: an interpreter built for a non-system prefix (the
# actions/setup-python builds on the self-hosted runner) cannot even start without LD_LIBRARY_PATH,
# and a Python that cannot start must never look like "no failures".
py_env() { # home, extra NAME=value pairs...
  local home=$1; shift
  local -a vars=(PATH="$PATH" HOME="$HOME" LANG=C.UTF-8 PYTHONPATH="$HOME/pytest-site:." PYTHONDONTWRITEBYTECODE=1)
  [ -z "${LD_LIBRARY_PATH:-}" ] || vars+=(LD_LIBRARY_PATH="$LD_LIBRARY_PATH")
  env -i "${vars[@]}" "$@"
}

# Refuse to continue when the interpreter cannot run pytest. Without this, every group would "fail"
# identically on our branch and on pristine upstream and the failures would be ignored as known.
require_pytest() { # python
  local probe
  probe=$(py_env "$WORK" "$1" -m pytest --version 2>&1) \
    || die "$1 cannot run pytest (regression tests would not run): $(printf '%s' "$probe" | tail -n 1 | cut -c1-160)"
}

# Run one pytest group in a minimal environment with its own throwaway HERMES_HOME.
# Appends "FAILED id" / "ERROR id" lines to the file given as $1.
run_group() { # fails_file, name, paths...
  local fails=$1 name=$2; shift 2
  local out="$WORK/pytest-$name.out" home rc
  home=$(mktemp -d "$WORK/home.XXXXXX")
  mkdir -p "$home/tmp"
  # env -i: the live HERMES_HOME and every secret in the cron environment stay out of the tests.
  py_env "$home" TMPDIR="$home/tmp" HERMES_HOME="$home" \
      ${TIMEOUT_BIN:+$TIMEOUT_BIN "$GROUP_TIMEOUT"} "$PY" -m pytest -q -rfE -p no:cacheprovider "$@" \
      >"$out" 2>&1
  rc=$?
  log "pytest group '$name' exit $rc"
  tail -n 300 "$out" | redact >>"$LOG"
  # Only pytest's own summary lines count ("FAILED path.py::test - msg", "ERROR path.py - msg"). A pytest
  # log-capture line also starts with "ERROR" ("ERROR    logger:file:line Job 'ab12...' failed"), carries a
  # random id and never matches the pristine run, so it must not be taken for a test name.
  local summary_re='^(FAILED|ERROR) [^[:space:]]+\.py(::[^[:space:]]+)?( |$)'
  grep -E "$summary_re" "$out" | sed -E 's/^(FAILED|ERROR) ([^ ]+).*/\1 \2/' | sort -u >>"$fails"
  [ "$rc" -eq 0 ] || echo "$name" >>"$fails.groups"
  case "$rc" in
    0) ;;
    1) grep -qE "$summary_re" "$out" || echo "UNPARSED $name" >>"$fails" ;;
    *) echo "ABORT $name exit=$rc" >>"$fails" ;;
  esac
}

# Existing targets only; the missing ones are logged (a missing file means upstream moved it).
existing_targets() { # paths...
  local p
  for p in "$@"; do
    if [ -e "$SYNC_DIR/$p" ]; then printf '%s\n' "$p"; else log "regression target missing: $p"; fi
  done
}

# ONLY_GROUPS (space separated names) limits the run; empty means every group.
run_all_groups() { # fails_file
  local fails=$1 line name paths targets
  : >"$fails"; : >"$fails.groups"
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    name=${line%%|*}; paths=${line#*|}
    if [ -n "${ONLY_GROUPS:-}" ]; then case " $ONLY_GROUPS " in *" $name "*) ;; *) continue ;; esac; fi
    # shellcheck disable=SC2086
    targets=$(existing_targets $paths)
    [ -n "$targets" ] || { log "group $name: no targets exist"; continue; }
    # shellcheck disable=SC2086
    ( cd "$SYNC_DIR" && run_group "$fails" "$name" $targets )
  done <<EOF
${REGRESSION_GROUPS:-$(default_groups)}
EOF
  sort -u -o "$fails" "$fails"
}

# Failures that also fail on pristine upstream main are not ours. The same GROUPS that failed are
# rerun on pristine upstream (whole groups, not single files, so test-order effects match).
# Cached once per upstream SHA and group set.
pristine_failures() { # out_file, group names...
  local out=$1; shift
  local cache="$STATE_DIR/pristine-$UP_SHA-$(key_of "$*").txt"
  if [ -e "$cache.done" ]; then
    log "pristine upstream result cached for $UP_SHA"
    cp "$cache" "$out" 2>/dev/null || : >"$out"
    return 0
  fi
  log "rerunning the failed groups ($*) on pristine upstream/$UPSTREAM_BRANCH ($UP_SHA)"
  glog checkout -q --force --detach "$UP_SHA" || die "cannot check out pristine upstream"
  ONLY_GROUPS="$*" run_all_groups "$out"
  glog checkout -q --force "$NEXT_BRANCH" || die "cannot return to $NEXT_BRANCH"
  cp "$out" "$cache" && : >"$cache.done"
}

# Fills NEW_FAILURES_FILE (ours) and KNOWN_COUNT (upstream-pristine failures ignored).
evaluate_regression() {
  local fails="$WORK/failed-next.txt" pristine="$WORK/failed-pristine.txt"
  NEW_FAILURES_FILE="$WORK/failed-new.txt"; KNOWN_COUNT=0
  if [ -n "${REGRESSION_CMD:-}" ]; then
    log "custom regression command"
    if ( cd "$SYNC_DIR" && bash -c "$REGRESSION_CMD" ) 2>&1 | redact >>"$LOG"; then : >"$NEW_FAILURES_FILE"
    else echo "REGRESSION_CMD failed" >"$NEW_FAILURES_FILE"; fi
    return 0
  fi
  PY=$(pick_python)
  [ -n "$PY" ] || die "no interpreter found under ~/.hermes/installs/*/environments/*/venv/bin/python"
  log "interpreter: $PY"
  require_pytest "$PY"
  # This contract must hold even when upstream itself broke it. Do not subtract pristine failures.
  if [ -z "${REGRESSION_GROUPS:-}" ]; then
    local contract="$SCRIPT_DIR/agent_autonomy_contract.py" contract_home
    [ -f "$contract" ] || contract="$SCRIPT_DIR/../hermes-bot-harness/tests/agent_autonomy_contract.py"
    [ -f "$contract" ] || die "Neo autonomy contract missing; see fork-sync deploy instructions"
    contract_home=$(mktemp -d "$WORK/neo-contract.XXXXXX") || die "cannot isolate Neo autonomy contract"
    if ! (cd "$SYNC_DIR" && py_env "$contract_home" HOME="$contract_home" HERMES_HOME="$contract_home" \
        HERMES_RUNTIME_DIR="$contract_home/runtime" HERMES_DISABLE_LAZY_INSTALLS=1 \
        ${TIMEOUT_BIN:+$TIMEOUT_BIN "$GROUP_TIMEOUT"} "$PY" -B "$contract") 2>&1 | redact >>"$LOG"; then
      echo "Neo autonomy contract failed (see log)" >"$NEW_FAILURES_FILE"
      return 0
    fi
  fi
  run_all_groups "$fails"
  if [ ! -s "$fails" ]; then : >"$NEW_FAILURES_FILE"; return 0; fi
  local groups
  groups=$(sort -u "$fails.groups" | tr '\n' ' ')
  # shellcheck disable=SC2086
  pristine_failures "$pristine" $groups
  # Lines only in ours, plus every ABORT/UNPARSED line: those say a group could not run at all, which
  # is the same on pristine upstream and must never be mistaken for a known test failure.
  { comm -23 "$fails" "$pristine"; grep -E '^(ABORT|UNPARSED) ' "$fails" || true; } | sort -u >"$NEW_FAILURES_FILE"
  KNOWN_COUNT=$(comm -12 "$fails" "$pristine" | grep -vcE '^(ABORT|UNPARSED) ' || true)
}

# scripts/gen_gateway_contracts.py must not change generated files (skipped when absent).
check_generated_contracts() { # sets GENERATED_CHANGED
  GENERATED_CHANGED=""
  [ -z "${REGRESSION_CMD:-}" ] || return 0
  [ -f "$SYNC_DIR/scripts/gen_gateway_contracts.py" ] || { log "no gen_gateway_contracts.py; skipped"; return 0; }
  local before after
  mkdir -p "$WORK/gen-home"
  before=$(g status --porcelain)
  ( cd "$SYNC_DIR" && py_env "$WORK" HERMES_HOME="$WORK/gen-home" "$PY" scripts/gen_gateway_contracts.py ) 2>&1 | redact >>"$LOG"
  after=$(g status --porcelain)
  if [ "$before" != "$after" ]; then GENERATED_CHANGED=$(printf '%s\n' "$after" | head -n 8 | tr '\n' ';'); fi
}

# ---------------------------------------------------------------------------------------------
# the single push in this file
# ---------------------------------------------------------------------------------------------

push_next() {
  local lease
  if [ -n "$REMOTE_NEXT_SHA" ]; then lease="refs/heads/$NEXT_BRANCH:$REMOTE_NEXT_SHA"
  else lease="refs/heads/$NEXT_BRANCH:"; fi
  glog push --force-with-lease="$lease" origin "refs/heads/$NEXT_BRANCH:refs/heads/$NEXT_BRANCH"
}

# ---------------------------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------------------------

check_config
acquire_lock
log "hermes-fork-sync start (dry_run=$DRY_RUN, sync_dir=$SYNC_DIR)"
ensure_clone
WORK=$(mktemp -d "${TMPDIR:-/tmp}/hfs.XXXXXX") || die "cannot create a temp directory"

glog fetch -q --no-tags origin "+refs/heads/$PROD_BRANCH:refs/remotes/origin/$PROD_BRANCH" \
  || die "cannot fetch $PROD_BRANCH from the fork"
glog fetch -q --no-tags upstream "+refs/heads/$UPSTREAM_BRANCH:refs/remotes/upstream/$UPSTREAM_BRANCH" \
  || die "cannot fetch $UPSTREAM_BRANCH from upstream"

UP_SHA=$(g rev-parse "refs/remotes/upstream/$UPSTREAM_BRANCH") || die "upstream/$UPSTREAM_BRANCH missing"
BOT_SHA=$(g rev-parse "refs/remotes/origin/$PROD_BRANCH") || die "origin/$PROD_BRANCH missing"
REMOTE_NEXT_SHA=$(g ls-remote origin "refs/heads/$NEXT_BRANCH" 2>>"$LOG" | cut -f1)
log "upstream $UP_SHA, $PROD_BRANCH $BOT_SHA, remote $NEXT_BRANCH ${REMOTE_NEXT_SHA:-none}"

# (2) nothing new upstream
if g merge-base --is-ancestor "$UP_SHA" "$BOT_SHA"; then
  log "$PROD_BRANCH already contains upstream/$UPSTREAM_BRANCH; nothing to do"
  say_dry "$PROD_BRANCH already contains upstream/$UPSTREAM_BRANCH ($(printf %.10s "$UP_SHA")); nothing to do."
  exit 0
fi
RUN_KEY="$UP_SHA:$BOT_SHA"
if [ "$(state_get last_ok_key)" = "$RUN_KEY" ] && [ "$DRY_RUN" != 1 ]; then
  log "upstream unchanged since the last successful run; silent"
  exit 0
fi

# (3) rebuild the disposable branch
if [ -d "$SYNC_DIR/.git/rebase-merge" ] || [ -d "$SYNC_DIR/.git/rebase-apply" ]; then
  glog rebase --abort
fi
glog checkout -q --force -B "$NEXT_BRANCH" "refs/remotes/origin/$PROD_BRANCH" \
  || die "cannot reset scratch branch $NEXT_BRANCH"
K_BEFORE=$(g rev-list --count "$UP_SHA..$BOT_SHA")

if ! glog rebase "$UP_SHA"; then
  STOPPED=$(g rev-parse -q --verify REBASE_HEAD || true)
  FILES=$(g diff --name-only --diff-filter=U | head -n 12 | tr '\n' ' ')
  SUBJECT=""
  [ -n "$STOPPED" ] && SUBJECT=$(g log -1 --format='%h %s' "$STOPPED" | cut -c1-120)
  glog rebase --abort
  if [ -z "$STOPPED" ] || [ -z "$FILES" ]; then
    die "the rebase stopped for a reason other than a content conflict (see the log)"
  fi
  MSG="Hermes fork sync: upstream main ($(printf %.10s "$UP_SHA")) conflicts with our patches.
The rebase stopped at: $SUBJECT
Conflicting files: $FILES
This is reported once; I stay quiet until the conflict changes (or in $REMIND_DAYS days)."
  report_problem "conflict-$(key_of "$STOPPED|$FILES|$BOT_SHA")" "$MSG"
fi

# (4) regression set
evaluate_regression
check_generated_contracts
NEW_FAILS=$(head -n 8 "$NEW_FAILURES_FILE" | tr '\n' ';')
if [ -s "$NEW_FAILURES_FILE" ] || [ -n "$GENERATED_CHANGED" ]; then
  MSG="Hermes fork sync: $NEXT_BRANCH (upstream $(printf %.10s "$UP_SHA") plus our patches) rebased cleanly but did not pass."
  [ -s "$NEW_FAILURES_FILE" ] && MSG="$MSG
New failures ($(wc -l <"$NEW_FAILURES_FILE" | tr -d ' ')): $NEW_FAILS"
  [ -n "$GENERATED_CHANGED" ] && MSG="$MSG
gen_gateway_contracts.py would change generated files: $GENERATED_CHANGED"
  MSG="$MSG
Failures that also fail on pristine upstream are ignored; these are not among them."
  report_problem "tests-$(key_of "$NEW_FAILS|$GENERATED_CHANGED|$BOT_SHA")" "$MSG"
fi

# (5) counts, push, notice
NEXT_SHA=$(g rev-parse "refs/heads/$NEXT_BRANCH")
N_AHEAD=$(g rev-list --count "$BOT_SHA..$NEXT_SHA")
U_NEW=$(g rev-list --count "$BOT_SHA..$UP_SHA")
K_NOW=$(g rev-list --count "$UP_SHA..$NEXT_SHA")
M_BEHIND=$(g rev-list --count "$NEXT_SHA..$UP_SHA")
KNOWN_NOTE=""
[ "${KNOWN_COUNT:-0}" -gt 0 ] && KNOWN_NOTE=" ($KNOWN_COUNT known failures that also fail on pristine upstream ignored)"
DROPPED_NOTE=""
[ "$K_NOW" -lt "$K_BEFORE" ] && DROPPED_NOTE=" Note: $((K_BEFORE - K_NOW)) of our commits were dropped by the rebase because upstream already contains the same change; check with: git range-diff $BOT_SHA...$NEXT_SHA"

if [ "$DRY_RUN" = 1 ]; then
  log "dry run: would push refs/heads/$NEXT_BRANCH to origin (not pushing)"
  PUSH_NOTE="DRY RUN: nothing was pushed, so the commands below do not work until a real run has pushed $NEXT_BRANCH."
else
  push_next || die "pushing $NEXT_BRANCH failed (the lease may have lost a race); $PROD_BRANCH is untouched"
  state_put last_ok_key "$RUN_KEY"
  PUSH_NOTE="Pushed to the fork as $NEXT_BRANCH only; $PROD_BRANCH and main are untouched."
fi

BACKUP="backup/$PROD_BRANCH-pre-sync-$(printf %.10s "$BOT_SHA")"
[ "$DRY_RUN" = 1 ] && printf '[DRY RUN] '
say "Hermes fork sync: $NEXT_BRANCH is $N_AHEAD commits ahead of $PROD_BRANCH ($U_NEW new upstream commits, our $K_NOW patch commits replayed on top) and $M_BEHIND behind upstream $UPSTREAM_BRANCH ($(printf %.10s "$UP_SHA")), tests green$KNOWN_NOTE. $PUSH_NOTE$DROPPED_NOTE"
say ""
say "Promotion is always your explicit step. Run these yourself, in order:"
say "1. On the box, check that no delegation is running (needs 0 everywhere):"
say "   for d in ~/.hermes/state.db ~/.hermes/profiles/*/state.db; do sqlite3 -readonly \"\$d\" \"select '\$d', count(*) from async_delegations where state='running'\"; done"
say "2. Back up the current $PROD_BRANCH on the fork, then move it (the lease fails if $PROD_BRANCH changed meanwhile):"
say "   cd ~/sbx-sync"
say "   git push origin $BOT_SHA:refs/heads/$BACKUP"
say "   git push --force-with-lease=$PROD_BRANCH:$BOT_SHA origin $NEXT_BRANCH:$PROD_BRANCH"
say "3. Update the live checkout (never plain 'hermes update'):"
say "   hermes update --branch $PROD_BRANCH --yes"
say "4. Restart the units with the guarded script (it refuses while a delegation is running, because a restart kills running children):"
say "   ~/.local/bin/hermes-restart --check   # then without --check"
say "Restore note: see Tools/hermes-fork-sync/README.md (the pre-sync backup branch is $BACKUP)."
log "done: $NEXT_BRANCH $NEXT_SHA"
exit 0
