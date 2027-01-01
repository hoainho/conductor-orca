#!/bin/sh
set -eu
umask 077
N="$PWD/blood/qa_embedding/qa_927b5644"
F=/private/tmp/cb-integration.JfDz92MX/frozen
head -2 "$N/archive-pins.txt" | shasum -a 256 -c - >&2
T=$(mktemp -d /private/tmp/qaint-XXXXXXXX)
echo "$T/toolkit"
cp "$F/toolkit.tar" "$T/toolkit.tar"
(cd "$T" && tar -xf toolkit.tar && shasum -a 256 -c "$F/SHA256SUMS") >&2
