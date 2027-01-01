#!/bin/sh
set -eu
umask 077
Q="$PWD/blood/qa_embedding"
T="$Q/qa_polar"
H="$Q/qa_014501c7"
out="$1"
df -h /private/tmp
test "$(df -k /private/tmp | awk 'NR==2 {print $4}')" -gt 4194304
python3 -IB "$T/setup.py" "$out"
if test "$out" = "$Q/qa_polar_reference"; then
    cp "$H/root.txt" "$out/root.txt"
else
    sh "$out/extract.sh" > "$out/root.txt" 2> "$out/manifest.txt"
fi
R=$(cat "$out/root.txt")
python3 -IB "$out/verify.py" "$R" > "$out/provenance.json"
head -9 "$out/provenance.json"
