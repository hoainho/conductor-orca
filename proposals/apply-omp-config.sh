#!/bin/sh
# Apply proposals/omp-config-2026-12.yml to ~/.omp/agent/config.yml with every check BEFORE the swap.
# Stops at the first failure; the live config is untouched unless every check passed.
#   1. back up the live config (mode kept)
#   2. build the candidate next to it (mktemp, 0600, same filesystem; never in /tmp)
#   3. merge checks (omp_config_merge.py exit 1 on a rule violation)
#   4. bin/policy-check on the candidate (POLICY_DIR as for the live policy)
#   5. omp's own loader on the candidate, in a throw-away HOME: modelRoles, retry.fallbackChains, update.auto=false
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
mkdir -p "$CHECKHOME/.omp/agent"
cp "$CANDIDATE" "$CHECKHOME/.omp/agent/config.yml"
HOME="$CHECKHOME" omp config get modelRoles > /dev/null
HOME="$CHECKHOME" omp config get retry.fallbackChains > /dev/null
test "$(HOME="$CHECKHOME" omp config get update.auto | tr -d '[:space:]')" = false
chmod 600 "$CANDIDATE"
mv -f "$CANDIDATE" "$CFG"
mkdir -p "$HOME/.conductor"
printf 'BACKUP=%s\n' "$BACKUP" > "$RECORD"
echo "applied; backup $BACKUP; rollback record $RECORD"
