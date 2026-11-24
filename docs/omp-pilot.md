# Scoped OMP parent + read-only children pilot (item 24)

Default stays **0 sub-sessions**. The only positive path is `bin/omp-pilot run`: one writing OMP parent per worktree and
task, up to 6 explicitly assigned read-only children (the owner-approved per-parent concurrency maximum), one nesting level, every member pinned to a role's approved model,
all admitted atomically through a shared SQLite store. Anything the installed OMP 19.1.0 cannot bound is listed under
[Missing authority](#missing-authority); those paths are off, not approximated. Six children and optional count caps widen
what may be admitted; nothing here measures or claims a throughput gain.

## Components

| Piece | Role |
|---|---|
| `conductor_orca/omp_slots.py` | Plan validation, SQLite reservation/settlement store, read-only Orca/conductor observers. |
| `conductor_orca/omp_pilot.py` + `bin/omp-pilot` | Writes the runtime (overlay, agents, guard policy), reserves, launches **one** native `omp -p`, settles on evidence. |
| `ops/omp-pilot/pilot-guard.ts` | Only extension loaded (`--no-extensions -e`). `before_subagent_spawn` + `tool_call` policy; fails closed with no policy. |
| `ops/omp-pilot/exercise.py`, `mock_provider.py`, `mock_mcp.py` | Offline reproduction against real `omp` 19.1.0, a synthetic Git repo and a local mock model server. |
| `conductor_orca/picker.py` | `pick` now enumerates every Run and page, counts live-but-retained workers, adds open leases, fails closed on incomplete data. |

No new model harness: spawning, agent definitions, `tasks[]` parameters, model resolution, request budgets and the cost cap
are OMP's own.

## Plan (`ops/omp-pilot/plan.example.json`)

Validated against the policy, the profile and `omp` `modelRoles` (`bin/omp-pilot check-plan`):

- parent role is `implement`; child roles are `verify` or `research` only (never `implement`, `chore`, `review`: no final
  review role); each selector must equal **the first selector of that role's `modelRoles` entry** (so an alias pinned to
  one approved model, no comma chains, no `@role`, no fallbacks); provider must be allowed by the profile and role;
- 0..6 children (7 is refused before anything is reserved or launched), unique ids, one agent name per pinned selector, 1-8 relative scope paths each, no `..`;
- `parent_tools` is a subset of `read grep glob write task` (no `bash`, `eval`, `edit`, `launch`, `web_search`, `fetch`);
  `task` appears if and only if there are children, so the zero-child default has no spawn tool and `maxRecursionDepth: 0`;
- budget: finite `max_cost_usd <= 10`, `overshoot_usd`, `max_requests_per_child <= 100`, `max_runtime_ms_per_child`,
  `max_parent_time_s`; `host` must be `local` (remote Orca servers are not enumerated, so they cannot be admitted).

## Native controls actually proven on 19.1.0 (offline, `tests/test_omp_pilot.py::NativeOmpEnforcementTest`)

| Boundary | Mechanism | Evidence |
|---|---|---|
| Model per child | Agent frontmatter `model: <exact pin>`; `task.perCallModel: off`; `agentModelOverrides: {}`; `retry.modelFallback/usageAwareFallback/rateLimitWalksChain: false`; `contextPromotion: false`; guard compares `before_subagent_spawn.patterns` to the pin | `resolvedModelIdentity`, `resolvedModelIsFallback` per child in the stream; wrong pin -> spawn blocked |
| Tooling | Child agent `tools: [read, grep, glob]`; guard `tool_call` allow-list + path scope (realpath, no URLs/`..`/`.git`/`.omp`/globs outside scope) | bash, write, nested `task`, `report_issue`, ambient MCP tool, `https://` read, out-of-scope read, symlink escape all denied; a canary file and a MCP call log stay empty |
| Nesting / count | `maxRecursionDepth: 1` (0 with no children), `maxConcurrency = children` (so at most 6), guard `max_children = children`, unique assigned `name` per child | unassigned or repeated spawn name denied |
| No speculative launch | `task.speculativeLaunch: false` (speculative runs skip extension `tool_call`; this is why it stays off), `autoParallel: off`, `crossInstance: false`, `async.enabled: false`, `eval.py/js: false`, `prewalk/advisor` off | overlay in each preserved report |
| Request budget (per child) | `task.agentSoftRequestBudget[<agent>]` | forced stop observed at roughly 2.4x budget in the mock (15 requests for a budget of 6), i.e. a **soft** limit |
| Wall clock (per child) | `task.maxRuntimeMs` | native |
| Cost (process tree) | `--max-cost` (catalog price x tokens; subagents included) | requests in flight finish past the cap; unpriced models are refused at preflight |
| Parent | `--tools` allow-list + guard `parent_tools`; `--max-time` | parent `bash`/`edit` denied |

Real worker evidence is preserved with SHA-256 manifests in `docs/examples/omp-pilot/` (synthetic repo, no credentials).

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
- external occupancy = every Orca worker over **all Runs and all pages** (`worker-list` without `--run`, cursor-paged, total
  cross-checked) + `conductor.py status` running rows; a live worker with a *retained* terminal still occupies; a live idle
  worker is reported, not counted; a null/alias model is resolved through `modelRoles` or must be given explicitly with
  `--corroborate <dispatch>=<provider/model>`;
- identity is counted once: a dispatch that is both a lease and an observed worker (or the incoming parent itself) is one
  slot; if the observed provider contradicts the lease the reservation fails closed;
