#!/bin/sh
# Apply proposals/omp-config-2026-12.yml to ~/.omp/agent/config.yml with every check BEFORE the swap.
# Stops at the first failure; the live config is untouched unless every check passed.
#   1. back up the live config (mode kept)
#   2. build the candidate next to it (mktemp, 0600, same filesystem; never in /tmp)
#   3. merge checks (omp_config_merge.py exit 1 on a rule violation)
#   4. bin/policy-check on the candidate (POLICY_DIR as for the live policy)
#   5. omp's own loader on the candidate: a throw-away HOME holding only the candidate, PI_CODING_AGENT_DIR pointed at
#      it (an inherited one is overridden), a clean empty cwd (no project .omp layer); `omp config path` must be that
#      directory and modelRoles, retry.fallbackChains and update.auto as loaded by omp must equal the candidate's
#   6. atomic rename over the live config; the backup path is recorded for rollback
set -eu
umask 077
TK=$(cd "$(dirname "$0")/.." && pwd)
CFG="$HOME/.omp/agent/config.yml"
STAMP=$(date +%Y%m%d-%H%M%S)
BACKUP="$CFG.bak-$STAMP"
RECORD="$HOME/.conductor/quota-router-apply-$STAMP.env"
CANDIDATE=$(mktemp "$CFG.candidate.XXXXXX")
CHECKHOME=$(mktemp -d "$HOME/.omp/agent/.candidate-home.XXXXXX")
cleanup() { rm -f "$CANDIDATE"; rm -rf "$CHECKHOME"; }
trap cleanup EXIT

cp -p "$CFG" "$BACKUP"
python3 "$TK/proposals/omp_config_merge.py" "$CFG" > "$CANDIDATE"
OMP_CONFIG="$CANDIDATE" "$TK/bin/policy-check" --json > /dev/null

AGENT="$CHECKHOME/.omp/agent"
mkdir -p "$AGENT" "$CHECKHOME/cwd" "$CHECKHOME/out"
cp "$CANDIDATE" "$AGENT/config.yml"
omp_candidate() { (cd "$CHECKHOME/cwd" && env HOME="$CHECKHOME" PI_CODING_AGENT_DIR="$AGENT" omp "$@"); }
WANT=$(cd "$AGENT" && pwd -P)
GOT=$(omp_candidate config path)
GOT=$(cd "$GOT" && pwd -P)
if [ "$GOT" != "$WANT" ]; then
  echo "apply-omp-config: omp reads $GOT, not the candidate $WANT; refusing" >&2
  exit 1
fi
omp_candidate config get modelRoles --json > "$CHECKHOME/out/roles.json"
omp_candidate config get retry.fallbackChains --json > "$CHECKHOME/out/chains.json"
omp_candidate config get update.auto --json > "$CHECKHOME/out/update.json"
python3 "$TK/proposals/omp_config_merge.py" --verify-loaded "$CANDIDATE" \
  modelRoles="$CHECKHOME/out/roles.json" retry.fallbackChains="$CHECKHOME/out/chains.json" \
  update.auto="$CHECKHOME/out/update.json"
python3 -c 'import json,sys; sys.exit(0 if json.load(open(sys.argv[1]))["value"] is False else 1)' "$CHECKHOME/out/update.json"

chmod 600 "$CANDIDATE"
mv -f "$CANDIDATE" "$CFG"
mkdir -p "$HOME/.conductor"
printf 'BACKUP=%s\n' "$BACKUP" > "$RECORD"
echo "applied; backup $BACKUP; rollback record $RECORD"
