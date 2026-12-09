#!/bin/sh
# hermes-serve-restart-guard: restart the hermes-serve units that still run pre-update hermes-agent code.
#
# WORKAROUND, see README.md. `hermes update` restarts the serve units itself, but only while the updater process
# survives. On 2026-11-26 the updater ended right after its build stage, in the same second it restarted
# hermes-serve-desktop, and hermes-serve (port 9119, the BFF's and the call hub's upstream) kept the 2026-11-09 code:
# every Bot Chat attach failed with an ImportError until it was restarted by hand. hermes-agent only files a reminder
# for such a unit (hermes_cli/update_serve_obligations.py) and the new serve logs "unit restart still pending".
#
# Started by hermes-serve-restart-guard.path when hermes-agent's HEAD moves. Waits while the updater runs, then
# restarts every active hermes-serve unit that became active before HEAD moved, through ~/.local/bin/hermes-restart
# (it refuses while a delegation runs, so this retries). Stale gateways are only reported: a gateway restart ends
# live turns, and the updater restarts the gateways it paused itself.
#
# Env: HERMES_AGENT_DIR, HERMES_RESTART, HERMES_UPDATE_RECEIPTS, GUARD_WAIT_MAX_S (default 1800), GUARD_SETTLE_S (default 15),
#      GUARD_DRY_RUN=1 (report only).
set -u

AGENT_DIR="${HERMES_AGENT_DIR:-$HOME/.hermes/hermes-agent}"
REFLOG="$AGENT_DIR/.git/logs/HEAD"
RESTART="${HERMES_RESTART:-$HOME/.local/bin/hermes-restart}"
RECEIPTS="${HERMES_UPDATE_RECEIPTS:-$HOME/.hermes/logs/update_receipts}"
WAIT_MAX_S="${GUARD_WAIT_MAX_S:-1800}"
SETTLE_S="${GUARD_SETTLE_S:-15}"
DRY_RUN="${GUARD_DRY_RUN:-0}"

log() { echo "[serve-restart-guard] $*"; }

# Epoch seconds the unit became active, empty when systemd does not say.
active_since() {
  ts=$(systemctl --user show -p ActiveEnterTimestamp --value "$1" 2>/dev/null)
  [ -n "$ts" ] || return 0
  date -d "$ts" +%s 2>/dev/null || true
}

# The updater is still at work when its newest receipt says `running` AND the pid it recorded is alive. A receipt left
# at `running` by a dead pid (2026-11-26) means the updater is gone and its leftover restarts are ours. The receipt is
# written at the plan stage, before HEAD moves. Process names are no signal: Hermes runs as `python3 -I -c ...`.
updater_running() {
  python3 -I - "$RECEIPTS" <<'PY'
import glob, json, os, sys
files = sorted(glob.glob(os.path.join(sys.argv[1], "update_*.json")), key=os.path.getmtime)
try:
    receipt = json.load(open(files[-1])) if files else {}
except (OSError, ValueError):
    receipt = {}
pid = receipt.get("pid")
if receipt.get("outcome") != "running" or not isinstance(pid, int) or pid <= 0:
    sys.exit(1)
try:
    os.kill(pid, 0)
except ProcessLookupError:
    sys.exit(1)
except PermissionError:
    pass
sys.exit(0)
PY
}

if [ ! -f "$REFLOG" ]; then
  log "no reflog at $REFLOG, nothing to compare"
  exit 0
fi

waited=0
while updater_running; do
  if [ "$waited" -ge "$WAIT_MAX_S" ]; then
    log "the updater still runs after ${WAIT_MAX_S}s; giving up this round"
    exit 0
  fi
  sleep 10
  waited=$((waited + 10))
done
sleep "$SETTLE_S"

code_at=$(stat -c %Y "$REFLOG")
stale=""
units=$(systemctl --user list-units --type=service --state=active --plain --no-legend 'hermes-serve*' 'hermes-gateway*' | awk '{print $1}')
for unit in $units; do
  name=${unit%.service}
  since=$(active_since "$unit")
  if [ -z "$since" ]; then
    log "$name: start time unknown, left alone"
    continue
  fi
  if [ "$since" -ge "$code_at" ]; then
    log "$name: current"
    continue
  fi
  case "$name" in
    # the two serve units hermes-restart knows; anything else is reported for a manual restart
    hermes-serve | hermes-serve-desktop) stale="$stale $name" ;;
    hermes-serve-*) log "$name: STALE, not a unit hermes-restart handles; restart it by hand" ;;
    *) log "$name: STALE gateway, not restarted here (a gateway restart ends live turns)" ;;
  esac
done

if [ -z "$stale" ]; then
  log "no stale serve unit"
  exit 0
fi
log "stale serve unit(s):$stale (hermes-agent HEAD moved $(date -u -d "@$code_at" +%FT%TZ))"
if [ "$DRY_RUN" = "1" ]; then
  log "dry run, nothing restarted"
  exit 0
fi
if [ ! -x "$RESTART" ]; then
  log "missing $RESTART; restart by hand:$stale"
  exit 1
fi

waited=0
# shellcheck disable=SC2086 # one word per unit
until "$RESTART" $stale; do
  if [ "$waited" -ge "$WAIT_MAX_S" ]; then
    log "still not restarted after ${WAIT_MAX_S}s; run by hand: $RESTART$stale"
    exit 1
  fi
  sleep 60
  waited=$((waited + 60))
done
log "restarted:$stale"
