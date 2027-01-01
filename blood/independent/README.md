# Conductor v9 on Blood — isolated runtime evidence, 2027-01-01

**Partial migration.** Twelve commands ran as standalone Blood executables with Python access denied. Twelve still require embedded CPython. The candidate is local and unsuitable for deployment. The reference remains `39f3e3b432c0abaca352bc638798f39101717fdb`. The tracked tree, v9 expectations and prior reports remain intact. [Original inventory](../../docs/compatibility-baseline.md) covers all workflows. [Previous experiment](../vertical/README.md) records the earlier default snapshot failure.

This is high-risk work because it touches decisions about identity, ledger integrity, quotas and filesystem writes. The acceptance checks compare observations on identical synthetic inputs, enforce offline operation, check runtime dependencies and measure the public commands. No Harness markers, local matrix CLI or project-specific story checks were present. The local memory search returned no matching context. No external automation, account data, live dispatch, system configuration or deployment was used.

## What actually runs

The [source](../standalone/) is a multicall executable with distinct command names and modules for parsing, validation, reports, routing, state and telemetry. It embeds the v9 schemas and reuses the Blood scope, findings and SSH host functions. Blood owns argument handling, JSON, scalar interpretation, schema checks, subprocesses, decisions, error streams, file I/O, locking, snapshots, HTTP and OTLP serialization. [bindings.c](../standalone/bindings.c) exposes Darwin executable identity, PCRE2 and libyaml handle/node operations. PCRE2 and libyaml are static dependencies. No Python embed, imports or fallback in these twelve binaries. [Manifest](manifest.json) records compiler, source, launcher and executable hashes, static dependencies and `otool -L` results. The only dynamic library in each standalone binary was libSystem. No undefined Python symbols were found.

The direct build contains just these executables in `$W/bin` plus routing data under `$W/config`. The integrated build places binaries in `$C/native-bin` and the public wrappers in `$C/bin`. A shell exec preserves public paths. Explicit Python invocations for older runpy users exec the same executable. The installer integrity wrapper and programmatic Python imports still require Python. Build/test scripts use CPython 3.12, PyYAML and the v9 fixture suite.

**Integration caveat.** v9 invokes an external Conductor script via `sys.executable`. Blood executes the configured `CONDUCTOR` command directly. An executable with a usable shebang or a compatible executable service is required. A non-executable .py path diverges, and the external script may itself require Python. The isolated tests use a synthetic executable. Real Conductor, ORCA, OMP, sender and judge integration remains unverified. The public timing fixtures use the existing Python external stubs for both sides. These timings include stub cost and are separate from the interpreter-denied proof.

## Workflow evidence

[Strict runner](../standalone_cases.py) copied the twelve standalone programs into a temporary fixture with a restricted PATH. macOS sandbox-exec denied network, Python executables, framework, module/bytecode paths and home directories. Five negative controls confirmed those denials, including a dummy libpython file. Only fixture directories were writable on mutating paths. Synthetic Git .py files were readable as data and denied execution. The v9 comparator and test controller ran separately. The [public launchers](public.txt) were separately replayed against the entire strict suite with the same denials and without copying the Python package. Their results matched the direct run. All twelve matched for help at 80 and 160 columns and an invalid option. [Detailed observations](isolated.txt) and [related checks](checks.txt) record outcomes.

