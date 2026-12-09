#!/usr/bin/env bash
set -Eeuo pipefail

mode=${1:---plan}
[[ $# -le 1 && ( $mode == --plan || $mode == --deploy-idle ) ]] || {
  echo "Usage: bash Box/scripts/deploy-bff.sh [--plan | --deploy-idle]" >&2
  exit 2
}
die() { printf '%s\n' "$*" >&2; exit 1; }
repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
target=$HOME/hermes-bot/bff
unit=hermes-bot-bff.service
[[ -d $target && $(realpath "$target") == "$target" ]] || die "Expected the existing ~/hermes-bot/bff directory."
sha=$(git -C "$repo" rev-parse HEAD)
[[ $sha == "$(git -C "$repo" rev-parse origin/neo)" ]] || die "Use a checkout of the reviewed origin/neo revision."
[[ -z $(git --no-optional-locks -C "$repo" status --porcelain) ]] || die "The checkout is not clean."
files=()
while IFS= read -r file; do
  [[ $file =~ ^Box/bff/[A-Za-z0-9_-]+\.mjs$ ]] || continue
  files+=("${file##*/}")
done < <(git -C "$repo" ls-files Box/bff)
[[ ${#files[@]} -gt 0 ]]

printf 'BFF module changes for %s (no file contents):\n' "$sha"
for f in "${files[@]}"; do
  if [[ ! -f $target/$f ]]; then
    printf '  new      %s\n' "$f"
  elif ! cmp -s -- "$repo/Box/bff/$f" "$target/$f"; then
    printf '  changed  %s\n' "$f"
  fi
done
for f in "$target"/*.mjs; do
  [[ ! -e $f || -f $repo/Box/bff/${f##*/} ]] || printf '  removed  %s\n' "${f##*/}"
done
if [[ $mode == --plan ]]; then
  echo "No files changed. After confirming no live calls or delegations, rerun with --deploy-idle."
  exit 0
fi

systemctl --user is-active --quiet "$unit"
started() { systemctl --user show "$unit" -p ExecMainStartTimestampMonotonic --value; }
before=$(started)
pid=$(systemctl --user show "$unit" -p MainPID --value)
[[ $before =~ ^[1-9][0-9]*$ && $pid =~ ^[1-9][0-9]*$ ]]
node=$(readlink -f "/proc/$pid/exe")
[[ ${node##*/} == node && -x $node ]] || die "Could not identify the BFF service's Node."
mapfile -d '' -t argv < "/proc/$pid/cmdline"
workdir=$(readlink -f "/proc/$pid/cwd")
entry=
for arg in "${argv[@]:1}"; do
  if [[ $arg == */server.mjs || $arg == server.mjs ]]; then
    [[ $arg == /* ]] || arg=$workdir/$arg
    entry=$(realpath "$arg")
    break
  fi
done
[[ $entry == "$target/server.mjs" ]] || die "The BFF unit is not running the expected deployment path."
port=8790
while IFS= read -r -d '' var; do
  case "$var" in
    BFF_PORT=*) port=${var#*=} ;;
    BFF_BUILD_FILE=*)
      [[ -z ${var#*=} || ${var#*=} == "$target/build.json" ]] || die "BFF_BUILD_FILE differs from the deployment target."
      ;;
  esac
done < "/proc/$pid/environ"
[[ $port =~ ^[0-9]{1,5}$ ]]
shopt -s dotglob nullglob
for f in "$target"/*; do
  [[ -f $f && ! -L $f ]] || die "Unexpected directory or symlink in BFF code directory; move state/assets outside it first."
  case "${f##*/}" in *.mjs|build.json) ;; *) die "Unexpected non-code file in BFF directory; review before deployment." ;; esac
done
shopt -u dotglob nullglob

umask 077
stage=$(mktemp -d "$HOME/hermes-bot/.bff-stage.XXXXXXXX")
stamp=$(date -u +%Y%m%dT%H%M%SZ)-$$
backup=$target.bak-$stamp
hashes=$backup.deployed.sha256
promoted=0
cleanup() {
  code=$?
  if (( code && promoted )); then
    set +e
    [[ ! -e $target ]] || mv -- "$target" "$target.failed-$stamp"
    if mv -- "$backup" "$target"; then
      systemctl --user restart "$unit" || echo "Rollback restart failed; inspect $unit." >&2
    else
      echo "Automatic rollback could not restore $backup; restore it manually." >&2
    fi
  fi
  rm -rf -- "$stage"
  exit "$code"
}
trap cleanup EXIT
for f in "${files[@]}"; do
  cp -- "$repo/Box/bff/$f" "$stage/"
  "$node" --check "$stage/$f"
done
printf '{"sha":"%s","builtAt":"%s"}\n' "$sha" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$stage/build.json"
(cd "$stage" && sha256sum -- "${files[@]}" build.json > "$hashes")
[[ $(started) == "$before" ]] || die "BFF restarted during staging; rerun preflight."
mv -- "$target" "$backup"
promoted=1
mv -- "$stage" "$target"
(cd "$target" && sha256sum -c "$hashes")
systemctl --user restart "$unit"
systemctl --user is-active --quiet "$unit"
after=$(started)
[[ $after =~ ^[1-9][0-9]*$ && $after -gt $before ]]
health=$(curl --noproxy '*' -fsS --retry 5 --retry-connrefused --retry-max-time 15 --max-time 3 "http://127.0.0.1:$port/bff/health")
"$node" -e 'const [health, sha] = process.argv.slice(1); if (JSON.parse(health).build?.sha !== sha) process.exit(1)' "$health" "$sha"
(cd "$target" && sha256sum -c "$hashes")
printf 'BFF %s verified; start %s -> %s; backup %s; hashes %s\n' "$sha" "$before" "$after" "$backup" "$hashes"
