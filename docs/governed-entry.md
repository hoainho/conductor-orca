# Governed entry: `bin/dispatch`, `bin/admit`, `bin/preflight heavy`

Scope: the parent-only lane where Nho and Nick start OMP workers through Orca. Both count comparisons are off when the policy
limits are the exact integer `0`: `max_workers_total: 0` and `max_workers_per_provider: 0` (`false`, `0.0`, `null`, `"0"`, negatives
are refused, never read as unlimited). A positive value keeps its old meaning (control). Heavy phases have **no slot, queue or count**.
Quota, budget, profile, role, vendor independence, scoped writer exclusion and same-work receipt dedup stay.

## What is one path

`bin/dispatch <profile> <role> --spec-file F (--item N | --name W | --worktree path:D) ...` replaces "pick, budget check, worker-start":

1. Parse flags against an allow-list. Anything it cannot cover is refused (`shape_unsupported`), never forwarded:
   `--task`, `--terminal`, `--retry-of`, `--retry-request`, `--deps`, `--parent`, `--on`, `--agent`, `--model`, `--effort`,
   `--spec`, `--setup run|inherit`, `--environment` other than `local`, unknown flags, a spec that is not a `.md`/`.yaml` file,
   `--worktree` selectors other than `path:<dir>`, `current`, `new-child`, `new-top-level` (they cannot be bound to a directory),
   and `new-*` without an explicit `--repo`. A launch with no stable work unit (`--item`, `--name` or `path:`) is `scope_undefined`.
2. Build the exact spec text (file + typed `conductor-budget:` line when flags are given + the trusted heavy directive), validate
   it, and pass **those bytes** to `worker-start --spec-file - --full`. The receipt carries `spec_sha256` (sent) and
   `original_sha256` (the file as authored).
3. Require policy-check pass, **the effective OMP settings at the launch target**, the identity preflight on the
   selected checkout, then take the host admission lock (a lock around the roster read and the lease write, not a count).
4. Inventory, business-scope check, eligibility, durable intent, launch, classify, record, release.

### Which OMP config is the source (item 1)

`OMP_CONFIG` is a toolkit loader override; Orca-launched OMP never reads it. OMP itself (v19.1.1, checked with the read-only
`omp config list --json` / `--scope project`) layers `<cwd>/.omp/config.yml` key-by-key over the global
`~/.omp/agent/config.yml`; only the **exact launch directory** counts. `worker-start` cannot pass `--config/--profile`. So the
dispatcher runs `omp config list --json` **in the target worktree** and uses what OMP reports, not any file the toolkit chose:

- existing worktree (`--worktree path:D`/`current`): effective = global + `D/.omp/config.yml`. Role targets and enabled fallbacks are
  checked on that. With the owner's real home config (`modelFallback: true`, chains incl. Anthropic) `@review`/`@verify` after
  Claude work are refused (`role_target_ineligible`), as before.
- staged scope, `policy/omp-scope.json` (schema 1, pinned `omp_version`, `enforce_roles`, one selector per role, all three
  fallback switches off): `bin/admit omp-scope provision --worktree D` writes that overlay as `D/.omp/config.yml` (refuses to
  overwrite a different file without `--replace`; never touches the global file). An enforced role is admitted only when
  OMP reports the project layer equal to the staged overlay at `D` and the installed version equals the pin
  (`omp_scope_unproven` / `omp_scope_mismatch` / `omp_version_mismatch` otherwise). Receipt `omp_runtime` records source, version,
  layer keys and hashes, role route and fallback flags. The project file affects every OMP session started in exactly `D`.
- `new-child|new-top-level`: the worktree does not exist, so only the global layer is readable. An enforced role is refused
  (`omp_runtime_unprovable`: create the worktree, provision, then dispatch to `path:`), and any role is refused when the repository
  commits its own `.omp/config.yml`.
- `--repo` (`path:`, `id:`, `name:` via `orca repo list`) and the profile identity preflight (`alias.check`) run on the selected
  checkout; an unresolved or foreign repo is refused. It is a precondition, not a security boundary.