| Standalone command | Additional runtime needs | Differential coverage |
|---|---|---|
| report-check | Git for worktree validation | 13 frozen observations, 9 malformed JSON diagnostics, 8 UTF-8 failures, 14 real fixture Git cases and index checks. Includes invalid revisions, missing paths, schema precedence, abbreviations, Unicode, newlines, edits, renames, removals, staging, commits and ordered findings. Another test build runs the unchanged patch classifier over 2,000 seeded patches in one isolated process. |
| policy-check | Policy files and config | 12 comparisons including aliases, cutoffs, fallback and malformed inputs. |
| new-profile | Writable policy on apply | Five read-only cases plus apply, duplicate, rollback and retry. |
| alias-guard | Git and aliases | 11 comparisons including authors, remote identity and simulated pre-push stdin. No push. |
| install-pre-push | Git, guard path and hook directory | Three comparisons including mode, quoted guard path, conflict and force. Only the checkout-specific path is normalized. |
| quota-alert | Usage file or OMP, state and external sender | 11 reads, 11 transitions. Send/dedupe/reset exits 1,0,0,0,1. Retry 5,0,1. Ambiguity 5,1. Interrupted 1. Checks the in-flight record before the stub sender runs. |
| pick | Policy, rules, external status, ORCA and OMP | 24 synthetic comparisons including independent providers, capacity, stale/unknown readings and exhaustion. Rehearsal only. |
| ledger-append | Ledger and optional Git provenance | Three reads and 12 transitions including damaged UTF-8 tail, confirmation, duplicate and replacement outcomes. Time and UUID are checked separately. |
| reserve-override | Owner lookup and private override file | 13 observations including pagination, wrong actor, writer refusal, symlink, permissions, create/replace/remove. |
| jev-ask | Executable judge, log and optional loopback collector | Five comparisons including missing file, success, bad JSON, list and recovery. Time normalized. |
| ledger-span | Ledger/results, lock, checkpoint and loopback collector | Four direct cases including empty, bad or irrelevant rows, invalid endpoint and state. Blood tests check wire bytes, loopback restrictions and status codes. Transport fixture described below. |
| observer-scan | Session metadata, journal and ledger | Ten cases for duplicate UUIDs, latest mtime, UTC microseconds, hidden owners, ambiguous placements, explicit roots, invalid inputs, symlinks, stale/future timestamps, journal and ledger exclusions. Transcript content reads denied. |

All of the following still link CPython 3.12 and consume the earlier adapters. Their CLI and regression observations are mixed-runtime coverage. The port remains unfinished for these workflows.

| Command | Remaining Python responsibilities |
|---|---|
| quota-gate | Provider probes, quota state, pacing, credential selection, routing and outbox |
| model-route | Policy and model choice, judge calls and output |
| report-glue | Grouping, state, judge and report orchestration |
| context-pack | Recall, prompts, judging, rendering and file lifecycle |
| observer-run | Launch, run observation and persistence |
| observer-check | Ledger and evidence verification |
| dispatch | Preflight, quota, identity, launch, recovery, results and ledger |
| route-decision | Rule evaluation, evidence, state and routing decisions |
| conductor-install | Detection, plan, manifest integrity, install, verify and recovery |
| install-claude-hooks | Settings and hook management |
| session-report | Inventory, filtering and session aggregation |
| disk-gc | Observation, safety decisions, staging, sweep and recovery |

### State, compatibility and recovery

[Export fault injection](../export_cases.py) compiled a disposable copy with only the transport replaced by a file capture, a fixed clock and an injected checkpoint denial. The v9 test process used equivalent mocks. The fixture starts from corrupt state. All 23 offers were rejected, then 20 were accepted before a simulated checkpoint failure returned 2 with 20 unsaved. Retrying accepted all 23, and a subsequent invocation skipped all 23. The 66 ordered protobuf bodies, IDs, drop messages, checkpoint bytes and modes matched. This is evidence of at-least-once replay. It does not exercise a collector, socket timeouts or a real failed rename.

Both public and direct commands matched the 42 frozen observations in seven groups. Explicit Python compatibility, public and direct invocation each matched 48 workflow observations, including 24 invalid invocations, plus 11 ledger transitions. Both public and direct installer paths matched nine recovery and wrapper observations. Help/error probes covered 38 help variants and 24 errors. Relocation checks covered direct, symlink and runpy behavior on 24 names. These totals overlap. The 113 injected failures across 12 paths, seven Git codec checks and function-level differential counts in checks.txt cover the legacy adapter. Only the dedicated isolated tests and corresponding standalone command executions establish standalone behavior.

The health executable was read from Git object `8a09b0b7dd936f0db18eaed49a3811cc3d7f5b2f` into a private fixture. No other worktree was accessed. The fixed seven-day window ended at 2026-11-24T00:00:00Z with GitHub disabled. No denominator for missing/launch-only ledgers, 1.0 after acceptance, 0.5 after a send-back replacement and 0.333 after mixing in the next row. Jev agreement remained 1/1. Invalid duration returned 2. The existing first-pass definition is preserved, including how it counts historical events.

