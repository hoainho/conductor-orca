#!/bin/sh
set -eu
umask 077
N="$PWD/blood/qa_embedding/qa_polar_reference"
F=/private/tmp/cb-backfill.JKvgQiGj/frozen
head -2 "$N/archive-pins.txt" | shasum -a 256 -c - >&2
T=$(mktemp -d /private/tmp/qaint-XXXXXXXX)
echo "$T/toolkit"
cp "$F/toolkit.tar" "$T/toolkit.tar"
(cd "$T" && tar -xpf toolkit.tar && shasum -a 256 -c "$F/SHA256SUMS") >&2
