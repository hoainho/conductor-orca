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
| quota-gate, quota-alert, model-route | [CLI](../src/routing_cli.blood), [transactions](../src/quota.blood), threshold decisions, grant ordering, lock, interrupted delivery, account carry, checkpoint and outcome order | Python performs usage and provider analysis, pacing calculations, identity checks, persistence, delivery and model evidence. The alert path defers imports of the credential and routing services. 18 alert and four gate cases, invalid route, quota, Devin and model-route suites. |
| dispatch, route-decision, reserve-override | [Mode selection, validation, claim → receipt → index, overrides](../src/operations.blood), dispatch acceptance and routing precedence | Python implements worker lifecycle, approvals, scoped ownership, claims, handoff, recovery and model verification. All three dispatch modes refused safely, invalid record and override list replayed. 398 dispatch and 41 reserve tests. A stale dispatch mode reference found during the port was corrected and scope-refusal tests rerun. |
| ledger-append, ledger-span, jev-ask | [Evidence flows](../src/evidence.blood), replacement preconditions, file/stdin choice, error and result, span framing | Python handles locking, record schemas, fingerprints, fsync, transport and judge calls. Frozen append, mixed ledger, empty export, missing question and ledger/Jev/OTLP tests. |
| observer-run, observer-check, observer-scan, session-report | Journal before launch, summary and status, append before span, replay notice, scan filters, stream aggregation, session windows and idle gaps | Python resolves sessions, launches through host adapters, deduplicates and redacts, reads journals and renders summaries. Resume refusal, empty/missing ledger replay, observer and session suites. |
| context-pack, report-glue | Budget and JSON depth, read, preserve, build, fallback and write order | Python handles recall, scoring, rendering, fact checking and model access. Missing profile, dry glue, pack, recall and glue suites. |
| conductor-install, install-claude-hooks, install-pre-push | Subcommands and flags, dispositions, rehearsal classification, plan/verify/recovery branches, validate before commit, hook conflict, write and permissions | Python handles manifests, target safety, integrity, ownership, wrappers, filesystem mutation, uninstall recovery and guard hooks. Synthetic plan and hook refusals, 81 install tests and hook suites. See the fixture race below. |
| disk-gc | Sweep flag validation, locked apply vs scan, summary and errors, binary Git status parsing | Python inventory, process evidence, locks, classification and removal. Unpaired approval refused. 72 disposable disk tests with four sandbox exceptions below. |

External tools, hooks, rules, collector and sync scripts retain their v9 boundaries. The separate health scorecard has no v9 entrypoint. No acceptance rules, historical verdicts or gate policies were revised.

## Verification

* A fresh Git clone of the base with the durable source and compatibility cases copied in, no pre-existing .scratch directory and a newly downloaded verified compiler reproduced the two build hashes. The generated bin, native-bin, conductor_orca and hooks trees matched the independent build used for regression. The Mach-O SHA-256 is `461ba5f8dcfed24ad9146261167ab2684c975052b9e6be8988e5f62d5a59d315`. The extension SHA-256 is `1b3db8523b517cea50dbb9ebf6dc998899e5c6772fea5de5da3c00214656316b`. Check succeeded for both packages, the library reported `listed=0 picked=13 executed=13 passed=13 failed=0 skipped=0 refused=0`, both lint runs reported zero findings, and both release builds succeeded. [Source and artifact hashes](sources.json) include the frozen files.
* [Replay log](checks.txt) records 42 frozen observations in seven groups through each of the public and direct native commands. It also records 38 help screens, 24 invalid-option errors and 48 workflow observations (24 invalid plus 24 additional, with overlap) per candidate launch style. Compared stdout, stderr, exit codes, recorded action order, file contents and modes. An exploratory missing-directory install-pre-push case raised an uncaught FileNotFoundError on both sides with different traceback frames. The matched Git refusal uses a real fixture directory and stub Git. Unhandled tracebacks are outside exact diagnostic parity.
* Additional state replays matched 11 ledger transitions in each launch style. They cover stdin, a running worker refusal, terminal acceptance, replay, changed and stale evidence, invalid line numbers and send_back correction. Generated timestamps and UUIDs are validated and normalized for cross-process comparison. Replays and refusals must preserve exact existing bytes. Only a stub with the exact worker-show arguments can answer the terminal-status query.
* Relocated help for all 24 commands matched through a path with spaces, a symlink and runpy with unchanged directory contents. Nine installer and installed-wrapper steps matched through public and native launch, including modes, files, symlinks, successful report and policy checks, modified wrapper refusal, partial uninstall preserving the edit, and clean uninstall after removing that single synthetic edit. Both temporary toolkits were marked dirty by a synthetic untracked file to equalize the recorded source status.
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
for script in entrypoints workflows git_cases differential health fault_cases state_cases launcher_cases install_cases; do
    python3 -I -B "blood/$script.py" "$C"
done
python3 -I -B blood/maintenance.py "$C"
python3 -I -B blood/imports.py "$C"
```

The clean rebuild test created a fresh directory with mktemp in the worktree, used `git clone --no-local -q --no-checkout --single-branch "$PWD" "$FRESH"`, checked out the detached base, copied blood and tests/compatibility into it, verified .scratch was absent and ran build.py there. The final control ran concurrently with the candidate in two five-shard groups against the same v9 reference on this machine. The candidate replay used the independent build with the same runtime hashes. The regression comparison returns 1 for the installer difference. Retain the diagnostics separately.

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
python3 -I -B blood/pickbench.py "$C" --public --case alert-stub
python3 -I -B blood/pickbench.py "$C" --public --case report
```
## Paired process measurements

