# Scoped OMP parent + children pilot on one shared worktree (item 24)

Default stays **0 sub-sessions**. The only positive path is `bin/omp-pilot run`: one writing OMP parent per worktree and task,
up to 6 explicitly assigned children (read-only readers, or implementers with disjoint write paths) on the task's single shared
worktree (the owner-approved per-parent concurrency maximum), one nesting level, every member pinned to a role's approved model,
all admitted atomically through a shared SQLite store. Anything the installed OMP 19.1.0 cannot bound is listed under
[Missing authority](#missing-authority); those paths are off, not approximated. Six children and optional count caps widen
what may be admitted; nothing here measures or claims a throughput gain. **`bin/omp-pilot run` cannot start a paid run**: it
passes no loopback fixture, so it stops at `PaidBlocked` before reserving anything.

## Components

| Piece | Role |
|---|---|
| `conductor_orca/omp_slots.py` | Plan validation, SQLite reservation/settlement store, read-only Orca/conductor observers, inventory diagnostic. |
| `conductor_orca/omp_pilot.py` + `bin/omp-pilot` | Writes the runtime (overlay, agents, guard policy), reserves, launches **one** native `omp -p`, settles on evidence; `run_phases` schedules sequential phases. |
| `ops/omp-pilot/pilot-guard.ts` | Only extension loaded (`--no-extensions -e`). `before_subagent_spawn` + `tool_call` policy; fails closed with no policy. |
| `ops/omp-pilot/exercise.py`, `mock_provider.py`, `mock_mcp.py` | Offline reproduction against real `omp` 19.1.0, a synthetic Git repo and a local mock model server that logs every request it receives. |
| `conductor_orca/picker.py` | `pick` enumerates every Run and page, counts every live terminal (including owner-kept retained seats whose dispatch settled), adds open leases, and fails closed (no pick) on any row it cannot attribute. |

No new model harness: spawning, agent definitions, `tasks[]` parameters, model resolution, request budgets and the cost cap
are OMP's own.

## Plan (`ops/omp-pilot/plan.example.json`)

Validated against the policy, the profile and `omp` `modelRoles` (`bin/omp-pilot check-plan`):

- parent role is `implement`; a read-only child's role is `verify` or `research`, a child with a `write` list is an `implement`
  writer (never `chore`/`review`: no final review role); each selector must equal **the first selector of that role's
  `modelRoles` entry** (so an alias pinned to one approved model, no comma chains, no `@role`, no fallbacks); provider must be
  allowed by the profile and role;
- 0..6 children (7 is refused before anything is reserved or launched), unique ids, one agent name per pinned selector, 1-8
  relative scope paths each, no `..`; `write` lists (1-8 relative paths, no `.git`/`.omp`) must be pairwise disjoint **inside one
  plan**;
- `parent_tools` is a subset of `read grep glob write task` (no `bash`, `eval`, `edit`, `launch`, `web_search`, `fetch`);
  `task` appears if and only if there are children, so the zero-child default has no spawn tool and `maxRecursionDepth: 0`;
- budget: finite `max_cost_usd <= 10`, `overshoot_usd`, `max_requests_per_child <= 100`, `max_runtime_ms_per_child`,
  `max_parent_time_s`; `host` must be `local` (remote Orca servers are not enumerated, so they cannot be admitted).

## Native controls actually proven on 19.1.0 (offline, `tests/test_omp_pilot.py::NativeOmpEnforcementTest`)

| Boundary | Mechanism | Evidence |
|---|---|---|
| Model per child | Agent frontmatter `model: <exact pin>`; `task.perCallModel: off`; `agentModelOverrides: {}`; `retry.modelFallback/usageAwareFallback/rateLimitWalksChain: false`; `contextPromotion: false`; guard compares `before_subagent_spawn.patterns` to the pin | `resolvedModelIdentity`, `resolvedModelIsFallback` per child in the stream; wrong pin -> spawn blocked |
| Tooling | Reader child `tools: [read, grep, glob]`, writer child adds `write` only; guard `tool_call` allow-list + path scope (realpath, strict native input shapes, no URLs/`..`/`.git`/`.omp`/globs outside scope) | bash, nested `task`, `report_issue`, ambient MCP tool, `https://` read, out-of-scope read/write, symlink escape all denied; a canary file and a MCP call log stay empty |
| Nesting / count | `maxRecursionDepth: 1` (0 with no children), `maxConcurrency = children` (so at most 6), guard `max_children = children`, unique assigned `name` per child | unassigned or repeated spawn name denied |
| No speculative launch | `task.speculativeLaunch: false` (speculative runs skip extension `tool_call`; this is why it stays off), `autoParallel: off`, `crossInstance: false`, `async.enabled: false`, `eval.py/js: false`, `prewalk/advisor` off | overlay in each preserved report |
| Request budget (per child) | `task.agentSoftRequestBudget[<agent>]` | forced stop observed at roughly 2.4x budget in the mock (15 requests for a budget of 6), i.e. a **soft** limit |
| Wall clock (per child) | `task.maxRuntimeMs` | native |
| Cost (process tree) | `--max-cost` (catalog price x tokens; subagents included) | requests in flight finish past the cap; unpriced models are refused at preflight |
| Parent | `--tools` allow-list + guard `parent_tools`; `--max-time` | parent `bash`/`edit` denied |

Real worker evidence is preserved with SHA-256 manifests in `docs/examples/omp-pilot/` (synthetic repo, no credentials; see its
`README.md` for provenance and how to read the accounting).

## Slot store and who shares the lock

`omp_slots.reserve` runs `BEGIN IMMEDIATE` on one SQLite file (`OMP_SLOTS_DB`, default `~/.conductor/omp-slots.sqlite`) and,
inside that transaction, re-observes the world and admits **all** members (parent + children) or none:

- host total and per **actual access provider** (`devin`, `openai-codex`, ...; never `omp`) count caps plus 2 heavy, from
  `providers.json` `limits`. `max_workers_total` / `max_workers_per_provider` are each optional in effect: an explicit `0`
  disables only that count comparison (positive values compare exactly as before; negative, boolean or non-integer values are
  refused). A zero count cap does not relax budget, attribution, the one-writer-per-worktree rule, conflict checks, the heavy
  cap (`max_heavy_jobs`, default 2), model/provider eligibility, or the fail-closed handling of unverifiable occupancy. Live
  policy stays on its existing positive values until a compatible build is installed and a live exercise is reviewed;
  one open reservation per cohort `(host, task, worktree)`, per parent dispatch and per writer worktree;
- external occupancy = Orca `run-list` (cursor-paged) then an explicit `worker-list --run <id>` (cursor-paged, `scope.source`
  must be `flag`, totals cross-checked) for every Run + `conductor.py status` running rows. Dispatches attached to no Run are not
  enumerable this way;
- **a settled dispatch is not a process exit, and a live terminal is a seat whatever its dispatch or UI activity says.**
  Three facts are tracked independently on every counted row (`seat`, `provider_requests`): the live terminal (liveness
  verdict), the reserved seat (terminal state `retained`/`active`, `retained_reason`) and provider-request activity, which Orca
  does not report (`provider_requests.observed` is `null`; the UI `activity` string is carried as reported and never read as
  telemetry). A row clears occupancy only on independent evidence: an `exited` verdict, or a settled dispatch together with
  Orca's own `released` terminal. Every other live terminal counts under each positive cap, including an owner-kept
  (`retained`, `user_requested`) seat whose dispatch settled and whose activity is `done`/`idle` (`settled_live_seats_counted`
  lists them), and needs a provider identity like any live row. A settled dispatch with unverifiable liveness and a
  retained/active/absent/pending-release terminal is `OccupancyUnknown`. A zero count cap disables only its own comparison;
  `reserve` still reports `occupancy` (occupied, per provider, live terminals, reserved seats) in its result and event;
- **a mutable role alias is never historical identity.** A live worker's provider comes from its exact live `provider/model`, or
  from a corroboration record bound to that dispatch. `modelRoles` is never consulted for an observed worker, for `reserve` or
  for `pick`; an alias or absent model without a bound record makes the whole inventory unknown, so `pick` returns no choice;
- a corroboration (`--corroborate '<json>'`) is exactly `{dispatch, selector, incarnation, source, observed_at_ms}`: it must name
  the row's dispatch, equal the row's own `resource.endpointIncarnation`, carry a non-empty source, a fresh (5 min, no future)
  observation and an exact non-alias selector. Anything missing, stale, for another incarnation or conflicting with an exact live
  model is `OccupancyUnknown`. This code cannot verify that the *source* is independent; it only refuses records that are not
  bound to the row, so the operator owns that judgement;
- the enclosing Orca actor (`parent_dispatch`) and the native producer are **distinct participants counted independently, each
  against its own provider** (an OpenAI-hosted actor launching a Devin-pinned producer is legitimate); the actor must be verified
  in the reserved workspace and host, otherwise `OccupancyUnknown`. Observed identities and dispatches cannot repeat;
- unknown/unverifiable/unscoped/truncated Orca data, queued conductor tasks, unresolved heavy count (when `heavy: true`
  and no `--external-heavy`), no budget pool, a malformed store, or an unavailable lock -> `OccupancyUnknown`/`LockUnavailable`;
  nothing is reserved and existing reservations are untouched;
- budget: the pool bounds concurrently committed worst case `max_cost_usd + overshoot_usd` per cohort; settlement records
  the charged spend (`charged_usd`), which is the reserved worst case unless the settlement carries authoritative billing
  evidence (`actual_usd` is a separate, verified column; this runner never has any: it observes no billing);
- **writer ownership is separate from member/provider/budget settlement.** A `writer_leases` row (unique per host + canonical
  worktree) is claimed atomically with the reservation checks. A standalone `reserve` takes a reservation-owned lease released
  in the transaction that settles (or releases) that reservation; `run_phases` claims one task-owned lease first
  (`claim_writer`, persisting this runner's `{pid,start,pgid}`), reserves each phase under its token, and keeps it through
  every producer phase and the parent's hook between phases. Any other claim, reserve or lease is a `ReservationConflict`
  (same-task phases never conflict with themselves). The lease is released (`release_writer`) only when **no reservation of
  that worktree is open, every recorded helper is provably gone and the runner observed nothing of its hook still running**;
  a timed-out, failed-to-settle or unobservable phase keeps it. The parent hook's return, raise, cancellation or elapsed time
  is never proof its helpers ended (see *Hook contract* below). `omp-pilot release-writer <lease_id>` without the token is the
  **recovery** path and needs proof about the specific owner: its exact pid/start identity is gone (alive, undeterminable or
  unrecorded -> refused), every recorded helper is gone (a group helper: its whole process group is empty; an observed
  survivor: that exact pid/start), and no process started after the claim is still in the runner's process group (an
  unreadable process table -> refused). It never signals anything.

**Read-only diagnostic:** `bin/omp-pilot inventory` reports two separate facts. `visibility` is what the caller's own
`worker-list` scope is (`scope_source` = `flag`/`bound`/`all`; only `bound` is a bound-view proof, an unbound worker reports
`all`). `inventory` is whether the strict explicit all-Run enumeration succeeded (complete counts, or the exact reason it is
unknown). One never stands in for the other; no identity or binding is borrowed or altered. Exit 3 when the inventory is
incomplete.

**Persistence:** every read and write of reservation, lease or occupancy state (`reserve`, `settle`, `record_producer`,
`release_unstarted`, `mark_unsettled`, `claim_writer`, `record_helper`, `release_writer`, `open_members`, `leased_rows`,
`writer_leases`, `status`) runs `check_persisted` first: `validate_reservation` (row columns, plan hash/shape, producer binding
`{pid,start}`, token digest, heavy/worst-case versus the plan, no recorded charge or actual, and **every member row**) plus
`validate_leases`: canonical worktree, sha256 token digest, finite timestamps; a reservation-owned lease belongs to one open
reservation and **agrees with it on host, worktree, task, parent dispatch and token digest** and records no runner or helpers; a
task-owned lease names no reservation, records the claiming runner `{pid,start,pgid}` (none only for a lease migrated from
version 2) and a list of helper records `{pid,start,group}`; and every open reservation has a lease protecting its worktree
under the same task and dispatch. A tampered store raises `OccupancyUnknown`, is never settled, released or recovered, and is
never counted as less occupancy. `status` prints the persistence error instead of an empty list. Store `user_version` 3 adds
the runner/helper columns and `charged_usd`; versions 1 and 2 are upgraded in place in one transaction (each open version-1
reservation gets its reservation-owned lease; a version-2 task lease has no runner identity and so is never recoverable on a
guess) and a store with any other version is refused. A store written by this code is not readable by the previous code (it
refuses the version).

**Shared lock authority:** only callers that import `omp_slots` and use the same DB file (`bin/omp-pilot`; `bin/pick` reads the
leases but does not reserve). **Outside its authority:** a direct `omp`/`orca`/`conductor.py` launch that never calls
`reserve` is only *observed* afterwards by the next reservation; the store therefore is **not** a hard runtime-wide cap.
`conductor.py`'s own file semaphore (`~/.conductor/running`) is a separate lock that this code reads but does not share.

## Release rules

`settle` releases every covered member only when all hold, otherwise the reservation becomes `reconcile` and stays counted:

1. the bound producer `(pid, start-time)` is provably gone (`ps` failure = undetermined = keep);
2. the producer's process group is provably empty (`group_empty is True`; `False` and unobservable/`None` both keep the slot);
3. a numeric producer exit for that pid, a guard `spawn_allowed` record for every child that ran, a terminal result row per
   spawned child with the pinned `resolvedModelIdentity`, pinned agent and `fallback == false`, and the parent ran the pinned
   model only; a result row without a spawn record, an unplanned child, or a repeated child blocks release;
4. a missing child row is tolerated only for a non-zero producer exit **and** an empty process group (error/cancel/kill).

**Cleanup:** after the wait, the runner observes the group. If a member remains (for example a helper that outlived its leader)
it escalates SIGTERM then SIGKILL, then polls to a verified-empty group; the report records `group_cleanup`
(`none|terminated|survived|unverified`). Only the group this runner created is signalled (`pgid == launched pid`, never the
runner's own group), and a group that cannot be observed is **never signalled blindly** and keeps the slot. Tests use disposable
processes the test owns; none signal an existing worker group. Limit: the group evidence is the cooperative caller's; it is not
bound to a group-start identity in SQLite.

A wall-clock timeout always keeps the lease. Launch failure (`Popen` raising) releases through a one-shot token held only by the
reserving caller and only while no producer was bound. `settle` is idempotent; spend is never overwritten by a replay.

## Usage accounting and budget semantics

Three different things are kept apart in `evidence.accounting`:

| Field | Meaning | Is it an actual? |
|---|---|---|
| `stream` | requests/tokens the producer's own `--mode json` stream attributes to a parent message or child result | no: it omits requests the stream never reports |
| `catalog_estimate_usd` | omp catalog price x those stream tokens | no: an estimate, not a bill |
| `whole_tree` | requests the **independent endpoint log** received (fixtures only): requests, tool-less auxiliary, aborted, undelivered, duplicate, unattributed, delivered tokens | tokens of delivered requests only; `unknown` with no endpoint log |

`complete` means the evidence is internally consistent, **never** that spend is known: no missing or invalid cost totals, no
duplicate terminal child rows (kept first, never summed), no aborted/missing children, a valid request count on every child, the
endpoint saw exactly the requests the stream attributes with nothing aborted, undelivered, duplicated or torn, **and**
`token_reconciliation.status` is `matched`. `actual_usd` is **always `null`** in this runner: an actual is a billed amount,
nothing here observes billing, and the catalog estimate plus an endpoint log are not billing evidence, however well they agree.
The reservation is therefore charged at its worst case (see **Charge versus actual** below). `token_reconciliation` compares the
stream's input/output tokens with the endpoint's delivered tokens and is separate from the request-count check: equal request
counts with different tokens are `mismatch` (incomplete); it is `not_comparable` (also incomplete, never `matched`) when requests
are unattributed, any record is aborted, undelivered, duplicated or torn, the stream splits cache read/write tokens that the
endpoint's single `prompt_tokens` does not (the units differ, so no equality is claimed), **or any figure is absent or invalid on
either side**. A token count is valid only as a non-negative integer: a missing, `null`, boolean, fractional, negative, non-finite
or textual `input`/`output`/`cacheRead`/`cacheWrite` (stream) or `prompt_tokens`/`completion_tokens` of a delivered endpoint row is
*unknown*, reported as `null` (never `0`) and named in the reason; an explicit `0` is a real zero and compares as one, so `0` against
a missing figure is `not_comparable` and `0` against `0` is `matched`. Equal request counts without token presence therefore
never reconcile. `unavailable` with no endpoint log. Both token sets and the estimate are always reported side by side
(`stream.tokens`, `token_reconciliation.endpoint_tokens`, `catalog_estimate_usd`); `usd_lower_bound_observed` sums only the valid
stream cost totals and stays a lower bound, never above the charge; `billing` states that no independent billing evidence exists.
Every gap is a named reason in `partial_reasons`; the outer actor and provider billing are always in `excluded_scope` (the whole
*tree* is never the whole *deliverable*). The `ok` fixture is the reproduction: the mock endpoint received more requests than the
stream attributes (the surplus are tool-less auxiliary requests; the count differs between runs), so it is `not_comparable`/
incomplete with `actual_usd` `null`. No prices are invented for auxiliary requests.

**Charge versus actual (store `user_version` 3).** `reservations.charged_usd` is the conservative debit the pool and period
budget use; `reservations.actual_usd` is a *verified billed amount* and is `NULL` unless a settlement carries authoritative
billing evidence: `evidence.billing == {"status": "verified", "source": <non-empty>, "actual_usd": <n>}` **and** an equal
`evidence.actual_usd` (finite, non-negative; an explicit `0` is a real zero). Malformed, unverified or disagreeing billing keeps
the reservation in `reconcile`. A bare `actual_usd` number without that record is an *unverified claim*: it is named in the
`settled` event (`unverified_actual_claim`) but is neither recorded as the actual nor allowed to lower the charge, which stays at
the reserved worst case; a verified actual is charged as billed (above the worst case it is an overshoot). `release_unstarted`
charges `0` and records no actual. `status` and the settlement result report both numbers; a settled row with an invalid charge,
or an actual that is not null and equal to the charge, is a `persistence_error` (exit 3). An unsettled row records neither.
**Migration** from version 1/2: those stores kept the conservative charge in `actual_usd`, because no billing evidence was ever
recorded, so each settled row's `charged_usd` becomes its old `actual_usd` (a missing legacy value is charged at the row's worst
case, never zero), `actual_usd` becomes `NULL`, and unsettled rows have neither; a value that is not a finite non-negative number
refuses the whole migration (rolled back). The mapping runs once, inside the version bump, so a repeat open changes nothing.

- Token / time / money are separate: tokens and requests are *accounted*; time is bounded by `maxRuntimeMs` and `--max-time`;
  money is bounded per process tree by `--max-cost` against **catalog prices** (not a bill) and reserved in the store as worst case.
- `--max-cost` stops new requests only; in-flight requests may overshoot, recorded as `overshoot` on settlement.
- The soft request budget is advisory-then-force-stop and observed to overshoot; it is not a hard request cap.
- A prompt budget or retry count is never treated as shared cost authority.
- A loopback fixture is bound to the launched configuration: `run_pilot` exports its `fixture_agent_dir` as the producer's
  `PI_CODING_AGENT_DIR` (and to `omp models`), so the `models.yml` it checked for loopback `baseUrl`s is the one the producer
  uses. A missing/unreadable/non-loopback `models.yml` stays `PaidBlocked`; paid mode is not removable by passing a fixture.

### Minimum needed before a later, separately authorized real comparison (design only; nothing here runs it)

1. **Eligibility observable per member:** a fresh, timestamped, per-provider quota/entitlement reading from the provider side
   for each exact pin (today `omp usage` is advisory and an unknown quota is still pickable), plus an owner-recorded
   authorization naming the pins and the dollar ceiling.
2. **Attributable usage for every request of the tree:** per-request provider-reported usage correlated to a member, including
   auxiliary, retried and aborted requests. The loopback endpoint log does this for fixtures; for a real provider it needs a
   provider-side ledger or an owner-run metering proxy in front of the provider (not built here). The enclosing outer actor's
   usage must be counted separately; it is outside the producer tree and outside `--max-cost`.
3. **Bounded exposure distinguishing three different caps:** an *estimate* cap (`--max-cost`: per process, catalog price,
   in-flight overshoot), a *time* cap (`--max-time`, `maxRuntimeMs`: bounds duration, not spend) and *attributable usage* (what
   was provably spent). A hard stop outside the process (a proxy that refuses requests after a token/request/dollar limit, or a
   provider-side limit) is the only way to bound spend; until it exists the exposure is not bounded by software.
4. Matched single-vs-hybrid pair on the same base, prompt and prewritten acceptance tests, recorded as below; one pair is an
   observation, not evidence of savings. Eight real chats and any throughput/quality/cost claim are not covered by anything in
   this repository.

## Missing authority (explicit)

1. **No cross-process hard dollar cap**: `--max-cost` is per `omp` process tree; the pool is cooperative.
2. **No hard runtime-wide slot cap**: unmanaged launches (any `omp`, Orca dispatch or `conductor.py run` that skips `reserve`).
3. **Soft request budget** can overshoot (observed ~2.4x here); no native per-child token cap.
4. **MCP/extension tools** are advertised to every child under 19.1 (tool list is additive); they are blocked by the guard's
   `tool_call` allow-list, not removed. Unproven for tool paths that do not emit `tool_call` (provider-native `computer`, eval
   host bridges, which are disabled in the overlay).
5. **Paths (not atomic) and the same-UID limit**: the guard canonicalises and checks each tool argument, then the native tool opens
   the path itself: two syscalls. A same-UID process outside the guard that swaps a path between them is not stopped, and
   nothing here confines a same-UID actor. Mitigations only: strict native input shapes, no alternate-source (`:member`, URL, `~`,
   glob-for-write) forms, ancestor+leaf symlink canonicalisation, refusal of directory reads that hold an escaping link,
   pre-launch refusal of symlinks inside write scopes, and no symlink-creating tool in any session. A real read-only boundary or
   sealed fixture copy is not available in 19.1.0, so untrusted same-UID actors are out of scope and a paid run must not rely on
   this guard alone.
6. Orca/conductor input formats are those of Orca as installed on 2026-11-24 and conductor `status --json`; any change
   fails closed only if it breaks the parsed shape.
7. The guard policy depends on `before_subagent_spawn`/`tool_call` firing in the parent for every spawn; speculative launch
   (which bypasses them) is therefore forced off and tested as such only by configuration, not by an A/B run.
8. **No native overlap handoff and no confined child test runner** (see the next section).

If any of these is unacceptable for a given run, keep `children: []`.

## One task, one worktree: ownership, overlap and tests

One task owns exactly one canonical worktree (`os.path.realpath`; one `one_open_writer` reservation row and one `writer_leases`
row per `(host, worktree)`); children work
directly in it, with no per-child worktree, clone or checkout. Inside one plan, write lists must be pairwise disjoint (plan
validation and guard policy both refuse overlap) and the parent may not write a child's path; guard ownership is fixed for the
producer process lifetime.

**Overlapping ownership across time: parent-scheduled phases.** The installed 19.1.0 exposes no extension event for "child
finished" (a string scan of the binary found `before_subagent_spawn` only, no after/end counterpart), so the guard cannot release
or hand a scope to another child inside one run. The smallest handoff the runner can prove is sequential:
`omp_pilot.run_phases(plans, ..., after_phase=hook)` runs one producer per phase under **one task-level writer lease** claimed
before phase 0 and held through every producer phase *and* the parent's hook (the hook is where the parent itself writes:
integration, Git, acceptance tests), so a foreign reservation or claim on the worktree is refused at every moment of the
sequence, never only at the next phase. Phase N+1 is reserved only after phase N settled (producer exited, group verified empty,
store row `settled`); provider, budget and member settlement stay separate from that ownership. The lease is released when the
sequence ends only if no reservation of the worktree is open, every recorded helper is provably gone and the runner observed
nothing of its hook still running: an unsettled (timed-out, unobservable) phase keeps it, and so does a hook that leaves a
helper behind however it ended (returned true or false, raised, interrupted); a verified cancellation with nothing left does
not. **Settlement is not success:** a phase advances, and the hook runs, only when it settled **and**
`report["execution"]["succeeded"]`: producer exit 0, every planned child spawned with a result that exited 0 with an explicit
`aborted: false`, no error and no fallback, and a parent stream that recorded a model turn, ended with a terminal `agent_end`
and whose **final** turn stopped (`stopReason == "stop"`; exit 0 and an `agent_end` alone are not enough: a `length`, `error`,
`aborted`, unfinished `toolUse`, missing or unknown final reason, or a `length`/`error` turn anywhere before it, is a failure; a
plan with no children has none to check). A settled phase that fails execution is `failed`, later phases are `not_run`, and
`completed` is `false`; a hook that returns false or raises (recorded under `hook`) stops the sequence the same way, including
after the last phase.
Standalone `run_pilot` reports the same `execution` object and `bin/omp-pilot run` exits 5 when settled but unsuccessful. All phases must
share task, canonical worktree, enclosing dispatch and host, total at most 6 children (unique ids), at most
`MAX_PHASES` (4) phases, and a cumulative worst case of at most 10 USD. Native proof:
`NativeSequentialOverlapTest` runs real omp where two writers own the same file in different phases, with a parent Git commit
between phases. This is a Python API only; `bin/omp-pilot run` stays paid-blocked.

