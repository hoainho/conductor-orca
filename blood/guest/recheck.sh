#!/bin/zsh
# Host denial controls only, never starts a VM. Run at the worktree root.
set -eu
caller_mask=$(umask)
umask 077
[[ "$(hostname -s)" = Mac-Mini && "$(uname -m)" = arm64 ]]
[[ "$(git rev-parse HEAD)" = 39f3e3b432c0abaca352bc638798f39101717fdb ]]
export GIT_OPTIONAL_LOCKS=0 PYTHONDONTWRITEBYTECODE=1
git diff --exit-code HEAD
C=$(tail -1 .scratch/faults/paths)
[[ "$C" == "$PWD"/.scratch/rebuild-*/source/.scratch/candidate-*/toolkit ]]
python3 -IB blood/faults/verify.py
P=$(mktemp -d "$PWD/.scratch/guest-denied-XXXXXXXX")
echo "Private controls in $P"
# Only the private container needs the restrictive mask. Keep the original
# test process creation modes and the caller’s existing permission policy.
umask "$caller_mask"
python3 -IB blood/account_boundary.py "$C" >"$P/denied.json"
cmp "$P/denied.json" blood/guest/denied.json
for mode in uid-v9 uid-receipts; do
  target="$C"
  extra=()
  if [[ "$mode" = uid-v9 ]]; then target=.;extra=(--uid-account);fi
  for i in 0 1 2 3 4; do
    python3 -IB blood/regression.py "$target" "$i/5" '^tests[.]test_(dispatch|quota_cli)[.]' --deny-host-inventory "${extra[@]}" >"$P/$mode-$i.log" 2>&1 &
  done
  wait
done
python3 -IB blood/service_results.py "$P"/uid-v9-?.log -- "$P"/uid-receipts-?.log >"$P/uid.json"
python3 -IB blood/account_causes.py "$P" blood/faults >"$P/causes.json"
python3 -IB blood/guest/verify.py "$C" "$P" >"$P/host-control.json"
cmp "$P/host-control.json" blood/guest/host-control.json
