> **Current candidate** — [Mandatory local indexing, installation and rollback](upgrade/guide.md) · [Upgrade evidence](upgrade/README.md)
>
> **Historical rehearsal** — [Vietnamese report, the nine dispatch failures, UID and packaging controls](faults/README.md) · [Reproduction](faults/reproduce.md) · [All three configurations](faults/latest/paired.md).
>
> **Earlier rehearsal** — [24 standalone commands, native Claude guard, optional NanoBrain and open acceptance issues](parity/README.md). [Three-way measurements](parity/performance.md).
>
> **Historical rehearsal** — [20 standalone commands, four hybrid commands and the Claude guard boundary](services/README.md). [Approved plan and scoring criteria](PLAN.md).
>
> **Historical rehearsal** — [16 standalone CLI processes, seven compiled installed routes and eight hybrid commands](runtime/README.md). [Migration and approved follow-up plan](PLAN.md).
>
> **Historical runtime evidence** — [12 independent Blood commands and 12 hybrid commands](independent/README.md). [Earlier 24-entrypoint build](vertical/README.md) and the 19-function experiment below are historical.


# Conductor v9 → anomalyco/Blood · isolated migration evidence

**Partial migration, 2027-01-01.** The candidate runs 19 compiled Blood functions behind the existing CLI and Python modules. The shared scope matcher is fully native. Other workflows use selected native logic and retain Python adapters or remain Python. It would be premature to switch a checkout, automation or installation to this build. The existing v9 and health revisions, reference tests, fixtures, and expected outputs are unchanged.

## Boundaries and provenance