- `@security` is not gated by the vendor-independence rule (only `review`/`verify` need `--against`); the playbook states that.

## Budget and directive

Markdown specs carry exactly one line `conductor-budget: max_cost_usd=<decimal> max_time=<n>s|m|h`; YAML specs the schema-1
`budget:` block. Default ceiling 15 USD / 2 h; flags can only tighten. A declared bound only: `worker-start` has no spend or time
parameter. The trusted directive is **always** appended last (Markdown: a `conductor-heavy-rule: v1` block; YAML: the top-level
list `conductor_heavy_rule`, a reserved key) and the receipt `budget.directive` says `attached`; a spec that merely mentions the
marker does not suppress it. Complex/unhashable YAML keys, duplicate keys, bad YAML are structured refusals (`spec_unreadable`,
`spec_duplicate_key`, `spec_invalid`), never a traceback.

## Inventory, coverage and identity (item 3)

- Reads use the installed **full** envelopes: `worker-list --full` (`workers[].workerState`, `projection.liveness`, `resource`,
  `agentTerminalHandle`; `page{total,hasMore,nextCursor}`; `scope`; `warnings`; `partialHostErrors`) and `worker-show --full`
  (`dispatch`, `worker`, `terminalResource`, `hostScope`). Missing page, remote rows, host errors, foreign warnings, a changed
  total, a count that does not equal `page.total`, a row in the wrong Run, one dispatch under two Runs are all `coverage_unproven` (exit 4).
- A caller bound to a Run gets the explicit per-Run union over every `run-list` Run (including synthetic ones). The bound Run must be
  listed. Gap, stated in every receipt: the CLI offers no all-Run read to a bound caller, so a dispatch attached to no listed Run cannot
  be proven absent.
- Seat identity = local host + terminal handle + process incarnation (resource `endpointIncarnation`, or the full show's
  `processIncarnation`). Follow-ups on one incarnation share a seat; a replacement incarnation on the same handle is another seat.
  No suffix matching. Acknowledgement keys carry the incarnation, so an old ack cannot cover a new process.
- Historical shapes: a group whose only open members are stale follow-ups (no resource, completed, capability revoked, exact same
  handle and incarnation) is reduced **only** if a sibling's full record shows `releaseState: released` and `ownershipState: released`
  for that terminal handle and endpoint incarnation, with a completion time not before the stale member's completion and the
  resource originating in (or owned by) that dispatch, and no contrary-owned member. Anything else, including `release_unknown`, user/
  external ownership and missing timestamps, stays uncertain. There is no bulk acknowledgement, release or closure here.

## Durable intent, scope and recovery (item 2)

The business scope is `profile|role|--item|--run|canonical target|repo|--name`; prose, budget, display name, comment and the
payload hash are not part of it. Before sending, the lease stores the scope, target, role, `original_sha256`, `spec_sha256`, the
launch argv hash, and the exact spec bytes (`$STATE/intents/<lease>.spec`). A second launch of the same scope while the lease is
ambiguous/reserved is `ambiguous_hold` (exit 5), whatever payload field changed.

Classification reads only the structured `worker-start --full --json` envelope: `result.dispatchId`, `result.state`, `effects`,
`residualResources`, `mutation.requestId`, or `error.data.orchestrationRequestId` / `error.data.recovery` (`disposition`,
`dispatchId`). `ready` and `turn_start_unobserved` are accepted (the worker exists; kept reserved until visible or settled).
Only `recovery.disposition == not_sent`/`effectsApplied: false`, or a `failed` result with no dispatch, no created effect and an
empty `residualResources`, free the seat. Rendered text such as "Nothing was sent" is never believed. Everything else, including
timeouts, is `start_outcome_unknown`; the request id and any dispatch id are kept.