**Hook contract and its limit (cooperative, not OS-wide isolation).** The hook runs synchronously in the runner process. Its
return value, an exception, a cancellation (`KeyboardInterrupt`) or elapsed time is never taken as proof that what it started has
finished, so the runner observes its own process tree after every hook, whichever way it ended: a helper started with
`omp_pilot.spawn_helper(argv)` (own session and process group, registered in the persisted lease at once, so recovery can prove its
group empty), any other still-running descendant or new member of the runner's process group since the hook began, or a still-
running thread keeps the lease held and halts the sequence (`helper_grace_s`, default 1 s, bounds how long such a survivor may
finish first); an unreadable process table is also a hold, never a pass. Survivors are persisted under the lease; at the end of
the run they are observed once more and the lease is released only when they are gone. The runner never signals a helper it did not
start via `spawn_helper`. A lease that stays held is released by `omp-pilot release-writer <lease_id>` only once the runner itself
has exited and every recorded helper is gone. **Not covered:** a helper that detaches into another session or process group without
being registered and is not a descendant of the runner (a daemonised double fork) is unobservable here, as is anything outside the
cooperating `omp_slots` callers (a direct `omp`/`git` invocation by another user or tool); a callback that needs such helpers has no
lifecycle this store can establish, so it is outside this contract. Recovery's process-group sweep can also hold a lease because of
an unrelated process that started in the same group after the claim; that fails closed.

