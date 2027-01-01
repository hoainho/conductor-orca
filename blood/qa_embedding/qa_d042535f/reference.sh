#!/bin/sh
set -eu
umask 077
N="$PWD/blood/qa_embedding/qa_d042535f"
I="$PWD/blood/qa_embedding/qa_927b5644"
out="$1"
REF=$(cat "$out/root.txt")
for suite in novel typed formats; do
    code=0
    python3 -IB "$N/reference_run.py" "$REF" "$suite" > "$out/$suite.json" 2> "$out/$suite.log" || code=$?
    echo "$code" > "$out/$suite.rc"
    echo "$suite $code"
done
python3 -IB "$I/verify.py" "$REF" | cmp - "$out/provenance.json"
python3 -IB "$I/cleanup.py" "$REF" "$out"
