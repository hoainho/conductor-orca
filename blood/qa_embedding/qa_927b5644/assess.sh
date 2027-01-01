#!/bin/sh
set -eu
umask 077
N="$PWD/blood/qa_embedding/qa_927b5644"
out="$1"
for suite in safety public_scores supplement integrity score observed margins audit; do
    code=0
    python3 -IB "$N/$suite.py" "$out" > "$out/$suite.txt" || code=$?
    echo "$suite $code"
done