**Git, integration and tests stay parent-exclusive.** Child sessions have no command tool, so no child can run Git or tests; the
parent process (the `after_phase` hook, or the caller after settlement) integrates and runs acceptance. **Missing, flagged
separately:** 19.1.0 has no path-confined test-runner tool, and the child command toolbox is deliberately not widened to claim
child-run tests.

## Item 24 send-back R1-R7 (history) and the second send-back

| Req | Behaviour | Proving tests |
|---|---|---|
| R1 | strict native tool shapes, alternate input forms denied, ancestor/leaf symlinks, per-child write scopes, claim-per-file | `test_pilot_guard_paths.py`, `NativeOmpEnforcementTest.test_native_tool_entrypoints_reject_...`, `test_two_children_share_one_worktree_...` |
| R2 | actor and producer distinct and counted independently against their own providers; actor verified in the reserved workspace; topology recorded | `DistinctActorsCountIndependentlyTest`, `CapacityTest.test_enclosing_*` |
| R3 | settled dispatch is not exit; alias is never identity; corroboration bound to dispatch/incarnation/source/freshness; pick refuses unattributable rows | `SettledStatusIsNotProcessExitTest`, `MutableAliasIsNotHistoricalIdentityTest`, `CorroborationBindingTest`, `ObservationRigorTest` |
| R4 | canonical worktree identity; sequential phases for overlapping ownership | `CanonicalIdentityAndPersistenceTest`, `PhaseValidationTest`, `SequentialPhaseRunnerTest`, `NativeSequentialOverlapTest` |
| R5 | stream vs catalog estimate vs endpoint whole-tree; duplicates/aborted/auxiliary named; fixture bound to launched config; paid stays blocked | `UsageAccountingTest`, `NativeWholeTreeAccountingTest`, `RunnerGroupLifecycleTest.test_paid_mode_*` |
| R6 | release only with exact producer exit AND provably empty group; escalate only an observed surviving member of the bound group; every stored member validated | `ReleaseOnlyOnTrustedTerminalEvidenceTest`, `ProcessGroupCleanupTest`, `RunnerGroupLifecycleTest`, `PersistedStateIsValidatedOnEveryReadTest` |
| R7 | `run-list` then explicit `worker-list --run <id>` per Run; read-only `omp-pilot inventory` separates visibility from inventory success | `ObservationRigorTest`, `InventoryDiagnosticTest`, fixtures `fake-orca*`, `test_o2_cli.py` |

