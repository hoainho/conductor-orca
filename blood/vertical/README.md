# Conductor v9 with Blood command entrypoints

**Local hybrid candidate, 2027-01-01.** All 24 public commands have a compiled Blood main, CLI declarations and workflow control. CPython 3.12 is still required in production paths. This is a partial language migration. The default regression suite has one additional failure tied to Git maintenance during fixture setup. No live state, real dispatch, deployment, provider access or other worktree was used.

## Runtime and build boundaries

The [v9 inventory](../../docs/compatibility-baseline.md) remains the behavioral reference at `39f3e3b432c0abaca352bc638798f39101717fdb`. The [previous trial](../README.md) measured 19 exported functions. This version builds the [command](../native/main.blood) and [library](../src/package.blood) from the same Blood sources. The generated candidate retains the Git checkout and its original module boundaries. The [patch](../adapter.patch) and [overlay](../overlay) apply to the independent clone only. Its HEAD alone identifies the base, so preserve the source here for a rebuild.

* Direct execution of each generated `bin/<tool>` uses a shell prologue and execs `native-bin/<tool>`. The latter are 24 hard links to one arm64 executable. The [runtime](../native/runtime.c) selects a fixed command, initializes isolated UTF-8 CPython in-process and resolves host adapters relative to the executable. Python script, runpy, installed wrapper and symlink paths retain the module interface and call the same compiled workflows via the extension. Explicit Python and native invocations were tested independently. No interpreter child is needed to call Blood.
* The [workflow API](../src/workflows.blood) calls a synchronous [host service](../event.h). It carries operations, labels, indices and numbers. A pending Python exception prevents subsequent callbacks until the ABI returns. The C extension links the same Blood state machines and typed batch kernels. The executable links the framework at `/Library/Frameworks/Python.framework/Versions/3.12/Python` and libSystem. The extension exports 21 Blood symbols plus the host callback. Missing libraries or an incompatible interpreter can prevent startup.
* Runtime Python includes argparse, JSON/YAML/schema codecs, regular expressions, environment defaults, existing file, descriptor, Git, process, HTTP, permission and lock services. Nine CLI adapters use the [command codec](../overlay/_command.py) directly. The other fifteen use [Blood options](../src/options.blood) with an [argparse service](../overlay/_options.py), then enter their module for exception handling and the compiled workflow. The table below names important remaining Python business logic. This still requires the toolkit, Python framework, PyYAML and relevant system tools.
* Build and test tooling includes the official [Blood release](https://github.com/anomalyco/blood/releases/tag/v0.0.29), [guide](https://github.com/anomalyco/blood/blob/v0.0.29/docs/guide/README.md), Clang, framework development headers and library, Git, curl for an empty cache, and the Python drivers in [blood](../). No compiler is needed at command invocation. The build pins macOS arm64 Blood 0.0.29 (#c8e66b85, store vintage #0a10e4f8), archive SHA-256 `f9d08c66232ecf20ac9b57653e9556fd1f21e956e72cae2ba7cf829e303e7e86`. The compiler uses local HOME, temp and cache directories and offline builds. No global installation.
* Tested on Darwin 27.2.0 arm64, Apple M5 Pro, 15 logical CPUs, 64 GiB, Apple clang 21.0.0, Git 2.54.0 (Apple Git-157), CPython 3.12.0 and PyYAML 6.0.5. The [installer contract](../../docs/install.md) records macOS/Python 3.12 as previously exercised. No proof for Intel macOS, Linux, other interpreters or older Git. Batch blob lookup requires Git supporting `cat-file --batch -Z`. A failed batch becomes a diff error. v9 can skip failed individual show commands, so unusual Git errors remain a compatibility risk.
* Project precheck read AGENTS.md first. No local Janus declaration, Harness marker, matrix CLI or story/evidence gate was present. This is high-risk because routing, quota, identity, writes and recovery are involved. The validation criteria were byte, status, state, action and ordering parity on synthetic inputs, reproducible native builds, paired process cost, and no external operations. The prior-session search returned no matching Blood evidence.

## Workflow coverage

Every row has direct, native and module CLI comparisons. Examples below distinguish direct synthetic actions from broader module and sandbox coverage. Test counts by module are in [regressions.json](regressions.json). They overlap the examples.

| Commands | Blood behavior | Host responsibilities and evidence |
|---|---|---|
| report-check | [CLI and gate](../src/report.blood), schema precedence, first duplicate, evidence, canonical paths, batch scope, [ordered findings](../src/findings.blood), error and output selection | Python reads JSON/YAML and runs schema checks, regex tokenization, Git and file reads, live assertion counts and output encoding. One batch fetch for tracked originals. 13 frozen cases, 14 additional Git/CLI cases, 2,000 patch streams, report, schema and scope tests. |
| pick, policy-check, alias-guard, new-profile | [CLI selection](../src/selection.blood), ranking, role constraints, host and profile syntax, refusal and write decisions | Python resolves worker capacity, independence, profiles, policy, Git and actual file writes. Read-only quota parsing is [separate](../overlay/_readings.py) so ordinary pick can avoid loading the state writer. Frozen pick and policy, profile plan/apply/conflict replay, alias refusal, policy and alias suites. |
| quota-gate, quota-alert, model-route | [CLI](../src/routing_cli.blood), [transactions](../src/quota.blood), threshold decisions, grant ordering, lock, interrupted delivery, account carry, checkpoint and outcome order | Python performs usage and provider analysis, pacing calculations, identity checks, persistence, delivery and model evidence. 18 alert and four gate cases, invalid route, quota, Devin and model-route suites. |
| dispatch, route-decision, reserve-override | [Mode selection, validation, claim → receipt → index, overrides](../src/operations.blood), dispatch acceptance and routing precedence | Python implements worker lifecycle, approvals, scoped ownership, claims, handoff, recovery and model verification. All three dispatch modes refused safely, invalid record and override list replayed. 398 dispatch and 41 reserve tests. A stale dispatch mode reference found during the port was corrected and scope-refusal tests rerun. |
| ledger-append, ledger-span, jev-ask | [Evidence flows](../src/evidence.blood), replacement preconditions, file/stdin choice, error and result, span framing | Python handles locking, record schemas, fingerprints, fsync, transport and judge calls. Frozen append, mixed ledger, empty export, missing question and ledger/Jev/OTLP tests. |
| observer-run, observer-check, observer-scan, session-report | Journal before launch, summary and status, append before span, replay notice, scan filters, stream aggregation, session windows and idle gaps | Python resolves sessions, launches through host adapters, deduplicates and redacts, reads journals and renders summaries. Resume refusal, empty/missing ledger replay, observer and session suites. |
| context-pack, report-glue | Budget and JSON depth, read, preserve, build, fallback and write order | Python handles recall, scoring, rendering, fact checking and model access. Missing profile, dry glue, pack, recall and glue suites. |
| conductor-install, install-claude-hooks, install-pre-push | Subcommands and flags, dispositions, rehearsal classification, plan/verify/recovery branches, validate before commit, hook conflict, write and permissions | Python handles manifests, target safety, integrity, ownership, wrappers, filesystem mutation, uninstall recovery and guard hooks. Synthetic plan and hook refusals, 81 install tests and hook suites. See the fixture race below. |
| disk-gc | Sweep flag validation, locked apply vs scan, summary and errors, binary Git status parsing | Python inventory, process evidence, locks, classification and removal. Unpaired approval refused. 72 disposable disk tests with four sandbox exceptions below. |

External tools, hooks, rules, collector and sync scripts retain their v9 boundaries. The separate health scorecard has no v9 entrypoint. No acceptance rules, historical verdicts or gate policies were revised.

## Verification

* A fresh Git clone of the base with the durable source and compatibility cases copied in, no pre-existing .scratch directory and a newly downloaded verified compiler reproduced the two build hashes. The generated bin, native-bin, conductor_orca and hooks trees matched the independent build used for regression. Check succeeded for both packages, the library reported `listed=0 picked=13 executed=13 passed=13 failed=0 skipped=0 refused=0`, both lint runs reported zero findings, and both release builds succeeded. [Source and artifact hashes](sources.json) include the frozen files.
* [Replay log](checks.txt) records 42 frozen observations in seven groups through each of the public and direct native commands. It also records 38 help screens, 24 invalid-option errors and 48 workflow observations (24 invalid plus 24 additional, with overlap) per candidate launch style. Compared stdout, stderr, exit codes, recorded action order, file contents and modes. An exploratory missing-directory install-pre-push case raised an uncaught FileNotFoundError on both sides with different traceback frames. The matched Git refusal uses a real fixture directory and stub Git. Unhandled tracebacks are outside exact diagnostic parity.
* Git comparisons covered malformed JSON, schema failures, missing input/base/worktree, bad revision, argument abbreviations, staged and committed changes, Unicode, spaces, newline paths, binary data, rename out of tests, deletion, skip markers and whole-file fallback. Compared index bytes. Rename findings precede per-file findings in original header order, then whole-file fallback, then untracked entries. Actual outside-scope and missing paths use sorted order. The standalone [fault checks](../fault_cases.py) exercised 12 complete event sequences, 113 injected exceptions and seven Git protocol cases. They verify suppression of later operations after a callback fault. They do not simulate process death or durable recovery in production.
* [Regression comparison](regressions.json) covers 1,555 IDs in 46 modules. v9 had 1,550 OK, three failures, one error and one skip. The candidate had 1,549 OK, four failures, one error and one skip. Nine tests listed in [regression.py](../regression.py) perform a push or merge even in fixtures and were excluded. One Docker collector test was opt-in. The process sandbox blocks live home reads, writes outside the fixture, Orca execution and remote network. The test fixture config command names its disposable file explicitly. No operational config was used.
* The four common disk cases hit `PermissionError: Operation not permitted: 'ps'`. With a synthetic process listing and real fixture lsof the four passed on each side. The unmodified main results above retain those failures.
* The sole new default failure is `test_plan_leaves_toolkit_target_and_home_unchanged`. It failed in three additional candidate runs and passed three v9 runs. [Independent trace](maintenance.json) reproduced the fixture setup **without calling Conductor**. After fixture commit, background Git maintenance converted 401 loose objects into a pack between snapshots. v9 stayed at 394 loose objects. With fixture-only foreground Git maintenance the candidate pack was already present at both snapshots and the unchanged test passed three times per version. No product setting was changed. This default-suite race is open.
* [Archived health consumer](../health.py) used Git object `8a09b0b7dd936f0db18eaed49a3811cc3d7f5b2f` with `--no-gh --now 2026-11-24T00:00:00Z --since 7d`. Receipts, ledger bytes, calls, text and JSON matched v9 for both module and native ledger commands. Empty and launch had no acceptance rate. An accepted verdict gave 1.0. Replacing it with send_back left one accepted and a rate of 0.5 because health counts both verdicts. The mixed window had four rows, one accepted and 0.333, previous window one row, one Jev pair in agreement. Bad duration exited 2. These are observed semantics, including the correction behavior.

## Reproduction from durable source

Run from the isolated repository root at v9. Keep the original tests/compatibility directory and blood source. The health comparison additionally needs the archived commit in the local Git object database. The script uses git archive and never switches to the health worktree. The following commands can regenerate the candidate with an empty scratch directory. Use the same framework Python 3.12, headers, library and host tools as above.

```sh
export PYTHONDONTWRITEBYTECODE=1 GIT_OPTIONAL_LOCKS=0
C="$(python3 -I -B blood/build.py)" || exit 1
python3 -I -B blood/provenance.py "$C" | cmp - blood/vertical/sources.json
git -C "$C" diff --check
file "$C/native-bin/report-check"
otool -L "$C/native-bin/report-check"
nm -gU "$C/conductor_orca/_native.abi3.so" | grep -c ' _conductor_'
for dir in bin native-bin; do
    python3 -I -B tests/compatibility/run.py --candidate-bin "$C/$dir"
done
for script in entrypoints workflows git_cases differential health fault_cases; do
    python3 -I -B "blood/$script.py" "$C"
done
python3 -I -B blood/maintenance.py "$C"
```

The clean rebuild test created a fresh directory with mktemp in the worktree, used `git clone --no-local -q --no-checkout --single-branch "$PWD" "$FRESH"`, checked out the detached base, copied blood and tests/compatibility into it, verified .scratch was absent and ran build.py there. The regression control used the same v9 reference on this machine. The candidate replay used the independent build with the same runtime hashes. The regression comparison returns 1 for the installer difference. Retain the diagnostics separately.

```sh
LOG="$(mktemp -d "$PWD/.scratch/regression-XXXXXXXX")"
for side in control candidate; do
    target=.
    if [ "$side" = candidate ]; then target="$C"; fi
    for i in 0 1 2 3 4; do
        python3 -I -B blood/regression.py "$target" "$i/5" > "$LOG/$side-$i.log" 2>&1 &
    done
    wait
done
python3 -I -B blood/results.py "$LOG"/control-*.log -- "$LOG"/candidate-*.log
for target in . "$C"; do
    python3 -I -B blood/regression.py "$target" 0/1 'test_v7_approval_uses|test_v8_cli_real_lsof|test_v8_daily_run_removes|test_n4_launchagent' --fixture-ps
    for i in 1 2 3; do
        python3 -I -B blood/regression.py "$target" 0/1 'test_plan_leaves_toolkit_target_and_home_unchanged'
        python3 -I -B blood/regression.py "$target" 0/1 'test_plan_leaves_toolkit_target_and_home_unchanged' --sync-maintenance
    done
done
python3 -I -B blood/regression.py "$C" 0/1 'test_exact_override_rejects_any_substitution_and_remote_worktree|test_delegate_omp_requires_local_worktree|test_auto_default_cannot_dispatch_outside_profile_scope|test_new_dispatch_rejects_worktree_in_another_repo'
```

Measure one suite at a time after the replay and regression processes exit. Each driver aborts on comparison failure. Output includes raw milliseconds. The historical pick-previous file was recorded on the prior 19-function build before the new launchers, using the second invocation below. No current build or test relies on that older candidate.

```sh
python3 -I -B blood/pickbench.py "$C" --public
python3 -I -B blood/pickbench.py "$C"
python3 -I -B blood/compare.py "$C" --samples 31 --public
python3 -I -B blood/gitbench.py "$C"
```