### Regression suite

[Paired regression details](regressions.json) show **1,555 selected tests across 46 modules per side with zero ID or status differences**. Each side had 1,550 passes, one Docker skip, three failures and one error. The four nonpassing disk-GC cases exercise process observation denied inside the sandbox. They all passed separately on each side using the `--fixture-ps` control with real lsof on synthetic files. That control does not replace the original results. Nine test methods that perform fixture pushes or merges were excluded as required. The cloned hook fixture names its own .git/config explicitly in place of --local. No original assertion was edited. Module-level imports in this suite still test the hybrid services. Standalone parity is limited to the separate comparisons above.

## Startup-inclusive measurements

Elapsed milliseconds from invoking each public executable to process completion, including its launcher and synthetic child processes. Each pair alternates v9-first and candidate-first, with the same fixture and observation checks. The p50 and p95 columns use nearest ranks. [Pick](pick.json), [alert](alert-stub.json) and [basic report](report.json) use six warm-ups and 201 measured pairs each. The [32-file Git run](report-git.json) has one trace iteration and two unmeasured warm-ups. The [rotating seven-case comparison](paired.json) and [other command trials](paths.json) use 31 measured pairs after two and three warm-ups respectively. All JSON files include raw samples. The library_sha256 metadata names the hybrid extension in the assembled package. The executable_sha256 and Git benchmark sha256 fields identify the measured standalone code.

| Path | Pairs | v9 p50 | Blood p50 | v9 p95 | Blood p95 |
|---|---:|---:|---:|---:|---:|
| pick with synthetic providers | 201 | 99.31 | 57.32 | 104.31 | 61.63 |
| quota-alert with OMP stub | 201 | 61.33 | 22.70 | 65.83 | 24.61 |
| report-check basic | 201 | 34.09 | 5.24 | 36.51 | 6.02 |
| report-check Git with 32 changed tests | 31 | 318.60 | 49.45 | 332.76 | 51.93 |
| quota-alert from file | 31 | 42.15 | 5.51 | 43.12 | 5.98 |
| report-check 512 paths, one pattern | 31 | 35.99 | 5.49 | 39.29 | 6.71 |
| report-check 512 paths, 64 patterns | 31 | 86.57 | 5.81 | 88.95 | 6.83 |
| policy-check --json | 31 | 35.99 | 5.32 | 38.93 | 5.74 |
| observer-scan --seen absent --ledger absent --omp-sessions empty --claude-projects empty | 31 | 57.68 | 5.47 | 59.98 | 5.92 |
| new-profile trial --bot Example --root ./other | 31 | 25.31 | 5.02 | 25.64 | 5.45 |
| alias-guard absent trial | 31 | 27.18 | 5.07 | 30.23 | 5.84 |
| install-pre-push trial --profile example | 31 | 35.40 | 12.36 | 35.85 | 13.11 |
| ledger-append record.json | 31 | 53.55 | 25.90 | 55.77 | 26.97 |
| reserve-override list | 31 | 52.01 | 5.13 | 54.56 | 5.93 |
| ledger-span --ledger absent --results absent --state export.json --endpoint invalid | 31 | 41.61 | 8.68 | 44.23 | 9.61 |
| jev-ask --questions missing | 31 | 37.78 | 4.98 | 38.38 | 5.43 |

The pick p95 delta was **-42.68 ms**. The paired bootstrap 95% interval was [-44.66, -41.05] ms using 5,000 draws and seed 502. The earlier tail increase did not recur on this host. Git tracing showed one cat-file batch in place of 32 separate show calls. The Git index and report bytes were checked every trial. These short, local samples say little about live provider latency or production tails. The additional gate-preview in paired.json is still hybrid. Alias refusal, missing judge input and empty inventory/export are narrow paths.

## Installer snapshot investigation

