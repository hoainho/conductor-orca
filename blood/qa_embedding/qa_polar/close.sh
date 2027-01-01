#!/bin/sh
set -eu
umask 077
out="$1"
R=$(cat "$out/root.txt")
python3 -IB "$out/verify.py" "$R" | cmp - "$out/provenance.json"
python3 -IB "$out/audit.py" "$out" | cmp - "$out/audit.txt"
python3 -IB "$out/cleanup.py" "$R" "$out" > "$out/removed-package.txt"
test ! -e "$(dirname "$R")"
cat "$out/removed-package.txt"
