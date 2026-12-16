#!/usr/bin/env bash
set -Eeuo pipefail

if [[ $# != 4 && ( $# != 6 || ${5-} != --verify ) ]]; then
  echo "Usage: bash Box/scripts/deploy-harness-pilot.sh USER_UNIT AGENT_CHECKOUT SERVICE_PYTHON PROFILE_HOME [--verify BACKUP]" >&2
  exit 2
fi
unit=$1 agent=$2 python=$3 profile=$4
die() { printf '%s\n' "$*" >&2; exit 1; }
[[ $unit == hermes-gateway.service ]] || die "Use the shared hermes-gateway.service, not a named-profile unit."
[[ $profile == /*/profiles/hermesbot && -x $python && $python == /* ]] || die "Supply absolute pilot home and service Python paths."
root=${profile%/profiles/hermesbot}
[[ $(realpath -- "$profile") == "$profile" && $root == */.hermes ]] || die "Expected the real hermesbot profile under the gateway .hermes home."
repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
systemctl --user is-active --quiet "$unit"
started() { systemctl --user show "$unit" -p ExecMainStartTimestampMonotonic --value; }
before=$(started)
[[ $before =~ ^[1-9][0-9]*$ ]]
pid=$(systemctl --user show "$unit" -p MainPID --value)
[[ $pid =~ ^[1-9][0-9]*$ ]]
revision=$(git -C "$agent" rev-parse HEAD)
"$python" -B - "$pid" "$root" "$revision" <<'PY'
import json
import sys
from pathlib import Path

pid, root, revision = sys.argv[1:]
env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
if f"HERMES_HOME={root}".encode() not in env:
    sys.exit("The shared unit does not start in the supplied gateway home; no changes made.")
if any(line.startswith(b"HERMES_CONFIG_BACKEND=") and line not in
       (b"HERMES_CONFIG_BACKEND=file", b"HERMES_CONFIG_BACKEND=") for line in env):
    sys.exit("This deploy only stages file-backed profile config; no changes made.")
try:
    record = json.loads((Path(root) / "gateway_state.json").read_bytes())
except (OSError, ValueError):
    sys.exit("Cannot read the running gateway's published status; no changes made.")
profiles = record.get("served_profiles") or []
if record.get("pid") != int(pid) or not {"default", "hermesbot"}.issubset(profiles):
    sys.exit("This gateway has not published a live served set containing default and hermesbot; no changes made.")
sha = record.get("code_sha") or ""
if not sha or not revision.startswith(sha):
    sys.exit("The running gateway code SHA does not match AGENT_CHECKOUT; no changes made.")
PY

plugins=$profile/plugins
harness=$plugins/hermes-bot-harness
config=$profile/config.yaml
[[ -d $plugins && ! -L $plugins && ! -L $harness && -f $config && ! -L $config ]] ||
  die "Expected a local pilot config and plugin directory, without symlinks."
verify_hashes() { (cd "$profile" && sha256sum -c "$1/deployed.sha256"); }
if [[ $# == 6 ]]; then
  backup=$6
  [[ $backup == "$profile"/.harness.bak-* && ${backup##*/} =~ ^\.harness\.bak-[0-9TZ-]+$ && ! -L $backup ]]
  read -r previous < "$backup/start-before"
  [[ $previous =~ ^[1-9][0-9]*$ && $before -gt $previous ]] || die "The shared gateway has not restarted since staging."
  verify_hashes "$backup"
  printf '%s serves hermesbot; start changed from %s to %s. Deployed hashes match.\n' "$unit" "$previous" "$before"
  exit 0
fi

[[ -z $(git --no-optional-locks -C "$repo" status --porcelain) ]] || die "Use a clean deployment checkout."
"$python" -B "$repo/Tools/hermes-bot-harness/baseline.py" --agent "$agent" --profile-home "$profile"

umask 077
stage=$(mktemp -d "$profile/.harness-stage.XXXXXXXX")
stamp=$(date -u +%Y%m%dT%H%M%SZ)-$$
backup=$profile/.harness.bak-$stamp
plugin_name=hermes-bot-harness
had_harness=0 promoted=0
[[ ! -e $harness ]] || had_harness=1
cleanup() {
  code=$?
  if (( code && promoted )); then
    set +e
    echo "Staging failed; restoring pilot files from $backup (no restart)." >&2
    cp -a -- "$backup/config.yaml" "$config" || echo "Restore config.yaml manually." >&2
    if (( had_harness )); then
      if [[ -e $stage/old-harness ]]; then
        [[ ! -e $harness ]] || mv -- "$harness" "$backup/failed-harness"
        mv -- "$stage/old-harness" "$harness" || echo "Restore the harness manually." >&2
      fi
    elif [[ -e $harness ]]; then
      mv -- "$harness" "$backup/failed-harness" || echo "Move the new harness aside manually." >&2
    fi
  fi
  rm -rf -- "$stage"
  exit "$code"
}
trap cleanup EXIT

mkdir -p "$stage/plugins/$plugin_name"
source=$repo/Tools/$plugin_name
for file in __init__.py autonomy.py email_source.py experience.py native.py projection.py recovery.py supervisor.py receipts.py rules.py wake.py work_routing.py plugin.yaml; do
  cp -- "$source/$file" "$stage/plugins/$plugin_name/"
done
cp -a -- "$source/skills" "$stage/plugins/$plugin_name/skills"
cp -a -- "$config" "$stage/config.original"
"$python" -B "$source/pilot_config.py" "$agent" "$stage/config.original" "$stage/config.staged"
mv -- "$stage/config.staged" "$stage/config.yaml"
"$python" -B - "$agent" "$source" "$stage/plugins/$plugin_name" <<'PY'
import sys
from pathlib import Path

agent, source, plugin = map(Path, sys.argv[1:])
sys.path.insert(0, str(source))
from pilot_config import ConfigError, read_config

try:
    manifest = read_config(plugin / "plugin.yaml", agent)
except ConfigError as exc:
    sys.exit(str(exc))
if manifest.get("name") != "hermes-bot-harness":
    sys.exit("Unexpected staged plugin manifest.")
for path in plugin.glob("*.py"):
    compile(path.read_bytes(), str(path), "exec")
PY
mkdir "$backup"
cp -a -- "$stage/config.original" "$backup/config.yaml"
if (( had_harness )); then cp -a -- "$harness" "$backup/"; fi
printf '%s\n' "$before" > "$backup/start-before"
(cd "$stage" && { printf '%s\n' config.yaml; find "plugins/$plugin_name" -type f | LC_ALL=C sort; } | xargs sha256sum > "$backup/deployed.sha256")
[[ $(started) == "$before" ]] || die "Gateway restarted during staging; rerun the preflight."
cmp -s -- "$config" "$backup/config.yaml" || die "Pilot config changed during staging; rerun the preflight."
promoted=1
if (( had_harness )); then mv -- "$harness" "$stage/old-harness"; fi
mv -- "$stage/plugins/$plugin_name" "$harness"
mv -- "$stage/config.yaml" "$config"
verify_hashes "$backup"
promoted=0

printf '\nStaged only hermesbot files from %s. No unit was restarted. Backup: %s\n' "$(git -C "$repo" rev-parse HEAD)" "$backup"
printf 'When ALL profiles are idle (no calls, active turns, or delegations):\n  systemctl --user restart %q\n' "$unit"
printf 'After the gateway reports its served profiles:\n  bash %q %q %q %q %q --verify %q\n' "$0" "$unit" "$agent" "$python" "$profile" "$backup"