`bin/admit reconcile <lease> --resolution started --dispatch D` requires: full `worker-show` for D on the local host, launch
`agent=omp`/`model=@role`, the target worktree, creation not before the lease, `--run` match, D not bound to another lease, the Run's
task spec hashing to the lease's `spec_sha256`, and a completed `request-show` (if the id is known) that does not name another
dispatch. `--resolution not_started` requires Orca's own record: worker-show `failed` with no residual/created effect, or a
completed `request-show` receipt that is `failed` with empty residuals. `absent`/`pending` and a missing row are not proof: the hold
stays. **Unproven limit:** this toolkit does not use `--retry-request` on the first send (a fresh id's pre-send idempotency is not
independently established), so a lost reply with no recorded request id can stay held until an owner supplies proof.

## Lock and leases

**Persisted leases from earlier checkpoints.** Under the admission lock every lease is recognized before use. A lease written by 34ad293/50d5be4
(`target.canonical`) is brought to the current shape from its own recorded facts (checkout realpath, unit, scope-v3 hash); the earlier hash is kept
as `legacy.scope_v2`, and holder, request id, intent file, receipts and every other field are kept. A lease whose identity cannot be derived (c6779d4 and
older wrote no target, or a partial/foreign record) gets `unresolved{why}` and holds every launch it could affect (same profile and an existing
checkout, the same spec, or the same/unknown item) with `unresolved_hold` (exit 5); another profile's, or a disjoint new worktree for another item, proceeds.
No lease is deleted, nothing is acknowledged in bulk, and `reconcile --resolution started` is refused for an unresolved lease (only `not_started` with
Orca's own failed-without-effects proof clears it). Checkout identity is compared as directories (real path, then `samefile`), so a roster workspace
`<repository id>::<path>` spelled through a symlink or trailing slash occupies the same checkout; the repository id stays on the seat and in the refusal.

`$STATE/admission.lock` (flock) is held from inventory to the recorded start outcome. `leases.json`: `reserved` → `started` or
`ambiguous`. A started lease holds its seat until the dispatch is visible. A live worker in the same `path:` worktree and role
blocks a second.

## Heavy phases, process ownership and measured pressure (no count)

`bin/preflight heavy --owner who [--task id] [--wait s] [--max-run s] [--route provider] -- cmd` runs the command **now** and owns the
process tree it started. There is no slot, queue or count.

**Process ownership.** The wrapper polls the process table every 0.25 s and records, as (pid, start time), every descendant of the
payload and every process carrying its per-run `CONDUCTOR_HEAVY_TOKEN`, including ordinary helpers in their own session or process
group (`run_boxed`-style). A cancellation (INT/TERM/HUP) or `--max-run` (default and ceiling 4 h) is forwarded as TERM to those
verified identities only, then KILL after 20 s; a helper recorded after the stop began is stopped too. It never signals a process group,
the wrapper itself, its ancestors (the caller's shell/terminal), init, or any pid whose start time no longer matches. After the payload
exits normally or with an error, leftover recorded helpers are stopped before completion is reported. The final `payload_exit` receipt
carries `tree{recorded_pids, cause: cancel|timeout|leftover_helpers|null, killed, events[{signal, pids, t}]}`. If a recorded process is
not provably gone after the drain window the wrapper exits 70 `termination_unverified` with the pids; it never reports completion over a
live owned helper. The wait itself is bounded: if the process table cannot be read for KILL_AFTER_S (20 s) in a row the wrapper stops its
direct child (the one process it holds by handle; nothing else, since ownership of any other pid is unproven), and once that child is
reaped, or a stop has run KILL_AFTER_S + DRAIN_S without proof, it exits 70 `termination_unverified` even if it recorded nothing:
`tree.observation` is `ok | process_table_unreadable | drain_expired` and `tree.waited_s` is the measured wait. Not covered: work started without the wrapper, detached/manual jobs, a helper that scrubs its environment *and*
detaches between two polls, Orca setup hooks.

**Pressure signals.** Every signal reports a state: `observed` | `unobserved` (source answered, no sample in window) | `stale` (newest
record older than 900 s) | `unreadable` (cannot be read/parsed) | `future` (records dated after now + 5 s were ignored and counted). Only
`observed` evidence gates; a missing, stale, unreadable or future-dated source never gates and never counts as a healthy observation.
Freshness belongs to the route being attempted: the stats state is the newest record of THAT provider (`route_newest_age_s`; the source's
newest record of any provider is reported only as `source_newest_age_s`), and a note counts only inside its own window (a retry-after until
its end, resource-error 300 s, latency 600 s), else the notes state is `stale`. `errors` and `latency` carry their own state and counts.
Sources, read-only: host memory/swap (`memory_pressure -Q`, `sysctl vm.swapusage`), paging I/O (`vm_stat` Pageouts+Swapouts; every reading is
stamped with a monotonic clock as it returns and rates and the reported window use those stamps, never the requested sleeps; gated only when
**every** measured interval is >= 2000 pages/s, not one burst; an interval under 0.05 s is `unmeasurable`), open-file table (`kern.num_files / kern.maxfiles` >= 90 %), work-directory free
space (`statvfs`, < 2 %), and disk MB/s from `iostat` as a reported number only. **Not measured:** disk queue depth and service latency
(macOS tools do not expose them), CPU, per-process memory. Provider route: the OMP stats database (`~/.omp/stats.db`, opened `mode=ro`,
override `OMP_STATS_DB`): a `429 ... retry-after-ms=N` message binds that provider until its own end time; >= 3 counted error rows in
300 s (counted = provider pressure 429/529/overloaded/quota, resource ENOSPC/ENOMEM/EMFILE/out of memory, transient 5xx/timeout/connection
loss; an ordinary 4xx such as `400 unsupported parameter`, and unclassified text, are reported under `errors.by_class` and never gate) or p95 TTFT >= 120 s over >= 20 rows in 600 s gate it; plus explicit `bin/preflight note --route R --kind retry-after|resource-error|latency`
facts. Thresholds are defaults, uncalibrated, and never count workers.

**Where each signal applies.** Launch: `bin/dispatch` gates exactly the access provider of the role's primary target (the route that will be
attempted). Fallback targets are proven eligible (authorization) but a pressured fallback does not block a clear primary; the receipt lists
them under `pressure.fallback_routes_not_gated`. OMP exposes no per-attempt hook, so a fallback hop taken inside the session is not gated
by this toolkit (stated limit). Heavy phases: host resources always; `--route R` adds that provider's signals for a phase that calls it.

## Counts, unknown records and coverage

With both caps `0` the roster is not needed for counting. A **new** worktree launch proceeds even if the roster read is unproven
(receipt `coverage.scope: unavailable`); launching into an **existing** worktree still needs the roster for scoped writer exclusion
and fails with `coverage_unproven`. Historical unknown records (`release_unknown`, retained, unverifiable) never hold a launch by
count (`unknown_records.holds_launch_by_count: false`); they stay in `bin/admit inventory` as unknown, are never acknowledged or closed
here, and an unknown-receipt start of the same business scope still holds (`ambiguous_hold`). With a positive cap they count as before.
`bin/admit transition-ack` and every manual reservation are removed; nothing reads `transition.json`.

## Existing tasks, setup and status

`--task`, `--terminal`, `--retry-of`, setup `run|inherit` are refused as `shape_unsupported` (exit 2): they bypass the lock or
re-run hooks outside the measured gate. A new spec is a new task, not a restart; where continuity is required, dispatch refuses and the owner decides.
Status distinction: exit 2 refused (policy/shape), 3 positive-cap capacity / duplicate scope / route pressure, 4 coverage or runtime source unproven, 5 ambiguous,
75 lock busy. `--item` links the worker to the *calling bot chat's own open item* per Orca's launch contract; this toolkit cannot
prove the chat owns it.

## Not covered

Manual tabs, legacy/manual launches and out-of-band work are visible only if Orca lists them. Orca `worker-start` cannot be wrapped
for callers who invoke `orca` directly; heavy phases run outside the wrapper are neither counted nor gated. Exit codes: 0 launched, 2 refused, 3 positive-cap capacity/duplicate/route pressure, 4 coverage unproven, 5 ambiguous, 75 admission lock busy.
