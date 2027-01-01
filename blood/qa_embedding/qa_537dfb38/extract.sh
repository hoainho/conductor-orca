#!/bin/sh
set -eu
umask 077
N="$PWD/blood/qa_embedding/qa_537dfb38"
F=/private/tmp/cb-life.71inifey/provisional
head -3 "$N/archive-pins.txt" | shasum -a 256 -c - >&2
T=$(mktemp -d /private/tmp/qaint-XXXXXXXX)
echo "$T/toolkit"
cp "$F/toolkit.tar" "$T/toolkit.tar"
(cd "$T" && tar -xpf toolkit.tar && shasum -a 256 -c "$F/SHA256SUMS") >&2
