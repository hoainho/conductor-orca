# Governed entry: `bin/dispatch`, `bin/admit`, `bin/preflight heavy`

Scope: the parent-only lane where Nho and Nick start OMP workers through Orca. Per-provider count cap is retired by
`max_workers_per_provider: 0` (exact integer zero; `false`, `0.0`, `null`, `"0"` are refused). The host total of 8 stays.

## What is one path

`bin/dispatch <profile> <role> --spec-file F` replaces the separate "pick, budget check, worker-start" sequence:

1. Parse flags against an allow-list. Anything it cannot cover is refused (`shape_unsupported`), never forwarded:
   `--task`, `--terminal`, `--retry-of`, `--retry-request`, `--deps`, `--parent`, `--on`, `--agent`, `--model`, `--effort`,
   `--spec`, `--setup run|inherit`, `--environment` other than `local`, unknown flags, a spec that is not a `.md`/`.yaml` file.
2. Build the exact spec text (the file, plus a typed `conductor-budget:` line when `--budget-usd/--budget-time` are given,
   plus the standing heavy-job rule), validate it, and pass **those bytes** to `worker-start --spec-file -`. The receipt
   carries `spec_sha256` of what was sent.
3. Require `transition.json` (see Transition), policy-check pass, then take the host admission lock.
4. Inventory, duplicate-scope check, eligibility, lease, launch, classify, record, release.

Launch argv is fixed: `worker-start --spec-file - --agent omp --model @<role> --environment local --json --timeout-ms N`
plus the allowed pass-through flags; `--setup skip` is added for `--worktree new-child|new-top-level`.

## Budget

Markdown specs carry exactly one line `conductor-budget: max_cost_usd=<decimal> max_time=<n>s|m|h`. YAML specs use the
schema-1 `budget:` block (duplicate keys, `.inf`, `.nan`, bool, zero, over-ceiling are refused). Default ceiling 15 USD /
2 h; `--max-cost-usd/--max-time` can only tighten. The declaration is a declared bound: Orca has no spend or time
parameter, so nothing stops an overrun at runtime. Prose such as "35 minutes / $5" is not a declaration.

## Inventory and counting

- `worker-list` pages are followed to the end (cursor loops, errors, malformed JSON, a missing scope = `coverage_unproven`,
  exit 4, no launch). If the caller is Run-bound, every Run from `run-list` is read with `--run` and unioned.
- One seat per exact terminal; follow-up dispatches share it. `retained` and `reclaimable` workers count.
- `live` counts. `exited` does not. `unverifiable`/unknown liveness counts as an uncertain seat until `admit ack-uncertain`
  records an owner check; a live seat can never be acknowledged. Settled rows with no terminal are not seats.
- Per-provider zero: a seat counts toward the total without any provider attribution. OMP role labels (`omp/@plan`) are never a provider.
  A positive cap needs every counted seat attributed to a real provider, otherwise `per_provider_attribution_unavailable`.
- Role eligibility, vendor independence (`--against`), quota and blocks still come from `picker.choose` and need model evidence.
  The role's own OMP target (and its fallbacks when OMP fallback is enabled) must itself be eligible, not just some other selector.
- Legacy `conductor status` running rows count toward the same total.

## Lock, leases, ambiguity

`$STATE/admission.lock` (flock) is held from inventory to the recorded start outcome by every governed launch of this user.
`leases.json` records each launch: `reserved` -> `started` (dispatch known) or `ambiguous`.
A started lease holds a seat until the dispatch is visible in `worker-list`; the same scope is never dispatched twice while
its worker is live (`duplicate_scope`); a live worker in the same `path:` worktree and role blocks a second.

Ambiguous outcomes (timeout, non-zero exit without a clean receipt, crashed launcher) keep the seat and scope held; nothing
is resent. Only `Nothing was sent` and `state: failed` without residual resources free the seat. Reconcile with evidence:

```
orca orchestration request-show --request <id>   # or worker-list / worker-show
bin/admit reconcile <lease> --resolution started --dispatch <id> --reason "..."
bin/admit reconcile <lease> --resolution not_started --reason "request-show absent and no row"
```

`absent` from request-show is not proof; the operator owns that call and the reason is logged in `receipts.jsonl`.
An ambiguous lease with a visible row is counted twice until reconciled (conservative).

## Heavy slots

`bin/preflight heavy --owner who [--task id] [--wait s] -- cmd` holds one of 2 flock slots in the canonical
`$STATE/heavy` for the wrapper's lifetime and for every descendant that keeps the inherited descriptor. `--wait` is finite
(0..3600). Slot count and directory are not options. stderr ends with `CONDUCTOR_HEAVY {json}` lines: `admitted`,
then `payload_exit` (the command's own status, including 75), or `at_heavy_capacity` (exit 75, with holders),
`tool_error` (126/127), `transition_unacknowledged` (2). `heavy-status` lists owners.

Limits: detached work that closes inherited descriptors, work started without the wrapper, Orca setup hooks, user tabs, CI
and existing unwrapped jobs (e.g. an in-flight reservation by another owner) are not counted. Killing only the wrapper does
not free the slot while the payload lives.

## Transition

`bin/admit transition-ack --owner O --reason R --unwrapped-heavy drained|reserved:<label>` records the inventory, requires
no unacknowledged uncertain seat and no open lease, and the owner's statement that existing unwrapped heavy jobs are drained
or re-held through `preflight heavy`. `dispatch` and `heavy` refuse until it exists.

## Not covered

Manual agent tabs, legacy/manual launches and any out-of-band work are visible only if Orca lists them or legacy status
reports them. Existing-task and terminal-reuse starts go through plain `orca` and are not governed (and are refused here).
Orca `worker-start` cannot be wrapped by this lock for callers who invoke `orca` directly.

Exit codes: 0 launched, 2 refused, 3 capacity/duplicate, 4 coverage unproven, 5 ambiguous, 75 admission lock busy.