### Third send-back (F1-F4)

| Finding | Behaviour | Proving tests (`tests/test_omp_item24_third.py`) |
|---|---|---|
| F1 | a live terminal keeps its seat under every positive cap whatever its dispatch/UI activity; seat, live terminal and provider-request activity are separate fields; identity rules unchanged | `OwnerKeptSeatTest` |
| F2 | one task-level writer lease across producer phases and the parent hook; foreign claims refused from an independent connection before/during/across phases; failed/unknown lifecycle keeps it; v1 store migrates | `TaskWriterLeaseTest`, `WriterLeasePersistenceTest`, `SchemaMigrationTest` |
| F3 | settlement is not success: a phase advances (and the hook runs) only on exit 0, successful planned children and a parent stream that ended; a false/raising hook stops truthfully | `PhaseExecutionTest`, `ExecutionOutcomeUnitTest`, `NativeSequentialOverlapTest` |
| F4 | `actual_usd` is always `null`; endpoint tokens are reconciled against stream tokens only where the units are comparable | `TokenReconciliationTest`, `ConservativeChargeTest`, `ExampleArtifactsTest` |

### Fourth fix round (F2-F4, one additional owner-approved round)

| Finding | Behaviour | Proving tests (`tests/test_omp_item24_fourth.py`) |
|---|---|---|
| F2 | the lease persists the claiming runner `{pid,start,pgid}` and helper records; recovery (`release-writer`, no token) needs that exact runner gone, every recorded helper gone and nothing started after the claim left in the runner's process group, else it refuses; the hook's return/raise/interrupt never releases a lease while a helper is observed alive or the observation is uncertain; lease/reservation agree on task, dispatch and token digest on every mutation and recovery path | `HookLifetimeTest`, `RecoveryProofTest`, `LeaseIdentityIntegrityTest`, `LegacyLeaseStoreTest` |
| F3 | a settled phase succeeds only with positive terminal evidence: the parent's **final** turn `stopReason == "stop"` (not `length`, `error`, `aborted`, unfinished `toolUse`, missing or unknown), only tool-use/stop turns before it, a terminal `agent_end`, and every planned child `exitCode 0` with `aborted == false`, no error and no fallback | `TerminalEvidenceTest`, `NativeTerminalEvidenceTest` (real omp 19.1.0 against loopback stop/length/HTTP 400) |
| F4 | `charged_usd` (conservative debit) and `actual_usd` (verified billing only, else `NULL`) are separate columns, settlement results and `status` fields; legacy stores keep their debit; missing/malformed token evidence is `null`, never `0`, and cannot reconcile | `ChargeVersusActualTest`, `ChargeMigrationTest`, `MissingTokenEvidenceTest`, `EndpointUsageRowsTest`, `PaidGateRegressionTest` |

