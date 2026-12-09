#!/usr/bin/env bash
# deploy-call-hub.sh: ship the call hub (S19) code to the box. Run it from a clean checkout of the commit
# you want live. It NEVER restarts or enables anything: it prints those commands for the lead to run.
#
# What it does, in order:
#   1. stage the exact file set (box/call-hub/deploy-files.txt) in ~/hermes-bot/call-hub.staging on the box
#   2. syntax-check every .mjs with the SERVICE node (the one the unit runs), and import server.mjs once to
#      prove every import resolves on that node (importing does not open a socket)
#   3. only then rsync staging to ~/hermes-bot/call-hub (tests and node_modules are never in the file set)
#   4. write build.json ({sha, builtAt}) next to the code, like the BFF's
#   5. print the install, restart and verify commands
#
# Usage: Box/call/scripts/deploy-call-hub.sh [--host oracle] [--dry-run] [--allow-dirty]
#   --dry-run      no ssh, no rsync: validate the file list locally and print the plan and the commands
#   --allow-dirty  deploy with uncommitted changes in the file set (the sha is then not the whole truth)
# Env: DEPLOY_HOST (default oracle), SERVICE_NODE, REMOTE_DIR (default ~/hermes-bot/call-hub, a path
# on the box as written), none of which may contain a space.

set -euo pipefail

HOST="${DEPLOY_HOST:-oracle}"
SERVICE_NODE="${SERVICE_NODE:-/home/ubuntu/.hermes/tools/node-26.7.0-linux-arm64/bin/node}"
REMOTE_DIR="${REMOTE_DIR:-hermes-bot/call-hub}" # relative to the box user's home
DRY_RUN=0
ALLOW_DIRTY=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --host) HOST="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    --allow-dirty) ALLOW_DIRTY=1; shift ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MANIFEST="box/call-hub/deploy-files.txt"
STAGING_DIR="${REMOTE_DIR}.staging"
UNIT_NAME="hermes-bot-call-hub"

say() { printf '%s\n' "$*"; }

# The file list: manifest lines that are not comments or blank.
FILES="$(grep -v -e '^[[:space:]]*#' -e '^[[:space:]]*$' "$ROOT/$MANIFEST")"
COUNT="$(printf '%s\n' "$FILES" | wc -l | tr -d ' ')"

# Refuse anything that could leak into the box: tests, node_modules, dotfiles, paths that climb out.
while IFS= read -r f; do
  case "$f" in
    /*|*..*|*node_modules*|*/tests/*|*.test.mjs|*.env|*secret*|.*) echo "refusing manifest entry: $f" >&2; exit 1 ;;
  esac
  [ -f "$ROOT/$f" ] || { echo "manifest entry is missing from the checkout: $f" >&2; exit 1; }
done <<EOF
$FILES
EOF

SHA="$(git -C "$ROOT" rev-parse --short=7 HEAD)"
DIRTY="$(git -C "$ROOT" status --porcelain -- $FILES | wc -l | tr -d ' ')"
if [ "$DIRTY" != "0" ] && [ "$ALLOW_DIRTY" != "1" ]; then
  echo "the working tree has $DIRTY uncommitted change(s) in the deploy file set; commit them or pass --allow-dirty" >&2
  exit 1
fi
BUILT_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
BUILD_JSON="{\"sha\":\"$SHA\",\"builtAt\":\"$BUILT_AT\"}"

say "call hub deploy: $COUNT files, commit $SHA, host $HOST, target ~/$REMOTE_DIR"

if [ "$DRY_RUN" = "1" ]; then
  say "[dry run] no ssh and no rsync. The file set:"
  printf '  %s\n' $FILES
  say "[dry run] would: stage -> syntax check with $SERVICE_NODE -> import smoke -> rsync -> write build.json $BUILD_JSON"
else
  # 1. stage (a fresh staging dir every time, so a removed file never lingers)
  ssh "$HOST" "rm -rf ~/$STAGING_DIR && mkdir -p ~/$STAGING_DIR"
  printf '%s\n' "$FILES" | rsync -a --files-from=- "$ROOT/" "$HOST:$STAGING_DIR/"

  # 2. the SERVICE node checks every module, then imports the entry (resolves every relative import)
  ssh "$HOST" "cd ~/$STAGING_DIR && for f in \$(find box electron vendor -name '*.mjs' | sort); do $SERVICE_NODE --check \"\$f\" || exit 1; done && echo 'syntax ok' && $SERVICE_NODE --input-type=module -e \"await import('./box/call-hub/server.mjs'); console.log('imports ok')\""

  # 3. promote: rsync staging to the live dir; build.json is kept out of --delete (written next)
  ssh "$HOST" "mkdir -p ~/$REMOTE_DIR && rsync -a --delete --exclude=build.json ~/$STAGING_DIR/ ~/$REMOTE_DIR/"

  # 4. build.json
  ssh "$HOST" "printf '%s\n' '$BUILD_JSON' > ~/$REMOTE_DIR/build.json && rm -rf ~/$STAGING_DIR"
  say "deployed $SHA to $HOST:~/$REMOTE_DIR (nothing restarted)"
fi

cat <<EOF

Next steps. Nothing below was run. Read README.md "Install" first, then:

  # first time only: install the unit (the hub creates its own shared secret on first start)
  ssh $HOST 'mkdir -p ~/.config/systemd/user && cp ~/$REMOTE_DIR/box/call-hub/$UNIT_NAME.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable $UNIT_NAME'

  # every deploy: restart the hub, then check it
  ssh $HOST 'systemctl --user restart $UNIT_NAME'
  ssh $HOST 'systemctl --user is-active $UNIT_NAME && curl -fsS http://127.0.0.1:8792/call/health'

  # first time only: point the BFF at the hub, then restart the BFF (this is what turns the route on)
  ssh $HOST 'printf "\n%s\n" "BFF_CALL_HUB_URL=http://127.0.0.1:8792" "BFF_CALL_HUB_SECRET_FILE=/home/ubuntu/.hermes/runtime/bot-hub/hub-secret" >> ~/hermes-bot/bff.env'
  ssh $HOST 'systemctl --user restart hermes-bot-bff'
  ssh $HOST 'curl -fsS http://127.0.0.1:8791/bff/health'   # expect "callHub":"enabled"

  # rollback: stop the hub and drop the two BFF lines; every client falls back to what it did before
  ssh $HOST 'systemctl --user disable --now $UNIT_NAME'
EOF
