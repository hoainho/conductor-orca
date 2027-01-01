#!/bin/sh
# Run serially from the repository root. Keep prior QA evidence untouched.
set -eu
umask 077
export GIT_OPTIONAL_LOCKS=0 GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_TERMINAL_PROMPT=0 GIT_ALLOW_PROTOCOL=file
export QA_MIGRATION_HISTORY="${QA_MIGRATION_HISTORY:-$PWD}"
N=blood/qa_migration/next
B=/private/tmp/cbnb.Dm4ClOLZ
F=/private/tmp/cbuninstall.SgDvDvmf/frozen
T="$N/pins-3098341a.json"
case "${1:-}" in
  --controls|--include-maximum) ;;
  *) echo "Select --controls or --include-maximum for the long, calibrated publication." >&2; exit 2 ;;
esac
O="$(mktemp -d /private/tmp/qamig-results-XXXXXXXX)"
printf 'Private results in %s\n' "$O"
python3 -IB "$N/extract.py" "$F" "$B" "$T" > "$O/provenance-3098341a.json" 2> "$O/extraction.log" || {
  cat "$O/extraction.log" >&2
  exit 1
}
X="$(cat "$O/extraction.log")"
# extract.py exclusively creates the release directory and prints its path.
case "$X" in
  /private/tmp/qamig-release-????????) ;;
  *) echo "Unexpected path. Inspect the extraction log." >&2; exit 1 ;;
esac
test "$(dirname "$X")" = /private/tmp && test -d "$X" && test ! -L "$X"
trap 'rm -rf -- "$X"' EXIT
K="$X/toolkit"
python3 -IB "$N/limits.py" "$K" "$B" "$T" > "$O/limits-3098341a.json"
for trial in pilot sample tail bytes edge-main-lf edge-main-tail edge-v9-lf edge-v9-tail unattended; do
  case "$trial" in
    pilot|sample) label="$trial-archive" ;;
    *) label="$trial" ;;
  esac
  python3 -IB "$N/publication.py" "$K" "$B" "$T" "$trial" > "$O/$label-3098341a.json"
done
if test "$1" = --include-maximum; then
  df -h /private/tmp
  python3 -IB "$N/publication.py" "$K" "$B" "$T" maximum \
    "$O/pilot-archive-3098341a.json" "$O/sample-archive-3098341a.json" > "$O/maximum-3098341a.json"
fi
