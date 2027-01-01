#!/bin/sh
set -eu
umask 077
Q="$PWD/blood/qa_embedding"
N="$Q/qa_014501c7"
out="$1"
python3 -IB "$N/extended.py" "$out" > "$out/extended.txt"
python3 -IB "$N/compare.py" "$out" "$Q/qa_d042535f/reference" > "$out/compare.txt"
python3 -IB "$N/held_comparison.py" "$out" "$Q/qa_927b5644" > "$out/held_comparison.txt"
python3 -IB "$N/fresh_score.py" "$out" > "$out/fresh_score.txt"