* Owner selection from item 502. Base `39f3e3b432c0abaca352bc638798f39101717fdb`. See the [original inventory](../docs/compatibility-baseline.md) for the 24 entrypoints, side effects, ordering, recovery, and original read-only worktree comparison including two missing operational test fixtures. This run used committed fixtures and Git objects in conductor-blood only. No access to other worktrees was needed.
* Read AGENTS.md first. No local Janus declaration, docs/HARNESS.md, docs/EVAL_HARNESS.md, scripts/schema/ or scripts/bin/harness-cli. No project matrix, intake or evidence command was available. The report and machine evidence here record the checks. The session memory lookup returned no matching prior Blood sessions.
* High-risk integration areas include identity, routing, quota, filesystem mutation, irreversible actions and private observations. Acceptance here means exact offline parity for the executed cases, preserved ordering, no direct external actions, and explicit timing distributions. Deployment readiness, a successful worker start, real routing and real provider state remain unverified.
* Used the [official v0.0.29 release](https://github.com/anomalyco/blood/releases/tag/v0.0.29), the [project guide](https://github.com/anomalyco/blood/blob/v0.0.29/docs/guide/README.md), and the compiler's bundled `guide ffi`, `guide language` and `guide std`. The toolchain identifies as `blood 0.0.29 (#c8e66b85, store vintage #0a10e4f8)`. [Upstream](https://github.com/anomalyco/blood/tree/v0.0.29) describes a pre-alpha compiler with breaking changes expected.
* Pin in [build.py](build.py) for [macOS arm64](https://github.com/anomalyco/blood/releases/download/v0.0.29/blood-0.0.29-macos-arm64.tar.gz), SHA-256 `f9d08c66232ecf20ac9b57653e9556fd1f21e956e72cae2ba7cf829e303e7e86`. The download and cached file are digest checked. Builds use an isolated HOME, temp directory, module cache and offline compiler. No global installation, hooks, config, secrets or policy changes.
* Local machine was Darwin 27.2.0 arm64, Apple M5 Pro, 15 logical CPUs, 64 GiB RAM, CPython 3.12.0, PyYAML 6.0.5 and Apple clang 21.0.0. Reproduce on this host with Python 3.12 and headers. The extension uses the CPython 3.11 limited API. Other platforms, Python versions and compiler versions are unverified.
* Frozen SHA-256 values for [baseline.json](../tests/compatibility/baseline.json) and [expected.json](../tests/compatibility/expected.json) are `0874738b8cb98cd7e1cbed9f077ca127b7067455115caa0f648739fc9fd99d0f` and `e58e96c5766f3eac0caa2c838cc0bad907a627bdf3f3731f8f062488bfe85714`. The historical timing file is retained separately from the paired comparisons here.

## What executes

[build.py](build.py) checks, tests, lints and compiles [the Blood package](src/package.blood) to a release static library with a generated header. [bridge.c](bridge.c) binds slices and return codes, checks dimensions and alignment, propagates trap failures and retains the GIL. [The Python transport](overlay/_blood.py) batches typed data. There is no Blood subprocess per file, no per-call compiler and no daemon. [adapter.patch](adapter.patch) and the [scope adapter](overlay/scope.py) apply only in a disposable, independent Git clone checked out at the exact base. The clone retains its Git metadata for installer integrity checks. Its local changes and native binary are essential. HEAD alone identifies v9.

The tested clone is `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood/.scratch/candidate-rsl8e756/toolkit`. Its `conductor_orca/_native.abi3.so` is 337088 bytes, SHA-256 `5317c408f65c1f5c180bb134549a0764e714bd68153a93178d6eff877cbdc469`. The arm64 Mach-O bundle exports 19 conductor symbols and links only libSystem according to nm and otool. The compiler is in the sibling `compiler/blood`. These ignored build artifacts can be regenerated.

| Workflows | Compiled behavior | Retained boundaries and verification |
|---|---|---|
| report-check, Claude guard rules | [scope.blood](src/scope.blood) validates relative POSIX paths, rejects whitespace-only and invalid entries, and matches code points including surrogate escapes, `*`, `?`, `**`, `**/`. [decision.blood](src/decision.blood) checks required evidence, status and red/green exits. | Batch reported paths and then sorted missing Git paths. Preserve first duplicate, set iteration, diagnostics, schema-first errors and quality flags. YAML, Git, diff checks and hook I/O remain Python. Existing Git queries for test weakening remain unchanged. 13 CLI fixtures plus report, scope and hook suites. |
| pick, model-route, dispatch | Stable eligible ranking, implement precedence and [dispatch acceptance](src/local.blood) including cross-family refusal, split and escalation order. NaN ranking retains v9 Python sorting. | Role selection, worker limits, policy inputs, model evidence, launch, receipts, handoff and recovery remain Python. Four pick fixtures, routing, dispatch and O2 suites. Only stubs for executors. |
| policy-check, new-profile, alias-guard, install-pre-push | Role/provider refusal flags, profile syntax, SSH and SCP-like host boundaries. | Policy reads, profile writes, Git commands, branch checks and hook installation stay Python. Policy CLI fixture and policy, profile and alias suites. No real push. |
| quota-alert, quota-gate | Alert threshold masks and hard stops with five-hour priority, credential boundaries and override floors. | State, locking, rotation, retry, delivery uncertainty and credential metadata adapters stay Python. Database, process and temporary-file imports deferred until needed. 18 alert and four gate fixtures plus quota and Devin suites. |
| route-decision, reserve-override | Shared downstream routing or hard-limit checks when reached. | Direct ownership, expiry, permissions, evidence, one-use claims and rollback still Python. Covered by dispatch and override suites. No grant issued. |
| ledger-append, ledger-span, jev-ask | Final outcome replay/replacement decision and [OTLP KeyValue framing](src/telemetry.blood) shared by span emitters. | Locking, record schema, fsync, fingerprints, checkpoints, payload metadata, HTTP and judge calls remain Python. Two append fixtures plus ledger, Jev, span and OTLP suites. |
| observer-run, observer-check, observer-scan, session-report | [streams.blood](src/streams.blood) aggregates 512-row chunks preserving route switches and token limits, and finds ordered session idle gaps. | Discovery, last-fragment deduplication, Python float summation, redaction and scan/check I/O remain Python. Observer, report and sync suites. |
| context-pack, report-glue | Score-ordered byte allocation with later small hits retained, and escaped JSON bracket depth preflight. | Scoring, schema, rendering, recall, command execution and audit policy remain Python. Pack, recall and glue suites. |
| conductor-install, install-claude-hooks | Install plan dispositions, ownership conflicts and rehearsal/override/real routing mode. Hooks share scope. | Manifest, path checks, wrappers, atomic changes, integrity, interrupted recovery and hook installer stay Python. Installer and hook suites in temporary clones only. |
| disk-gc | Git porcelain byte parser including arbitrary bytes, rename/copy source, merge and truncation errors. | Inventory, locks, process evidence, classification and removal stay Python. Temporary sweep suites and denial diagnostics below. |
| Auxiliary scripts and health | No direct port of NanoBrain sync, collector config, TTSR rules, operational scripts or the separate health tools. | Synthetic sync and collector tests, downstream scorecard replay. External automation, live OMP rule tests and opt-in Docker collector excluded. |

The scope engine uses iterative dynamic programming with literal-prefix rejection and linear path scratch memory. A wildcard-heavy comparison can still take pattern length × path length work. The timing gain combines batching, import changes and native matching. The results do not isolate compiler performance.

## Reproduce from the isolated root

These commands use only temporary clones and synthetic test state. Keep this checkout at the pinned revision with its original tracked files. Preserve the original compatibility directory alongside blood/. Only build.py needs the official download if the pinned archive is absent. The health comparison needs the local health Git object. Never point the test harness at installed wrappers or provide operational configuration.

```sh
export GIT_OPTIONAL_LOCKS=0 PYTHONDONTWRITEBYTECODE=1
test "$(git rev-parse HEAD)" = 39f3e3b432c0abaca352bc638798f39101717fdb
git diff --exit-code HEAD
shasum -a 256 tests/compatibility/{baseline,expected}.json
C=$(python3 -I -B blood/build.py) || exit 1
git -C "$C" diff --check
shasum -a 256 "$C/conductor_orca/_native.abi3.so"
nm -gU "$C/conductor_orca/_native.abi3.so" | grep -c ' _conductor_'
otool -L "$C/conductor_orca/_native.abi3.so"
python3 -I -B tests/compatibility/run.py
python3 -I -B tests/compatibility/run.py --candidate-bin "$C/bin"
python3 -I -B blood/workflows.py "$C"
python3 -I -B blood/differential.py "$C"
python3 -I -B blood/health.py "$C"
set -o pipefail
python3 -I -B -c 'import sys,pathlib;sys.path.insert(0,"tests/compatibility");import surface;surface.ROOT=pathlib.Path(sys.argv[1]);surface.main()' "$C" | diff -u tests/compatibility/usage.txt -
```

The build runs `blood --version`, `blood check`, `blood test`, `blood lint` and `blood build conductor --release --offline --emit staticlib --emit-header "$work/abi.h" -o "$work/libconductor.a"` in the source copy. Actual output included `ok: check`, `ok listed=0 picked=11 executed=11 passed=11 failed=0 skipped=0 refused=0`, `ok: 0 lint findings` and `ok: built conductor`. Clang linked the static library into the extension with `-O2 -Wall -Werror -bundle -undefined dynamic_lookup`. Both diff checks were empty.

**Regression commands.** These use the macOS sandbox and the same five zero-based shards per target. Some individual shards return nonzero as detailed below. The comparator validates every reported count and compares test IDs and outcomes, including skips. It returns success on identical results even when both sides have failures.

```sh
for i in 0 1 2 3 4; do
  python3 -I -B blood/regression.py "$C" "$i/5" > ".scratch/optimized-$i.log" 2>&1 &
done
wait
for i in 0 1 2 3 4; do
  python3 -I -B blood/regression.py . "$i/5" > ".scratch/control-$i.log" 2>&1 &
done
wait
python3 -I -B blood/results.py .scratch/control-*.log -- .scratch/optimized-*.log > .scratch/regressions.json
for target in . "$C"; do
  python3 -I -B blood/regression.py "$target" 0/1 'test_v7_approval_uses|test_v8_cli_real_lsof|test_v8_daily_run_removes|test_n4_launchagent' --fixture-ps
done
python3 -I -B blood/compare.py "$C" --samples 31 > .scratch/timings.json
python3 -I -B blood/kernels.py "$C" > .scratch/kernels.json
```

## Evidence and exceptions

* Both builds passed 42/42 frozen black-box cases across seven groups. Exit codes 0, 1, 2, 3 and 5 occurred 21, 5, 10, 4 and 2 times. Cases include malformed schemas, bad globs, missing or contradictory evidence, low/unknown/recovered providers, rejected and uncertain delivery, retry suppression, crash recovery, and ledger replay. The comparison retains stdout, stderr, status, arguments, ordered stub calls, file contents and modes, normalizing temporary roots. All 38 usage synopses matched. CLI help covers parser shape only.
* [Paired CLI replay](workflows.py) matched 39 additional observations. Invalid arguments on all 24 entrypoints produced the same refusals and no state or calls. Fifteen more steps compare unknown alias, missing install target, missing Jev questions, empty span export and checkpoint, malformed model task, dry-run report glue, empty grants, missing and empty session evidence, empty scan, and invalid, planned, applied and duplicate profile creation. The temporary root and policy are disposable. The apply case wrote the same profile and aliases, and the duplicate exited 2 without changing them. These checks compare directly against v9 on each run.
* [Differential tests](differential.py), seed 502, matched 61,383 path/scope pairs including all whitespace code points, malformed paths, decomposed Unicode and surrogate escapes, plus 256 calls across four threads. They also matched 192 report evidence cases, 1,200 each of alert and hard-limit checks, 192 default routes, 1,000 rankings, 32 policy decisions, 24 ledger preconditions, 1,000 each of depth and gap checks, 100 pack renders, 20 aggregate cases up to 8,192 rows, 3,000 binary Git status inputs, 1,000 profile names, 128 routing modes, 192 installer dispositions, 10,000 URLs, 399 dispatch outcomes including printed errors, and 500 complete OTLP payloads. Seven malformed native calls were rejected. These are synthetic comparisons, with no proof over untested inputs.
* [Regression outcomes by module](regressions.json) cover all 46 test modules. 1,555 cases selected per side from 1,564, with 1,550 passing, three failures, one error and one skip per side. Identical test IDs and results. The nine excluded tests issue a push or merge in fixtures, prohibited by AGENTS.md. The opt-in Docker probe was skipped. Two fixture config calls use an explicit disposable `.git/config` path in place of `--local` in the test copy. No tracked source or expectations were rewritten.
* The harness isolates HOME, PATH, Git configuration and temp storage in a disposable clone. It denies access under /Users, ordinary writes outside the temp subtree, Orca execution, outbound network and known live local endpoints, while allowing fixture loopback ports and Unix sockets. No real automation, accounts, worker starts, deployments or sends were exercised. Replaying real OMP rule tests or Docker would require external dependencies outside these controls.
* Both sides fail closed in the same four disk tests. `PermissionError: [Errno 1] Operation not permitted: 'ps'` prevents process observation. Three daily sweep assertions fail and the Unicode launch-agent case errors. The separate rerun replaces only the process listing in disposable copies, retaining real lsof checks on test fixtures. It gave `Ran 4 tests` and `OK` on each. The original four cases remain unresolved in the main totals. The initial unsharded v9 run also matched all 1,555 candidate statuses.
* [Health comparison](health.py) reads the archived scorecard at `8a09b0b7dd936f0db18eaed49a3811cc3d7f5b2f` from Git objects. It runs with `--no-gh --now 2026-11-24T00:00:00Z --since 7d`. Empty input, dispatch, accepted verdict, correction and mixed window observations matched byte-for-byte across v9 and candidate, including ledger receipts, JSONL, stub calls, Vietnamese text and JSON. Bad duration exited 2 on both. Malformed lines were ignored, the earlier window had one row and the current one four, and one synthetic Jev vote matched. **Existing downstream issue** — a send-back replacing line 2 leaves one acceptance and changes first-pass acceptance from 1.0 to 0.5. Health counts both verdict rows. Resolve intended correction semantics separately before changing the ledger or consumers. There is no v9 scorecard entrypoint.

## End-to-end results

[Raw CLI pairs](timings.json) use 31 measured runs per side per path plus two warmups, 434 measured launches and 28 warmups. Each sample starts a new process with the same CPython executable and `-I -B`. Wall time includes interpreter startup, extension load where reached, stub processes, stream capture and exit. Setup and outcome assertions sit outside the timer. Cases rotate and v9/candidate order alternates. All observations were rechecked against the frozen outputs. The stress cases share the exact same 512 paths, with one recursive pattern for wide and 64 for many. Stubbed I/O excludes real provider latency.

Nearest-rank percentiles in milliseconds. Negative median deltas mean less elapsed time.

| Path | v9 p50 | Candidate p50 | Δ p50 | v9 p90 | Candidate p90 | v9 p95 | Candidate p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| alert-stub | 61.631 | 61.541 | -0.15% | 64.448 | 65.798 | 65.670 | 66.468 |
| alert-file | 41.952 | 40.199 | -4.18% | 44.352 | 41.819 | 45.750 | 42.670 |
| gate-preview | 52.191 | 41.562 | -20.37% | 52.900 | 42.193 | 53.947 | 42.773 |
| pick | 99.650 | 99.732 | +0.08% | 100.085 | 100.424 | 100.215 | 105.196 |
| report | 33.851 | 32.854 | -2.95% | 34.561 | 33.292 | 35.210 | 33.388 |
| report-wide | 35.409 | 33.201 | -6.24% | 37.416 | 35.277 | 38.765 | 35.415 |
| report-many | 86.928 | 33.921 | -60.98% | 88.499 | 35.888 | 89.112 | 37.149 |

## In-process diagnostics

[Raw function pairs](kernels.json) include conversion and Python adapter costs. Each row uses 31 measured pairs after two warmups. Workloads are 512 paths × 64 patterns, 8,192 timestamps, 8,192 synthetic usage rows, 3,072 status paths, 256 integer attributes and 5,000 JSON objects. Inputs and mocks are prepared once, output equality is checked after every pair, and there is no interpreter startup, real disk sweep, network or transcript parsing in these samples.

Nearest-rank percentiles in milliseconds. Negative median deltas mean less elapsed time.

| Path | v9 p50 | Candidate p50 | Δ p50 | v9 p90 | Candidate p90 | v9 p95 | Candidate p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| scope-512x64 | 49.575 | 0.254 | -99.49% | 49.855 | 0.274 | 50.373 | 0.286 |
| session-8192 | 0.194 | 0.063 | -67.50% | 0.227 | 0.064 | 0.234 | 0.066 |
| observer-8192 | 3.429 | 2.548 | -25.69% | 3.454 | 2.566 | 3.460 | 2.573 |
| status-3072 | 0.748 | 0.053 | -92.94% | 0.767 | 0.056 | 0.774 | 0.057 |
| otel-256 | 0.288 | 0.093 | -67.79% | 0.292 | 0.095 | 0.296 | 0.096 |
| depth-5000 | 3.151 | 0.143 | -95.46% | 3.282 | 0.149 | 3.315 | 0.153 |

## Interpretation

The strongest end-to-end result was report-many, down 60.98% at p50 and from 89.112 to 37.149 ms at p95. Dry-run quota-gate lost 20.37% of its median elapsed time after eliminating an unnecessary import. Short commands still spend much of their time starting Python or waiting on synthetic subprocesses. The alert with a stub was nearly flat by median and its p95 rose 0.798 ms. Pick increased 0.082 ms by median and 4.981 ms at p95. The prior 31-pair diagnostic had pick 0.28% faster at the median, so the direction of the small median effect has varied. No pick or stubbed-alert gain is claimed. Check tail behavior with a longer run and controlled stub latency before relying on either. Results are local synthetic observations, with no real service or concurrency guarantee.

The final adapter patch SHA-256 is `427f89ef800fb2923a5ee8be6a150bc175c1babfca75397022ce3befcd22f2e0`. The previous diagnostic build used the same native binary. The final isolated clone differs from it only by the placement of the route-decision import.

### Startup cost and investigation

The first ctypes experiment increased a small report's median by roughly 10% under concurrent test load. I replaced that path with the static library and limited-API binding. A subsequent 31-pair intermediate run still had 1.3%–3.6% higher medians outside the 64-pattern case. Deferring unused Git, database and temporary-file imports reduced startup cost. In the next build, dry-run gate median was still 51.663 → 52.115 ms. A single diagnostic using the same synthetic gate command and CPython `-X importtime` showed 11.329 ms cumulative for reserve_override including route_decision. I moved the route_decision import to the owner verification call, keeping its position before grant use and leaving the owner check in place. Its cumulative reserve_override import in a second diagnostic was 0.958 ms. Diagnostics are illustrative and were run under different load. Only the final paired samples above support comparisons of this candidate with v9.

### Remaining work and rollback

The native library is required by this candidate. Its absence or ABI mismatch can produce import errors and is outside the v9 failure contract. There is no silent runtime substitution. The pin and checks cover one arm64 macOS system only. Language stability, memory under sustained worker loads, telemetry transport, real approvals, notifications, quota credentials, production filesystem races, and dispatch recovery across crashes remain unproven. Host access to process listings is blocked in the regression sandbox and a real collector was outside scope.

A complete port still requires the CLI parsers, schemas, Git and filesystem adapters, locks and durable state, downstream protocols, orchestration state machines, hook scripts and auxiliary integrations. The independent Python and Blood layers must coexist for this build. The next increment should compare the complete report finding stream, including Git rename and test-weakening cases, using an isolated Git fixture before replacing further Python logic. Require parity on ordered outcomes and recovery evidence before moving policy-bearing writes or external actions. Keep health versioned separately.

Rollback here means discarding the generated candidate and continuing to invoke the unchanged v9 toolkit. No installed target, scheduler, state, symlink or deployed binary was changed. Do not run uninstall on operational projects or delete their state. The ignored compiler, cache and generated clone can be discarded after review. Retain the original v9 fixtures and the blood/ source and evidence to reproduce this experiment.
