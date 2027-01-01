#!/bin/sh
set -eu
umask 077
Q="$PWD/blood/qa_embedding"
T="$Q/qa_polar"
M="$Q/qa_537dfb38"
Z="$Q/qa_df885a5e"
for suite in safety supplement extended observed; do
    python3 -IB "$M/$suite.py" "$M" > "$M/$suite.txt"
done
python3 -IB "$T/table.py" "$M" > "$M/layers.md"
python3 -IB "$T/equal.py" "$Z" "$M" > "$M/versus-corrected.txt"
python3 -IB "$T/aggregate.py" "$M" > "$M/held-aggregate.txt"
python3 -IB "$M/held.py" "$M" > "$M/held-vs-corrected.txt"
python3 -IB "$M/audit.py" "$M" | cmp - "$M/audit.txt"
