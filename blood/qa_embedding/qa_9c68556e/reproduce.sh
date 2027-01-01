#!/bin/sh
# From repository root on the isolated MiniMac with the retained pinned inputs.
set -eu
umask 077
Q="$PWD/blood/qa_embedding"
N="$Q/qa_9c68556e"
F=/private/tmp/cbrecovery.jztygdql/corrected/frozen
T=$(mktemp -d /private/tmp/qa-4ccf.XXXXXXXX)
echo "Private evidence $T"
shasum -a 256 -c "$N/pins.txt"
shasum -a 256 -c "$Q/qa_1150cf24/pins.txt"
(cd "$F" && shasum -a 256 -c SHA256SUMS) > "$T/manifest-check.txt"
python3 -IB "$N/verify.py" > "$T/provenance.json"
trial() {
    label=$1
    shift
    code=0
    python3 -IB "$N/run.py" "$@" > "$T/$label.json" 2>"$T/$label.log" || code=$?
    echo "$code" > "$T/$label.rc"
    echo "$label $code"
}
trial loss loss
trial blind blind
python3 -IB "$Q/qa_4363bb3d/blind_totals.py" "$T/blind.json" > "$T/blind-aggregate.json"
trial controls controls
trial refresh refresh
trial direct direct
trial edge edge
trial topics topics
trial damage-2 refresh --damaged --record=2
trial damage-3 refresh --damaged --record=3
trial full-2 checkpoint --record=2
trial full-3 checkpoint --record=3
trial scope scope
trial extra-loss additional combined
trial extra-checkpoint additional incomplete
trial legacy-observed origin legacy
trial native-refresh origin native
trial native-2 origin native --damaged --record=2
trial native-3 origin native --damaged --record=3
trial public public_cases
python3 -IB "$N/score.py" "$T" > "$T/scores.txt"
python3 -IB "$N/audit.py" "$T" > "$T/audit.txt"
cat "$T/scores.txt"