- unknown/unverifiable/unscoped/truncated Orca data, queued conductor tasks, unresolved heavy count (when `heavy: true`
  and no `--external-heavy`), no budget pool, or an unavailable lock -> `OccupancyUnknown`/`LockUnavailable`; nothing is
  reserved and existing reservations are untouched;
- budget: the pool bounds concurrently committed worst case `max_cost_usd + overshoot_usd` per cohort; settlement records
  the charged spend (actual if fully observable, else the worst case).

**Shared lock authority:** only callers that import `omp_slots` and use the same DB file (`bin/omp-pilot`; `bin/pick` reads the
leases but does not reserve). **Outside its authority:** a direct `omp`/`orca`/`conductor.py` launch that never calls
`reserve` is only *observed* afterwards by the next reservation; the store therefore is **not** a hard runtime-wide cap.
`conductor.py`'s own file semaphore (`~/.conductor/running`) is a separate lock that this code reads but does not share.

## Release rules

`settle` releases every covered member only when all hold, otherwise the reservation becomes `reconcile` and stays counted:

1. the bound producer `(pid, start-time)` is provably gone (`ps` failure = undetermined = keep);
2. a numeric producer exit for that pid, a guard `spawn_allowed` record for every child that ran, a terminal result row per
   spawned child with the pinned `resolvedModelIdentity`, pinned agent and `fallback == false`, and the parent ran the pinned
   model only; a result row without a spawn record, an unplanned child, or a repeated child blocks release;
3. a missing child row is tolerated only for a non-zero producer exit **and** an empty process group (error/cancel/kill).

A wall-clock timeout always keeps the lease. Launch failure (`Popen` raising) releases through a one-shot token held only by the
reserving caller and only while no producer was bound. `settle` is idempotent; spend is never overwritten by a replay.

## Budget semantics

- Token / time / money are separate: tokens and requests are *accounted* from the stream; time is bounded by `maxRuntimeMs`
  and `--max-time`; money is bounded per process tree by `--max-cost` against **catalog prices** (not a bill) and reserved
  in the store as worst case.
- `--max-cost` stops new requests only; in-flight requests may overshoot, recorded as `overshoot` on settlement.
- The soft request budget is advisory-then-force-stop and observed to overshoot; it is not a hard request cap.
- A prompt budget or retry count is never treated as shared cost authority.

## Missing authority (explicit)

1. **No cross-process hard dollar cap**: `--max-cost` is per `omp` process tree; the pool is cooperative.
2. **No hard runtime-wide slot cap**: unmanaged launches (any `omp`, Orca dispatch or `conductor.py run` that skips `reserve`).
3. **Soft request budget** can overshoot (observed ~2.4x here); no native per-child token cap.
4. **MCP/extension tools** are advertised to every child under 19.1 (tool list is additive); they are blocked by the guard's
   `tool_call` allow-list, not removed. Unproven for tool paths that do not emit `tool_call` (provider-native `computer`, eval
   host bridges, which are disabled in the overlay).
5. **Paths**: scope is checked on tool arguments (realpath at call time); a child still reads files it can reach by symlink created
   after the check (TOCTOU) and the fixture must not contain untrusted symlinks pointing out of scope.
6. Orca/conductor input formats are those of Orca as installed on 2026-11-24 and conductor `status --json`; any change
   fails closed only if it breaks the parsed shape.
7. The guard policy depends on `before_subagent_spawn`/`tool_call` firing in the parent for every spawn; speculative launch
   (which bypasses them) is therefore forced off and tested as such only by configuration, not by an A/B run.

If any of these is unacceptable for a given run, keep `children: []`.

## Reproduce (offline, no paid model)

```sh
python3 -I -m unittest discover -s tests -t .             # full suite (real-omp tests skip if omp 19.1.0 is absent)
python3 ops/omp-pilot/exercise.py ok                      # parent + 2 children settle
python3 ops/omp-pilot/exercise.py violations --keep       # every escape attempt denied; lease released
python3 ops/omp-pilot/exercise.py budget                  # child force-stopped by native request budget
bin/omp-pilot check-plan ops/omp-pilot/plan.example.json  # validates against live policy + live omp modelRoles
```

## Paid proof: design for the coordinated launch (not run)

`bin/omp-pilot run plan.json --pool-usd N --prompt-file p.md --run-dir D [--corroborate <ctx_...>=<provider/model>]` with
`parent_dispatch` set to the enclosing Orca dispatch so the already-running parent worker is counted once. Fill
`worktree` with the synthetic repo. The coordinator supplies the pool (pilot ceiling `max_cost_usd` is capped at 10).
Models are the live pins: parent `devin/claude-sonnet-5-5:high` (`implement`), children
`openai-codex/gpt-6.1-sol:high` (`verify`). A first dry gate is `bin/omp-pilot reserve ...` followed by
`bin/omp-pilot status`.

### Single-vs-hybrid matched experiment

Same base commit, same acceptance tests written before either run, same synthetic repo, same prompt; only the mode differs.

| | single | hybrid |
|---|---|---|
| plan | `children: []` | 2 read-only children, same prompt plus delegation roster |
| captured per mode (parent, child C1, child C2 separately) | input, cache read, cache write, output tokens; request count | same |
| elapsed | wall seconds to the independently run acceptance suite passing | same |
| repair rounds | count of parent re-runs after a failed acceptance check | same |
| money | `report.json` `evidence.accounting.usd_api_equivalent` (catalog price; `null` when any message lacks cost) | same |

Missing data is recorded as `missing`, never estimated: Devin-routed requests expose `usage.cost` in the stream but a cache
write price of `0` for some providers; if any message lacks usage, `actual_usd` is `null` and the store charges the
worst case. One matched pair is an observation, not evidence of savings; repeat with fresh dispatches before any claim.
