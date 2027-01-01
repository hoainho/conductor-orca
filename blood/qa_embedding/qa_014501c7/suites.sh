#!/bin/sh
set -eu
umask 077
N="$PWD/blood/qa_embedding/qa_014501c7"
R="$1"
out="$2"
trial() { python3 -IB "$N/driver.py" "$R" "$out" "$@"; }
case "$3" in
 translation)
 trial public public
 trial blind blind
 python3 -IB "$PWD/blood/qa_embedding/qa_4363bb3d/blind_totals.py" "$out/.sealed/blind.json" > "$out/blind-aggregate.json"
 trial pack pack_blind
 trial controls controls
 trial refresh refresh
 trial legacy-observed origin legacy
 trial native-refresh origin native
 trial public_direct public_direct
 ;;
 recovery)
 trial loss loss
 trial extra-loss additional combined
 trial extra-checkpoint additional incomplete
 trial direct direct
 trial edge edge
 trial scope scope
 trial topics topics
 for row in 2 3; do
     trial damage-$row refresh --damaged --record=$row
     trial full-$row checkpoint --record=$row
     trial native-$row origin native --damaged --record=$row
 done
 trial legacy-3 origin legacy --damaged --record=3
 ;;
 binding)
 trial boundaries boundaries
 trial pending pending
 trial retirement retirement
 trial removal removal
 trial collision collision
 trial extra extra
 trial paraphrase paraphrase
 ;;
 copied) trial copied copied; trial journal journal
 trial novel novel
 trial typed typed
 trial formats formats ;;
esac
