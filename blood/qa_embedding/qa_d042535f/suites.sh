#!/bin/sh
set -eu
umask 077
N="$PWD/blood/qa_embedding/qa_d042535f"
trial() { python3 -IB "$N/driver.py" "$R" "$out" "$@"; }
R="$1"
out="$2"
case "$3" in
translation)
 trial public public
 trial blind blind
 python3 -IB "$PWD/blood/qa_embedding/qa_4363bb3d/blind_totals.py" "$out/.sealed/blind.json" > "$out/blind-aggregate.json"
 trial pack pack_blind
 ;;
other)
 trial extra extra
 trial paraphrase paraphrase
 trial topics topics
 ;;
new)
 trial novel novel
 trial formats formats
 trial typed typed
 ;;
esac
