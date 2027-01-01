#!/bin/sh
# Run from conductor-blood with the pinned inputs still available. Receipts go to a new private folder.
set -eu
umask 077
Q="$PWD/blood/qa_embedding"
N="$Q/qa_7d1e583e"
F=/private/tmp/cb-r7.wSwMJIvz/retrieval-final
shasum -a 256 -c "$N/test-pins.txt"
shasum -a 256 -c "$N/deps.txt"
out=$(mktemp -d "$N/replay-XXXXXXXX")
mkdir -m 700 "$out/.sealed"
echo "$out"
T=$(mktemp -d /private/tmp/qa-r7-XXXXXXXX)
R="$T/toolkit"
trap 'test -d "$T" && rm -rf -- "$T"' EXIT
test -z "$(find "$F" -type l -print)"
cp -R "$F" "$R"
python3 -IB "$N/verify.py" "$R" > "$out/pins.json"
trial() {
    label=$1
    suite=$2
    rc=0
    python3 -IB "$N/run.py" "$R" "$suite" > "$out/$label.json" 2> "$out/$label.log" || rc=$?
    echo "$rc" > "$out/$label.rc"
    test "$rc" -eq 0 || { test "$suite" = blind && test "$rc" -eq 1 && test -s "$out/$label.json"; }
}
for suite in public extra boundaries pending retirement collision; do
    trial "$suite" "$suite"
done
python3 -IB "$N/public_scores.py" "$out" > "$out/public_scores.txt"
python3 -IB "$N/safety.py" "$out" > "$out/safety.txt"
python3 -IB "$N/verify.py" "$R" | cmp - "$out/pins.json"
shasum -a 256 -c "$N/test-pins.txt"
trial .sealed/blind blind
python3 -IB "$Q/qa_4363bb3d/blind_totals.py" "$out/.sealed/blind.json" > "$out/blind-aggregate.json"
trial pack pack_blind
python3 -IB "$N/aggregate.py" "$out" > "$out/aggregate.txt"
python3 -IB "$N/verify.py" "$R" | cmp - "$out/pins.json"
# Overall process exit code is the original sealed scorer's status. Consult each receipt separately.
exit "$(cat "$out/.sealed/blind.rc")"