Wall time in milliseconds includes launch, the public shebang, input reads, stub processes, output and process exit. Each pair alternates AB/BA order. The seven fixture paths rotate between rounds. After two warmups per side, 31 measured pairs per path checked the frozen observations on every invocation. The separate Git run also did one untimed process trace. Percentiles use nearest rank. Timing files include raw observations and the tested binary or library digest.

| Public command or fixture | v9 p50 | Blood p50 | v9 p95 | Blood p95 | Median change |
|---|---:|---:|---:|---:|---:|
| alert-stub | 61.79 | 55.23 | 65.29 | 57.29 | -10.61% |
| alert-file | 42.20 | 33.97 | 48.04 | 36.99 | -19.50% |
| gate-preview | 52.70 | 41.57 | 55.67 | 45.52 | -21.13% |
| pick | 99.48 | 87.07 | 103.70 | 91.98 | -12.47% |
| report | 34.54 | 33.06 | 35.78 | 35.98 | -4.31% |
| report-wide | 36.07 | 33.39 | 38.57 | 35.01 | -7.44% |
| report-many | 86.54 | 34.08 | 88.50 | 36.67 | -60.61% |
| report-git | 343.02 | 90.84 | 356.09 | 96.18 | -73.52% |

The [32-file Git check](git-timings.json) used actual Git with test assertions retained, an unchanged index and a passing verdict. Git process count fell from 36 to 5 by replacing 32 individual show calls with one NUL-framed batch. [Wide and many](timings.json) both report 512 files, using one and 64 scope patterns respectively. These results combine the effect of native code, fewer imports, batching and launcher changes. They do not predict speed under live load.

The short report sample showed a 0.20 ms p95 increase. An [extended replay](report-public.json) with 201 alternating pairs and six warmups measured p50 34.27 → 32.61 ms and p95 36.82 → 34.98 ms. The paired p95 change interval was −3.40 to −1.02 ms. The small increase did not reproduce.

### Pick tail latency

The earlier 31-sample result suggested a 4.98 ms p95 increase. The follow-up used six warmup pairs, 201 measured pairs per run and 5,000 paired bootstrap draws with seed 502. Intervals are the 2.5th and 97.5th percentiles of candidate p95 minus v9 p95. Absolute times drifted between runs, so compare within each row. The synthetic pick fixture uses stub capacity and quota providers.

| Paired run | v9 p50 | Candidate p50 | v9 p95 | Candidate p95 | p95 change | 95% interval, ms |
|---|---:|---:|---:|---:|---:|---:|
| [Earlier extension](pick-previous.json) | 97.97 | 98.03 | 104.71 | 103.90 | -0.81 | [-3.84, +0.61] |
| [Current direct bin](pick-public.json) | 99.17 | 87.04 | 103.98 | 91.99 | -11.99 | [-13.44, -10.75] |
| [Current python -I -B](pick-compatibility.json) | 113.42 | 99.93 | 132.77 | 118.07 | -14.70 | [-19.49, -13.29] |

The prior p95 increase did not reproduce in the larger sample. Both current paths improve p50 and p95 in these paired trials. The common read-only quota path avoids importing the writer until a chain order or exhaustion check needs it. The 201-pair pick runs and Git timing were recorded before a final quota-only import change. The [earlier](sources-before.json) and [current](sources.json) manifests show identical native artifacts and all runtime files identical except cli_quota.py and quota.py. The [module replay](imports.json) verified the frozen output and confirmed that neither module loads on the tested pick and report paths. The seven-case public comparison and 201-pair alert run were repeated after the change.

### Quota alert follow-up

The [initial public comparison](timings-before.json) showed a 0.55 ms alert-stub p95 increase. In the [201-pair follow-up](alert-before.json), median rose 0.25 ms and the p95 change of +1.69 ms had a wide 95% interval of −4.92 to +7.02 ms. Both the alert and gate loaded credential and routing modules on startup. The final adapters defer those imports to the operations that need them and preserve v9 module attributes. The [new 201-pair sample](alert-public.json) measured p50 62.23 → 55.59 ms and p95 67.05 → 58.95 ms. The p95 change interval was −8.79 to −6.68 ms. All runs used a stubbed usage provider and checked the frozen reading. No live quota was requested.

## Operational limits and rollback

This worktree remains the untouched tracked v9 runtime with separate candidate source and evidence. The verified disposable toolkit is at `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood/.scratch/vertical/fresh-YDUd0RWX/.scratch/candidate-g9v6y51g/toolkit`. Its public entry is bin/report-check and its native entry is native-bin/report-check. All generated binaries, compiler files and caches are disposable. Use build.py for a new candidate and retain its printed directory. No previous scratch path is a source input.

The migration is incomplete while module services require CPython. Direct launch deliberately isolates Python environment and user site configuration. Production installations that depend on user site packages, arbitrary interpreter versions or alternate checkout layouts are unverified. Whole-batch Git reads can increase peak memory for very large diffs. Remaining validation includes platform coverage, process death during real I/O, live concurrency and delivery behavior, real worker receipts and provider evidence. Those operations were outside this rehearsal and require separate authorization. The next port boundary is the report host service, starting with streaming Git blob reads and a codec that can match existing JSON, YAML and schema diagnostics. Preserve the health correction semantics pending a separate owner decision.

Rollback of this local experiment is to run the original v9 checkout and stop using the disposable candidate. No deployed wrapper, automation, credential or live state needs restoration. Any test installation belongs to its original temporary toolkit and target only. For interrupted project installs follow the repository uninstall and reinstall procedure from the exact original checkout. Never remove a project state directory as a rollback shortcut.
