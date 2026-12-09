# Devin credential isolation (item 253) — owner proposal, not applied

OMP 19.4.7 was checked offline using `omp config list`, `omp usage --help`,
`omp --help`, and the installed program's account-policy schema and Devin
usage adapter. `auth.accountPolicies` matches stored **OAuth identities**, not
numeric credential IDs; it supports priority and reserve thresholds, not a
credential denylist. `task.agentAccountPools` uses OAuth identities and is for
OMP task agents, not the top-level OMP process Orca starts. `retry.usageAwareFallback`
and `retry.usageReservePolicy` control fallback/reserve handling; they are not a
hard filter excluding all old Devin credentials from a directly selected Devin
model. Devin can mark an exhausted window as `warning` when there is overage
balance; the gate uses only the included weekly quota fraction.

**Owner-only option:** use an isolated OMP profile with only the authorized
Devin OAuth seat. Sign in normally in the new profile; do not export, copy or
edit the credential database. Do not enable paid overage, enable fallback to
Infistar, or loosen account/model policy. Confirm that both quota sampling and
the launched Orca OMP process use the same profile, with the same model and
effort. Use a separate `QUOTA_STATE` for that profile so observer samples are
not mixed with the shared profile's credential IDs. With no other Devin login
in that profile, OMP cannot select an old seat. If Orca cannot guarantee the
same profile for sampling and launch, leave Devin dispatch paused; do not edit
block rows or force a retry. Rollback is to stop using that profile, not to
alter the shared store.

**Acceptance before rollout:** cross-vendor review the exact change; compare
IDs, credential types, block expiry and fresh included weekly readings only.
Send one owner-authorized low-cost turn and verify the credential ID from the
actual OMP turn, not from the profile inventory or a green gate. A blocked row
is not proof that an already-running OMP session changed credential. Unknown
attribution or another weekly exhaustion means wait and inspect, not an
automatic retry. Checkpoint and prove writer exit before replacement.

`observer-check` is read-only. It can report warning IDs from the last fresh
quota-gate sample or credential-keyed OMP history. History keyed only by vendor
account identity does not identify a credential and is not substituted for a
missing sample.

For an Orca worker not wrapped in `observer-run`, when the actual failed turn
has been identified, the coordinator can call `dispatch handoff` with the
existing dispatch, task, worktree and checkpoint and add `--weekly-exhausted`.
Add `--credential-id ID` only on exact attribution. This records a quota
signal, rechecks the gate and does not start a replacement unless OMP can skip
the failed slot and fresh usable quota remains. A normal `observer-run` quota
record tied to that dispatch and task is picked up without the flag.
