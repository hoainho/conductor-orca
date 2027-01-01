#!/bin/sh
# Run from conductor-blood. Store synthetic results in a fresh private directory.
set -eu
umask 077
N="$PWD/blood/qa_embedding/qa_6d792a5b"
T=$(mktemp -d /private/tmp/qachecks-XXXXXXXX)
echo "Evidence $T"
R=$(sh "$N/extract.sh" 2>"$T/manifest.txt")
case "$R" in /private/tmp/qaint-????????/toolkit) ;; *) exit 2 ;; esac
trap 'rm -rf -- "${R%/toolkit}"' EXIT
python3 -IB "$N/verify.py" "$R" > "$T/provenance.json"
trial() {
    label=$1
    shift
    code=0
    python3 -IB "$N/run.py" "$R" "$@" > "$T/$label.json" 2>"$T/$label.log" || code=$?
    echo "$code" > "$T/$label.rc"
    echo "$label $code"
    test "$code" -eq 0
}
trial loss loss
trial extra-loss additional combined
trial extra-checkpoint additional incomplete
trial direct direct
trial edge edge
trial scope scope
trial public public
trial native-2 origin native --damaged --record=2
trial native-3 origin native --damaged --record=3
trial legacy-3 origin legacy --damaged --record=3
trial legacy origin legacy
trial boundaries boundaries
trial pending pending
trial retirement retirement
trial removal removal
python3 -IB "$N/check.py" "$T" > "$T/checks.txt"
cat "$T/checks.txt"
