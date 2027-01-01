#!/bin/sh
# Rehearse the frozen package from the repository root. Always write new evidence.
set -eu
umask 077
q="$PWD/blood/qa_embedding"
o="$q/qa_4363bb3d"
src=/private/tmp/cbnext.eyeTFReL/frozen/toolkit
native=4363bb3d65a048e19447b3639995e0470268048f1db6da83159803ae664fbfe9
docs=3a02dfc0c8bf19575c4bf439ae1b364732db97ee63f2192b925ed7f1fab8b268
shasum -a 256 -c "$o/frozen/pins.txt"
shasum -a 256 -c "$q/qa_1150cf24/pins.txt"
t=$(mktemp -d /private/tmp/qa4363.XXXXXXXX)
echo "Results in $t"
mkdir "$t/raw" "$t/adjusted"
(cd "$src/.." && shasum -a 256 -c SHA256SUMS) > "$t/manifest-check.txt"
python3 -IB "$o/frozen_run.py" verify > "$t/provenance.json"
save_result() {
  output=$1
  shift
  rc=0
  python3 -IB "$o/frozen_run.py" "$@" > "$output.json" 2> "$output.log" || rc=$?
  echo "$rc" > "$output.rc"
  echo "$output exit $rc"
}
suite() {
  save_result "$t/$1/$2" "$3" "$2" --release "$src" --sha "$native" --docs-sha "$docs"
}
suite raw blind runner
if test -s "$t/raw/blind.json"; then
  python3 -IB "$o/blind_totals.py" "$t/raw/blind.json" > "$t/blind-aggregate.json"
fi
suite raw queue runner
for s in queue backlog recovery revisions models; do
  suite adjusted "$s" profile_run
done
for s in backup safety queries; do save_result "$t/$s" targeted "$s"; done
save_result "$t/restricted-ipc" unavailable --restricted-ipc
save_result "$t/damaged" refresh --damaged
for i in 1 2 3; do save_result "$t/damaged-$i" refresh --damaged --record="$i"; done
for s in diagnostics controls refresh dispatch; do save_result "$t/$s" "$s"; done
score() {
  output=$1
  shift
  rc=0
  python3 -IB "$@" > "$output" 2> "$output.err" || rc=$?
  echo "$output exit $rc"
  tail -1 "$output"
}
score "$t/adjusted/checks.txt" "$q/check.py" "$t/adjusted/queue.json" "$t/adjusted/recovery.json"
score "$t/adjusted/additional.txt" "$q/multilingual/assess.py" "$t/adjusted" models
score "$t/focused.txt" "$o/focused.py" "$t"
score "$t/regressions.txt" "$o/regressions.py" "$t"