Intentional contract changes: `omp_pilot.status` rows now carry `charged_usd` and a null `actual_usd` for unbilled rows
(previously the charge was shown as the actual); a bare `actual_usd` in a settlement no longer lowers the charge; stream usage
and cache fields must be present to reconcile; `release-writer` is refused while the claiming runner is alive; a version-2 task
lease is recoverable only by its holder's token.

An offline routing check, `EightIndependentTasksRoutingTest`, reserves eight independent task ids/worktrees/dispatches, settles
them in arbitrary order, and shows each outcome and spend lands only on its own reservation (another task's evidence is refused).
It is a store-level check: it is **not** eight real chats, not a throughput or quality result, and not a single-versus-hybrid
benchmark.

**Verdict for a bounded paid synthetic pilot: NOT offered.** Blockers, exact: (a) installed OMP 19.1.0 has no hard dollar ceiling
(`--max-cost` is a per-tree catalog estimate with in-flight overshoot, and the outer Orca actor is outside it); (b) auxiliary
and aborted requests cannot be attributed for a real provider, so usage stays partial; (c) provider eligibility/quota is not
verified by the runner; (d) the guard is not an atomic same-UID boundary; (e) the inventory has never succeeded from an actually
bound caller on the live installation (an unbound caller reports `scope.source: all`, and any live worker with only a role alias
as its model makes the inventory unknown). `run_pilot` therefore raises `PaidBlocked` unless every provider is a loopback
fixture. Limits that remain: direct `omp`/`orca`/`conductor.py` launches bypass the store and are only observed; dispatches
attached to no Run are not enumerable by explicit-Run listing; no Orca field binds a worker row to a process, so actor and
producer are never merged.

## Reproduce (offline, no paid model)

```sh
python3 -I -B -m unittest discover -s tests -t .          # full suite (real-omp tests skip if omp 19.1.0 is absent)
python3 ops/omp-pilot/exercise.py ok                      # parent + 2 children settle; whole_tree vs stream in the output
python3 ops/omp-pilot/exercise.py violations --keep       # every escape attempt denied; lease released
python3 ops/omp-pilot/exercise.py budget                  # child force-stopped by native request budget
bin/omp-pilot check-plan ops/omp-pilot/plan.example.json  # validates against live policy + live omp modelRoles
bin/omp-pilot inventory                                   # read-only: visibility vs all-Run inventory (needs a reachable Orca)
```

## Paid proof: design for the coordinated launch (not run)

`bin/omp-pilot run plan.json --pool-usd N --prompt-file p.md --run-dir D [--corroborate '<json>']` with `parent_dispatch` set to
the enclosing Orca dispatch; that actor is counted separately from the native producer, each against its own provider. Today this
command stops at `PaidBlocked`. Fill `worktree` with the synthetic repo. The coordinator supplies the pool (pilot ceiling
`max_cost_usd` is capped at 10). Models are the live pins: parent `devin/claude-sonnet-5-5:high` (`implement`), children
`openai-codex/gpt-6.1-sol:high` (`verify`). A first dry gate is `bin/omp-pilot reserve ...` followed by `bin/omp-pilot status`.

### Single-vs-hybrid matched experiment

Same base commit, same acceptance tests written before either run, same synthetic repo, same prompt; only the mode differs.

| | single | hybrid |
|---|---|---|
| plan | `children: []` | 2 read-only children, same prompt plus delegation roster |
| captured per mode (parent, child C1, child C2 separately) | input, cache read, cache write, output tokens; request count | same |
| elapsed | wall seconds to the independently run acceptance suite passing | same |
| repair rounds | count of parent re-runs after a failed acceptance check | same |
| money | `report.json` `evidence.accounting.catalog_estimate_usd` (catalog estimate, `null` when any message lacks cost) and `actual_usd` (always `null` until independent billing evidence exists) | same |

Missing data is recorded as `missing`, never estimated: if any message lacks usage, `catalog_estimate_usd` is `null`; `actual_usd`
is `null` in every fixture run (no independent billing evidence) and the store charges the worst case. Main-only totals and worker-inclusive totals are reported separately (the outer actor is never inside the
producer tree). One matched pair is an observation, not evidence of savings; repeat with fresh dispatches before any claim.
