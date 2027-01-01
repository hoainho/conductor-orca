#!/bin/sh
set -eu
umask 077
N="$PWD/blood/qa_embedding/qa_df885a5e"
F=/private/tmp/cb-polar.WOn2B7Ts/evidence/release
head -3 "$N/archive-pins.txt" | shasum -a 256 -c - >&2
T=$(mktemp -d /private/tmp/qaint-XXXXXXXX)
echo "$T/toolkit"
cp "$F/toolkit.tar" "$T/toolkit.tar"
(cd "$T" && tar -xpf toolkit.tar && shasum -a 256 -c "$F/SHA256SUMS") >&2