The original test `test_plan_leaves_toolkit_target_and_home_unchanged` still snapshots the toolkit, target and HOME. Each row below repeats that same assertion six times per side in alternating order. The foreground variant sets maintenance.autoDetach and gc.autoDetach false. The disabled variant sets maintenance.auto false and gc.auto 0. These apply only inside the temporary test process.

| Package | Default v9 / candidate | Foreground v9 / candidate | Disabled v9 / candidate |
|---|---|---|---|
| [First package](snapshot-original.json) | 6/6 and 0/6 | 6/6 and 6/6 | 6/6 and 6/6 |
| [Intermediate package](snapshot-expanded.json) | 6/6 and 0/6 | 6/6 and 6/6 | 6/6 and 6/6 |
| [Current package](snapshot-final.json) | 6/6 and 6/6 | 6/6 and 6/6 | 6/6 and 6/6 |

[Trace](objects-original.json) reproduced the effect solely with temporary git init, add and commit. No Conductor command ran. The first candidate went from 402 loose objects to one pack and zero loose objects in the one-second observation window, while v9 stayed at 394 loose objects. A detached repack changes the snapshot after fixture setup returns. Foreground maintenance finished before the first snapshot. [Fifteen controls](object-controls.json) include v9 with an inert copy of the generated glue.py blob, which triggered a repack. Restoring the original glue alone prevented it. Both the former adapter blob `1781e1d6` and v9 test_disk_gc.py `17587fed` are loose objects in Git's 17 directory.

The assembled hybrid now binds its depth adapter once at module import, keeping repeated group checks free of late imports. The resulting glue blob is `03054e2b`. A later [intermediate build](objects-expanded.json) exhibited the same behavior with executable blob `17e65f5` and 392 loose objects. Its [suite result](regressions-expanded.json) includes the extra default failure. Thus a package-content change can reintroduce this fixture race. [Final observation](objects.json) records the final executable blob `443bc29a` with 391 loose objects before and after, versus 394 on v9, with zero packs throughout. There is no permanent Git setting, changed assertion or suppression of the default test. A reliable long-term fix would make the fixture commit synchronous or wait for its Git housekeeping before taking the original snapshot. Reference tests remain untouched.

## Known differences and release risks

[Before](boundaries-original.json) and [after](boundaries.json) are additional negative probes, independent of the frozen assertions. The revised decoder matches all eight malformed UTF-8 diagnostics. Malformed YAML now preserves the v9 exit 1 and stderr channel. Its native error differs from the v9 Python traceback. YAML scalar resolution is a subset of PyYAML and does not establish complete tag, merge, date or diagnostic compatibility.

An unpaired surrogate in an out-of-scope path still returns exit 2 on both sides, but the Blood output carries U+FFFD instead of U+DCFF. The [minimal reproduction](../probes/codec.blood) rejects a byte 0xff at offset 1 and replaces the JSON escape. CPython can represent both with surrogateescape or an unpaired surrogate. Git names with distinct invalid bytes can collide after lossy decoding. This is a real gap requiring a lossless byte representation across the path and JSON layers. A non-executable synthetic judge succeeded under v9 and failed under Blood. There is no Python fallback.

Help wrapping at other widths, uncommon argument/parser errors, case folding, exotic dates, POSIX error details, concurrency and interruption windows, telemetry transport and all real provider operations need further verification. The Git batch command requires support for cat-file --batch -Z. The remaining twelve commands involve additional stateful or externally integrated Python services. No compiler failure prevented all further ports. Prioritize the quota-gate state machine, outbox and pacing with synthetic provider histories, then the recall/judge path, observer checks, dispatch and installer recovery. Preserve the no-live-action constraints throughout. Rollback is to keep using the unchanged v9 checkout and stop selecting the generated candidate. No installed project or automation was changed.

## Rebuild and reproduce

