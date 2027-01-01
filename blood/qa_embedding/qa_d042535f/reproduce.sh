#!/bin/sh
set -eu
umask 077
Q="$PWD/blood/qa_embedding"
N="$Q/qa_d042535f"
I="$Q/qa_927b5644"
F=/private/tmp/cb-coverage.3aAFBSrS/dev/.scratch/candidate-6htduuy0/toolkit
out=$(mktemp -d "$N/replay-XXXXXXXX")
echo "$out"
mkdir -m 700 "$out/.sealed" "$out/reference"
T=$(mktemp -d /private/tmp/qa-r7-XXXXXXXX)
test -z "$(find "$F" -type l -print)"
R="$T/toolkit"
cp -R "$F" "$R"
echo "$R" > "$out/root.txt"
shasum -a 256 -c "$I/scorer-pins.txt"
shasum -a 256 -c "$N/probes.txt"
python3 -IB "$N/verify.py" "$R" > "$out/pins.json"
for group in translation new other; do
    sh "$N/suites.sh" "$R" "$out" "$group"
done
sh "$I/extract.sh" > "$out/reference/root.txt" 2> "$out/reference/manifest.txt"
python3 -IB "$I/verify.py" "$(cat "$out/reference/root.txt")" > "$out/reference/provenance.json"
sh "$N/reference.sh" "$out/reference"
python3 -IB "$N/verify.py" "$R" | cmp - "$out/pins.json"
python3 -IB "$N/cleanup.py" "$R" "$out"
python3 -IB "$N/compare.py" "$out" "$out/reference" > "$out/compare.txt"
python3 -IB "$N/held_comparison.py" "$out" "$I" > "$out/held_comparison.txt"
for s in public_scores observed margins audit; do python3 -IB "$N/$s.py" "$out" > "$out/$s.txt"; done
