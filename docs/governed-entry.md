# Governed entry: `bin/dispatch`, `bin/admit`, `bin/preflight heavy`

Scope: the parent-only lane where Nho and Nick start OMP workers through Orca. Per-provider count cap is retired by
`max_workers_per_provider: 0` (exact integer zero; `false`, `0.0`, `null`, `"0"` are refused). The host total of 8 stays.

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
3. Require `transition.json`, policy-check pass, **the effective OMP settings at the launch target**, the identity preflight on the
   selected checkout, then take the host admission lock.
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

`$STATE/admission.lock` (flock) is held from inventory to the recorded start outcome. `leases.json`: `reserved` → `started` or
`ambiguous`. A started lease holds its seat until the dispatch is visible. A live worker in the same `path:` worktree and role
blocks a second.

## Heavy slots (item 4)

`bin/preflight heavy --owner who [--task id] [--wait s] [--max-run s] -- cmd` holds one of 2 flock slots in the canonical `$STATE/heavy`.
The wrapper polls the process table, records every payload descendant and every process carrying its per-run token as
(pid, start time), and does not exit until all are gone: after the payload exits it stops leftovers (TERM, then KILL after 20 s),
on TERM/INT/HUP it forwards to the recorded tree, and `--max-run` (default and ceiling 4 h) stops a runaway. This covers helpers
that start their own session/group (e.g. `run_boxed`). If gone-ness cannot be proven (ps unreadable, a process survives KILL), the
wrapper exits 70 `termination_unverified` and writes a hold file: the slot stays held until those identities are gone. Signals go
only to recorded identities that verify; no host-wide signal, no name-based kill. Out of scope: detached/manual/unwrapped jobs, a
helper that scrubs its environment and detaches between two polls, setup hooks, other users.

Receipts end with `CONDUCTOR_HEAVY {json}`: `admitted`, then `payload_exit` (command status; payload 75 is a payload failure),
`termination_unverified` (70), `at_heavy_capacity` (75), `tool_error` (126/127), `transition_unacknowledged` (2).

## Transition

`bin/admit transition-ack --owner O --reason R --unwrapped-heavy drained` is the only form: it requires no held heavy slot, no
unacknowledged uncertain seat and no open lease. `reserved:<label>` (a PID-watcher "reservation") is refused: it cannot prove a job's
lifetime. An existing unwrapped job such as #28 must finish; this toolkit never touches it.

## Existing tasks, setup and status

`--task`, `--terminal`, `--retry-of`, setup `run|inherit` are refused as `shape_unsupported` (exit 2): they bypass the lock or
re-run hooks. A new spec is a new task, not a restart; where continuity is required, dispatch refuses and the owner decides.
Status distinction: exit 2 refused (policy/shape), 3 capacity/duplicate scope, 4 coverage or runtime source unproven, 5 ambiguous,
75 lock busy. `--item` links the worker to the *calling bot chat's own open item* per Orca's launch contract; this toolkit cannot
prove the chat owns it.

## Not covered

Manual tabs, legacy/manual launches and out-of-band work are visible only if Orca lists them. Orca `worker-start` cannot be wrapped
for callers who invoke `orca` directly. Exit codes: 0 launched, 2 refused, 3 capacity/duplicate, 4 coverage unproven, 5 ambiguous, 75 busy.