Measured on Darwin 27.2.0 arm64, Apple M5 Pro, 15 logical CPUs, 64 GiB, Apple Git 2.54.0 (157), Apple clang 21.0.0, Python 3.12.0 and PyYAML 6.0.5. The [official archive](https://github.com/anomalyco/blood/releases/download/v0.0.29/blood-0.0.29-macos-arm64.tar.gz) is an explicit input. Verify SHA-256 `f9d08c66232ecf20ac9b57653e9556fd1f21e956e72cae2ba7cf829e303e7e86`. Blood 0.0.29 identified compiler c8e66b85 and store 0a10e4f8. Headers and archives came from /opt/homebrew/opt/libyaml 0.2.7 and /opt/homebrew/opt/pcre2 10.50. The linker warned those archives target macOS 27 while Blood targets 15. Evidence is limited to the measured platform. The [standalone build](build.txt) ran check, test (5 passed), lint (one advisory about swappable string parameters in alias.blood) and offline release build.

Run in the worktree root. The rebuild creates a fresh local Git clone detached at the reference and copies only durable candidate source and compatibility fixtures into it, excluding old evidence and build directories. It verifies the named archive before seeding an empty scratch area. No compiler download or previous scratch directory is needed given that archive. The standalone-only command is `python3 -IB blood/standalone_build.py "$ARCHIVE"`.

```sh
export PYTHONDONTWRITEBYTECODE=1 GIT_OPTIONAL_LOCKS=0
ARCHIVE="$PWD/.scratch/blood.tar.gz"  # or an independently supplied verified archive
mkdir -p .scratch
D=$(mktemp -d "$PWD/.scratch/verify-XXXXXXXX")
python3 -IB blood/rebuild.py "$ARCHIVE" > "$D/paths" || exit 1
W=$(head -1 "$D/paths")
C=$(tail -1 "$D/paths")
HOME="$W/home" TMPDIR="$W/tmp" BLOOD_OFFLINE=1 python3 -IB blood/independent_manifest.py "$W" "$C" > "$D/manifest.json"
for script in standalone_cases patch_cases export_cases boundary_cases; do
  python3 -IB "blood/$script.py" "$W" || exit 1
done
python3 -IB blood/public_cases.py "$W" "$C" || exit 1
cp -R blood/probes "$W/probes"
(cd "$W/probes" && env -i HOME="$W/home" PATH=/usr/bin:/bin TMPDIR="$W/tmp" BLOOD_OFFLINE=1 CLANG_MODULE_CACHE_PATH="$W/clang" "$W/compiler/blood" run limits.main)
for dir in bin native-bin; do
  python3 -IB tests/compatibility/run.py --candidate-bin "$C/$dir" || exit 1
done
for script in entrypoints workflows git_cases differential health fault_cases state_cases launcher_cases install_cases; do
  python3 -IB "blood/$script.py" "$C" || exit 1
done
python3 -IB blood/snapshot_pairs.py "$C"
python3 -IB blood/maintenance.py "$C"
# The following produces a fresh earlier hybrid solely for the inert-content controls.
# Use the fresh clone already seeded with the verified archive.
legacy=$(python3 -IB "$W/../../blood/build.py")
python3 -IB blood/maintenance_controls.py "$legacy"
for side in ref current; do
  target=.
  if [ "$side" = current ]; then target="$C"; fi
  for i in 0 1 2 3 4; do
    python3 -IB blood/regression.py "$target" "$i/5" > "$D/$side-$i.log" 2>&1 &
  done
  wait
  python3 -IB blood/regression.py "$target" 0/1 'test_v7_approval_uses|test_v8_cli_real_lsof|test_v8_daily_run_removes|test_n4_launchagent' --fixture-ps
done
python3 -IB blood/results.py "$D"/ref-*.log -- "$D"/current-*.log
for mode in pick alert-stub report; do
  python3 -IB blood/pickbench.py "$C" --public --case "$mode" > "$D/$mode.json"
done
python3 -IB blood/gitbench.py "$C" > "$D/report-git.json"
python3 -IB blood/compare.py "$C" --samples 31 --public > "$D/paired.json"
python3 -IB blood/pathbench.py "$C" > "$D/paths.json"
git diff --exit-code HEAD
```


The [file inventory](files.txt) lists absolute deliverable paths. To verify the saved source hashes and distributions against this checkout without rerunning the candidate, use `python3 -IB blood/verify_evidence.py`. That consistency check prints the remaining differences and does not certify release readiness.
