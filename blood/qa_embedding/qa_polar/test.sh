#!/bin/sh
set -eu
umask 077
Q="$PWD/blood/qa_embedding"
T="$Q/qa_polar"
H="$Q/qa_014501c7"
out="$1"
shift
R=$(cat "$out/root.txt")
shasum -a 256 -c "$T/input-pins.txt" > "$out/checked-inputs.txt"
shasum -a 256 -c "$H/scorer-pins.txt" > "$out/checked-scorer.txt"
python3 -IB "$out/verify.py" "$R" | cmp - "$out/provenance.json"
for label in "$@"; do
    available=$(df -k /private/tmp | awk 'NR==2 {print $4}')
    test "$available" -gt 4194304
    echo "$label $available KiB available" >> "$out/disk.txt"
    suite=$label
    if test "$label" = pack; then suite=pack_blind; fi
    python3 -IB "$out/driver.py" "$R" "$out" "$label" "$suite"
    if test "$label" = blind; then
        python3 -IB "$Q/qa_4363bb3d/blind_totals.py" "$out/.sealed/blind.json" > "$out/blind-aggregate.json"
    else
        test "$(cat "$out/$label.rc")" = 0
    fi
done
python3 -IB "$out/audit.py" "$out" > "$out/audit.txt"
python3 -IB "$T/score.py" "$out" > "$out/comparison.txt"
