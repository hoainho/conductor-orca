#!/bin/sh
# Idle replay from conductor-blood after original roots are removed. No new build.
set -eu
umask 077
q="$PWD/blood/qa_embedding"
t="$q/qa_polar"
a="$q/qa_polar_reference"
b="$q/qa_df885a5e"
d=$(mktemp -d "$t/idle-XXXXXXXX")
echo "$d"
clean_timing_inputs() {
  for key in "$a" "$b"; do
    case "$key" in "$a") folder="$d/a" ;; *) folder="$d/b" ;; esac
    if test -s "$folder/root.txt"; then
      python3 -IB "$key/cleanup.py" "$(cat "$folder/root.txt")" "$folder"
    fi
  done
}
trap clean_timing_inputs EXIT
for key in "$a" "$b"; do
    case "$key" in "$a") folder="$d/a" ;; *) folder="$d/b" ;; esac
    mkdir "$folder"
    test "$(df -k /private/tmp | awk 'NR==2 {print $4}')" -gt 4194304
    sh "$key/extract.sh" > "$folder/root.txt" 2> "$folder/manifest.txt"
    python3 -IB "$key/verify.py" "$(cat "$folder/root.txt")" | cmp - "$key/provenance.json"
done
python3 -IB "$t/paired.py" "$d/paired" "$(cat "$d/a/root.txt")" "$(cat "$d/b/root.txt")" > "$d/blocks.txt"
python3 -IB "$t/timing.py" "$d/paired" > "$d/timing.txt"
cat "$d/timing.txt"
