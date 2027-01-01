#!/bin/sh
# Execute from repository root, retaining aggregate and raw results privately.
set -eu
umask 077
Q="$PWD/blood/qa_embedding"
N="$Q/qa_a5555c2b"
T=$(mktemp -d /private/tmp/qa-r6.XXXXXXXX)
echo "Evidence $T"
shasum -a 256 -c "$N/pins.txt"
shasum -a 256 -c "$Q/qa_1150cf24/pins.txt"
python3 -IB "$N/verify.py" > "$T/provenance.json"
trial() {
    label=$1
    shift
    code=0
    python3 -IB "$N/run.py" "$@" > "$T/$label.json" 2>"$T/$label.log" || code=$?
    echo "$code" > "$T/$label.rc"
    echo "$label $code"
}
trial blind blind
python3 -IB "$Q/qa_4363bb3d/blind_totals.py" "$T/blind.json" > "$T/blind-aggregate.json"
trial pack pack_blind
trial public public_cases
trial topics topics
trial sparse sparse
trial polarity polarity
python3 -IB "$N/summary.py" "$T" > "$T/summary.txt"
