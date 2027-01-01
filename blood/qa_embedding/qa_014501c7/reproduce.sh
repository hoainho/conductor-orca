#!/bin/sh
# From conductor-blood with pinned archive, historical fixture and lock still present.
set -eu
umask 077
N="$PWD/blood/qa_embedding/qa_014501c7"
out=$(mktemp -d "$N/recheck-XXXXXXXX")
mkdir -m 700 "$out/.sealed"
echo "$out"
shasum -a 256 -c "$N/scorer-pins.txt"
shasum -a 256 -c "$PWD/blood/qa_embedding/qa_1150cf24/pins.txt"
sh "$N/extract.sh" > "$out/root.txt" 2>"$out/manifest.txt"
R=$(cat "$out/root.txt")
case "$R" in /private/tmp/qaint-????????/toolkit) ;; *) exit 2 ;; esac
cleanup_qa_package() {
    python3 -IB "$N/cleanup.py" "$R" "$out"
}
trap cleanup_qa_package EXIT
python3 -IB "$N/verify.py" "$R" > "$out/provenance.json"
for group in recovery binding copied translation; do
    sh "$N/suites.sh" "$R" "$out" "$group"
done
python3 -IB "$N/verify.py" "$R" | cmp - "$out/provenance.json"
python3 -IB "$N/driver.py" "$R" "$out" verdict verdict
python3 -IB "$N/driver.py" "$R" "$out" verdict_confirmed verdict_confirmed
python3 -IB "$N/driver.py" "$R" "$out" fresh fresh
sh "$N/assess.sh" "$out"
sh "$N/extended.sh" "$out"
