# Conductor compatibility baseline • 2027-01-01

**Decision.** Keep v9 as the reference for the toolkit. Keep the health scorecard as a separate downstream consumer until its owner defines the integration scope. Start with the pure scope matcher shared by report validation and Claude hooks once the owner selects a Blood implementation. No runtime, rules, schema, installation, deployment or scheduler changes were made.

## Scope and provenance

Read `AGENTS.md` first. This is a test and documentation change. The repository has no Janus declaration or local `docs/HARNESS.md`, `docs/EVAL_HARNESS.md`, `scripts/schema/` or `scripts/bin/harness-cli`. No matrix, story, gate or archive command was available. The requested NanoBrain session lookup for `conductor-v9` returned zero documents. Tracked file names and case-insensitive word searches on both revisions gave no language, compiler or package selection for Blood.

| Checkout | Snapshot | Observed scope |
|---|---|---|
| conductor-blood | `39f3e3b432c0abaca352bc638798f39101717fdb`, tree `1ec0ae663c3598ef17238497e228237fd49a125e` | Clean at intake. 24 bin entrypoints, eight schemas, 46 existing test modules. |
| conductor-v9 | Same HEAD | Two unstaged deletions, `tests/fixtures/policy/aliases.json` and `tests/fixtures/policy/profiles/personal.json`. All 96 tracked files in the runtime and configuration directories below matched in SHA-256 and executable bits. The deletions can affect fixture tests and installer smoke checks. The quota reading does not use those fixtures. |
| health | `8a09b0b7dd936f0db18eaed49a3811cc3d7f5b2f`, tree `4abfd10f1db2747395756d03a3e56543fccbf028` | Clean status. Common ancestor `ee348c595b99422fd74da8e0f0e6d4a81bcfca6a`. 206 commits unique to v9, six unique to health, 363 changed paths across the tips. 15 bin commands, nine shared by name. |

The supplied operational references are v9 `python3 -I bin/quota-alert --print` and health `bin/scorecard`. No scheduler, account, external checkout of conductor.py, logs, secrets or live usage data were inspected. The enabled state and exact live invocation are caller-supplied context. Git status excludes ignored files. No runtime equivalence claim extends to those files, dependencies, policy or environment.

Read-only verification from the isolated root used these commands. The direct file comparison returned `96 []`. SHA-256 of `bin/quota-alert` was `0973f3ef56dc164e3700ed90b749dfd96864c61b56210efb29de46d4f9df7e83`.

```sh
export GIT_OPTIONAL_LOCKS=0
git rev-parse HEAD 'HEAD^{tree}'
for w in ../conductor-v9 ../health; do
  git -C "$w" rev-parse HEAD
  git -C "$w" -c core.fsmonitor=false status --short --untracked-files=all
done
git merge-base HEAD hoainho/health
git rev-list --left-right --count HEAD...hoainho/health
git diff --shortstat HEAD hoainho/health
git grep -inw blood HEAD hoainho/health
python3 -I -B - <<'PY'
import subprocess, pathlib
from hashlib import sha256
paths = subprocess.check_output(['git','ls-files','bin','conductor_orca','hooks','nanobrain','ops','schemas','rules','config','scripts'],text=True).splitlines()
mismatch = []
for name in paths:
    a, b = pathlib.Path(name), pathlib.Path('../conductor-v9') / name
    if a.is_symlink() or b.is_symlink() or not b.is_file() or (a.stat().st_mode & 0o111) != (b.stat().st_mode & 0o111) or sha256(a.read_bytes()).digest() != sha256(b.read_bytes()).digest():
        mismatch.append(name)
print(len(paths), mismatch)
print('quota-alert', sha256(pathlib.Path('bin/quota-alert').read_bytes()).hexdigest())
PY
```

### Separate health boundary

Read with `git show hoainho/health:docs/monitoring.md`, `git show hoainho/health:conductor_orca/scorecard.py`, `git show hoainho/health:conductor_orca/health_sources.py` and `git diff hoainho/health HEAD -- schemas/ledger-line.schema.json`. Health has no quota-alert. V9 has no scorecard.

* Health scorecard accepts `--since` (7d), `--now`, `--no-gh` and `--json`. It reads ledger and judge JSONL, policy, health config and optionally GitHub. It compares consecutive windows per profile, produces Vietnamese text or schema-1 JSON, and exits 0 on a report or 2 with diagnostics on caught input failures. Missing evidence can yield unknown metrics. It measures acceptance, repairs, test integrity, CI, owner touches, lead time, escaped defects, token usage, Jev agreement and context-pack groups.
* The schema version alone cannot establish compatibility. Health aggregates rows by company, outcome, attempt and sometimes subtask. V9 adds run, verdict, update, dispatch, handoff and replacement-result semantics. A corrected result or auxiliary row could change denominators or count twice. Replay a synthetic mixed ledger against health separately before changing the writer. Preserve timestamp windows, field types, line order, evidence references, attempt identity, missing values and judge joins.
* The other five health-only tools are health-scan (precheck 0 for red, 1 otherwise), daily-digest (text/JSON), audit-sample (audit specs and reviewer choice), mutation-check and dep-guard (JSON, 0 pass, 2 failed check, 3 tooling). These are separate scope. No health code was executed or merged.

## Architecture and workflow contracts

The executable surface is a set of Python processes. Each `bin/` script resolves the checkout and delegates to a module. `conductor.py` is an external status/judge adapter. Orca supplies supervision, approvals and worktree evidence. OMP supplies role configuration, usage and execution. The installed launcher exposes a subset. Preserve the distinction between provider and model vendor, advisory evidence and deterministic verdicts, accepted launch and completed work, and recorded outcomes and observed runtime state.

[Parser inventory](../tests/compatibility/usage.txt) records the exact current options for all 24 tools and 14 mode-specific parsers. The following inventory is from source inspection. **Replay** marks a CLI exercised beyond help, for the subset of cases listed below. By default a successful invocation exits 0, argparse usage exits 2 on stderr, and diagnostics go to stderr. Each row describes the handled paths. Uncaught exceptions and platform-specific failures are outside this baseline.

### Setup and identity

| Tool and implementation | Observable behavior and recovery |
|---|---|
| conductor-install • install.py | detect reports available/configured/usable/proven with optional probes and requirements. Only a succeeded dispatch in the target can prove Orca. plan previews writes. install creates a pending record, fixed wrappers, toolkit link, config and manifest under .conductor-orca, optionally .omp/rules links. Identical intact inputs permit reuse. verify checks integrity before fixture smoke. Real routing requires ready plus real or attested-override mode. Rehearsal remains rehearsal. JSON on stdout. 1 failed check, 2 refusal, 3 missing prerequisite, 4 partial uninstall, 5 interrupted install, 64 usage. Uninstall from original checkout then reinstall and verify. Inspect kept entries, preserve state and user files. |
| installed wrappers • launch.py | Seven gates only, policy-check, pick, alias-guard, report-check, context-pack, jev-ask and ledger-append. Validate absolute config paths, prefer caller environment, validate private default state targets, forward argv and exit. Bad invocation 64, config or unsafe state 3. Only actual log writers create project state. |
| **Replay** policy-check • policy.py | POLICY_DIR providers, aliases and profile records plus OMP_CONFIG YAML → schema and timestamp checks, identity uniqueness, MiniMax limits and role reachability. Pretty or compact JSON with ordered errors. 2 fail, 3 load error. Read-only. |
| new-profile • profiles.py | Name, bot, root → JSON proposal with unassigned identity and providers. Apply creates directory and exclusive profile, then atomically replaces aliases. Remove partial new profile on failure, directories can remain. 2 invalid or failed. |
| alias-guard and install-pre-push • alias.py | Worktree, profile, optional pushed refs on stdin plus remote name and URL. Check identity, remotes and commit evidence, emit JSON with violations. 2 refusal, 3 config. Installer resolves Git hook path, writes executable shell hook and prints path, 2 existing without force, 3 invalid worktree. Hook uses CONDUCTOR_PROFILE or baked default and refuses missing profile. |

### Routing and execution

| Tool and implementation | Observable behavior and recovery |
|---|---|
| **Replay** pick • picker.py | Validate profile and recognized implementer for review/verify before conductor status → Orca active worker list → OMP usage. Expand role and fallback chain. Enforce allowlist, capability, MiniMax chore only, vendor independence and blocks. Account for live worker and conductor capacity. Unknown quota ranks below positive quota. Sort by remaining descending, reset ascending, then order, or use chain order with hard limits. Selector plus reasons or JSON on stdout, error text or JSON on stderr. 2 no choice/input, 3 capacity, 4 no independent choice even with capacity. |
| **Replay** quota-alert • cli_quota.py → quota.py | OMP usage or file → per-account hashed keys, stable labels, low, window_5h_high, left, seen, names, unknown and all_low. Weekly below 15%, five-hour used at least 85% with epsilon. all_low needs all three unambiguous Anthropic, Codex, Devin pool means below reserve. Print mode emits JSON without state or sends. Normal mode compares signatures under lock, carries missing windows, silent healthy baseline or unchanged 1, changed Vietnamese text 0, missing usage 3, delivery error 5. Sending is optional. External notification policy belongs to the caller. |
| **Replay** quota-gate • cli_quota.py → quota.py, devin.py, routing.py | Validate role, family, selector and error flags before mutation. Parse weekly, short-window, Fable and ambiguous accounts. Check grants before locking and expiry again inside. Measure Devin metadata/history, seat stops, freshness and overage. Apply reserve and UTC+7 daily budgets, rotation, exhaustion, context limits, share, reset sweep, hard stops, rate limits, boundary and pin rules. Schema-1 JSON actions continue/handoff/wait/rotate_day/exhausted with target, reasons, pools and optional detail. 2 invalid, 3 no usage, 5 decision printed with outstanding notice. Dry run avoids state writes and sending. No-notify still writes pacing. |
| reserve-override • reserve_override.py | Add/list/remove JSON. Private owner file and lock, expiry and verified owner comment. Only review/verify/security on Devin while Codex is proven exhausted. Ignore malformed or stale grants, retain reserve. Remove absent 1, invalid 2. |
| model-route • cli_quota.py → model_route.py, routing.py | Task JSON file/stdin plus optional profile and item. Rules cover plan, implement, debug, research, verify, review, security, mechanical and chore. Task history, repair round, context, writer family, risk tags and Jev evidence affect route, fallback and escalation. Append route-decisions.jsonl. JSON, 2 refusal/input, 4 owner decision, 11 needs split. Chore chain M4 → M3.1 Flash on model error → Devin Haiku on pool block. Preserve scoped plan and independent review rules. |
| route-decision record • route_decision.py | Verify audited binding to profile, item, repo, worktree, task, spec, selector, approval event, expiry and delegation where applicable. Legacy nho approval deprecated. Dry run previews. Reserve events before publishing private receipt and index. Partial publication cannot authorize replay. Revalidate and claim before start. JSON, 2 invalid, 9 exact-route refusal, 10 scope. Separate standing run, review, repair and delegated grants. |
| dispatch • dispatch.py | Local placement, profile and predecessor checks → approved receipt or model route → policy and quota → scoped launch. Preserve existing/new-child/new-top-level placement, pinned native and exact lanes, conditional GPT-out writer flip, Claude scope and hook files, bounded recall, scratch/checkpoints, repair claims, worker or adopted terminal launch, ledger update and receipt. Dry run previews commands and may read external evidence. Diagnostics, quoted commands and Orca receipt can share an invocation. A ready/starting/outcome_unknown receipt alone cannot prove execution. Preserve dispatch/task IDs and actual versus requested model. |
| dispatch handoff and claim-recover | Match latest predecessor, task, worktree and checkpoint. Check same-model eligibility or confirmed seat stop. Fence worker and helpers, verify exit/resource release, checkpoint and resume with linked attempt. No second writer on ambiguous stop. Recovery validates proof of no launch, previews by default, archives claim and records audit before release on apply. Dispatch codes 2 invalid/gate, 3 usage unavailable, 4 approval, 5 wait, 6 exhausted, 7 inspect uncertain receipt before retry, 9 decision refusal, 10 scope, 11 split. |

**State ordering.** The two quota files default to `~/.conductor/quota-pacing.json` and `quota-alert-state.json` (state schema 2). Preserve lock scope, exclusive temporary file, mode 0600, fsync and rename. Bad state can be treated as absent. Persist in-flight before external I/O and retain stable notice IDs. Explicit rejection allows a retry. Unknown delivery or interrupted send suppresses resend and requires inspection. Route audit and receipt state use the OS account home via `pwd.getpwuid`. Changing HOME alone cannot isolate those actions.

### Evidence, assistance and hooks

| Tool and implementation | Observable behavior and recovery |
|---|---|
| **Replay** report-check • report.py, scope.py, schema.py | Worker JSON plus task YAML. Schema failures short-circuit. Check done, duplicate/missing/unmet criteria, unit red nonzero and green zero, canonical scope and removed tests. Optional worktree requires base, includes tracked and untracked changes, unreported paths and test weakening. JSON verdict/errors/quality_flags. 2 rejected, 3 caught input errors. Preserve sorted Git findings and set iteration where order is unspecified. |
| **Replay** ledger-append • ledger.py | JSON file or stdin, stamp version 1, validate, resolve policy Git commit, playbook heading and canonical modelRoles hash. Ordinary missing provenance fails. Harness or explicitly optional records can carry nulls and a flag. Lock orca-ledger.jsonl, check run_id plus event_type, preserve prior lines and terminate a partial tail before compact sorted JSONL append, flush and fsync. Pretty JSON receipt. Duplicate or invalid 2. |
| ledger-append result | Bind final outcome to launched dispatch and exact terminal evidence. accepted/send_back/failed/abandoned require review, test or owner reference. Preserve identical-result handling and one-based current-line precondition for replacements. Append corrections. 2 invalid/stale. |
| jev-ask • jev.py | Typed questions inline or file, optional state/model. Invoke conductor.py judge, append success/failure to JEV_LOG (judge.log), emit metadata span best effort. JSON success, judge failure 1, unreadable questions file 2. |
| context-pack • pack.py, recall.py | Profile/repo mapping, task and optional file scope → bounded Markdown. Resolve NanoBrain workspace, tagged search, symbol/impact evidence, Jev scoring in batches. Explicit unavailable/empty text or unscored order when degraded. 2 pack error. Separate dispatch recall is read-only, bounded to 1,500 bytes and 1.95 s with empty/unavailable messages. |
| report-glue • glue.py and glue_templates | File, inline JSON or stdin and one of four report kinds. Dry run emits facts/prompt. Otherwise save piped/inline originals, use quota-gated layout selection, copy line groups verbatim and validate coverage/connectors. Text or JSON, original plus note and pointer on fallback (0), bad input 2. |
| install-claude-hooks • hooks/claude-code/install_claude_hooks.py | Project settings or local settings. Preview diff/plan by default, apply installs or removes managed hooks, restore untouched original where possible. Dispatch environment requires matching scope. Text, 2 refusal. |
| conductor_guard.py pre/post • guard_rules.py, flag_writer.py | Hook JSON stdin. Check scope, identity, danger and test integrity. Track before/after evidence and deduplicate post findings. No findings silent. Ask/deny, block or failure context sent as JSON with exit 0. Flag writes to hook-flags.jsonl can fail without changing verdict. Internal pre error 2, post 1, explicit fail-open 0. Optional capture_hook.py stores redacted bounded events separately and warns on failure, always 0. |
| rules/ttsr and scripts/validate_ttsr.py | Six advisory rules cover alias, danger, evidence, NanoBrain-first, scope and tests. Regex/scope checks precede typed Jev questions. Validator exercises positive/negative examples with OMP and real judge calls, tabular output and failure count, 1 on discrepancies. Excluded from offline execution. |

### Observability, storage and auxiliary entrypoints

| Tool and implementation | Observable behavior and recovery |
|---|---|
| observer-run • observer.py | Validate metadata and fresh session, append unique start to observer-seen.jsonl before spawning OMP/Claude with bound run ID. Monitor Devin when applicable. Summarize transcripts, append pending run row, then emit OTLP. Preserve child stdio/status, signals as 128+signal, 127 launch error, 2 invalid/journal or otherwise successful child with ledger failure. Warn on export failure and retain ledger for replay. |
| observer-check / observer-scan • observer.py, session_inventory.py | Read 24-hour inventory and journal/ledger. Check also correlates Phoenix and quota evidence, emits coverage JSON. Scan prints sorted missing candidates as JSONL with unknown status and pending outcome, without appending. 2 read errors. |
| session-report • session_report.py | Profile/time window and optional per-task detail over dispatch, transcript metadata and Orca status. JSON coverage and aggregate metrics, warnings for unknown dispatches, 2 bad arguments/read failure. Preserve profile isolation and missing values. |
| ledger-span • ledger_span.py, otel.py | Lock and test checkpoint writability before export. Filter run rows and legacy result files, skip unknown or seen runs, use deterministic IDs and metadata-only loopback OTLP. Mark after acceptance and checkpoint batches. A crash can replay IDs. JSON counts including failed/unsaved, exit 2 on top-level error, 0 can still include failed records. |
| ops/observability | Collector config, compose and OMP telemetry overlays define external capture boundaries. render_collector_config.py --check returns 0/1 for generated config/docs agreement, normal invocation writes. collector_probe.py starts a container, injects synthetic spans and checks egress, prints assertions, 1 on failures. No container or network actions here. |
| nanobrain/session_sync.py | Configured one-pass incremental OMP, Pi, Claude, Codex, Jev, legacy or Conductor sources, source/limit filters. Dry run avoids state and HTTP writes. Otherwise nonblocking lock, verify loopback workspace, checkpoint progress. Latest checkpoint launch binds exact terminal result, absent evidence remains unknown. JSON report, 0 includes locked skip, 1 source errors, 2 config/usage, SIGTERM 143. |
| disk-gc • disk_gc*.py | worktrees reports JSON and Vietnamese stderr summary. Apply locks, rechecks eligibility and records maintenance. sweep evaluates retention, keep lists, workers/processes, references, Git durability and approval fingerprints. Even dry sweep writes a report. Apply revalidates, stages and handles leftovers. Summary stdout, 1 errors or refused/incomplete apply, 2 usage. Preserve report, stage and recovery evidence before retrying. |
| ops/disk-gc-daily.sh | Private lock and daily state, deduplicated previous issue, detached run of sweep --apply, signal forwarding, rotated logs and report checks. Parent 0 on alert or busy, 1 quiet. Child returns job status. Never use this as a benchmark. |
| proposals/ | Separate opt-in OMP configuration tooling and unapplied policy artifacts. omp_config_merge.py validates candidate and loaded settings, 1 validation failure, 64 usage. apply-omp-config.sh backs up, verifies isolated load, replaces config and records rollback path. Excluded from active toolkit and tests. |

Versioned JSON schemas in `schemas/` remain the contract for aliases, profile, providers, task-spec, worker-report, ledger-line, judge-log-line and install-manifest. Preserve additional semantics in their readers. Environment overrides, real user state, installed launcher defaults and OS-account-bound approval files are distinct boundaries.

## Reproduction and evidence

Run from this worktree using the existing Python and PyYAML. No installation is required on this machine.

```sh
set -o pipefail
python3 -I -B tests/compatibility/surface.py | diff -u tests/compatibility/usage.txt -
python3 -I -B tests/compatibility/run.py
python3 -I -B tests/compatibility/run.py --candidate-bin bin
python3 -I -B tests/compatibility/run.py --bench 31
python3 -I -B - <<'PY'
import subprocess,sys,tempfile
with tempfile.TemporaryDirectory() as d:
    sys.exit(subprocess.call([sys.executable, "-B", "-s", "-m", "unittest", "tests.test_schema", "tests.test_policy", "tests.test_routing", "tests.test_pick", "tests.test_quota"],env={"HOME":d,"PATH":d,"TMPDIR":d,"TZ":"UTC","PYTHONUTF8":"1"}))
PY
```

* Help comparison returned 0 with no diff, 38 synopses. No action mode ran in the help pass.
* [Runner](../tests/compatibility/run.py) with [stubs](../tests/compatibility/stub.py) and [reference observations](../tests/compatibility/expected.json) passed **42/42** in seven groups. Direct executable mode on the same Python wrappers also passed 42/42. A temporary candidate quota-alert returning 99 was rejected at alert-stub with runner exit 1. These runs share the same cases.
* Exit counts were 21 × 0, 5 × 1, 10 × 2, 4 × 3 and 2 × 5. The 18 quota-alert cases cover file/stub, threshold, exhaustion, missing and malformed usage, transitions, rejection/retry, ambiguous delivery and interrupted send. Four quota-gate cases cover preview, invalid family, private write and resumed wait. Four pick cases cover selection, capacity and review independence. Thirteen report cases cover schema, evidence, argument and parse errors, zero-directory glob, single-segment wildcard, Unicode, traversal, doubled separators, invalid list and large scopes. Two ledger cases cover stamped append and duplicate. One policy case checks valid input.
* Five existing modules returned `Ran 103 tests in 0.039s` and `OK`. Full discovery was excluded because the entire suite was not qualified for these isolation requirements.
* Temporary HOME, working directory and TMPDIR, clean environment, UTC, quota epoch 1796617909, umask 077, fixture policy/config, empty agent store and stub-only tool path plus Python. Per replay, the stub recorded six Orca, four OMP, three conductor.py and two Git invocations. No real messages, providers, agents, account stores or automation were used by these tests.
* Checks include exact UTF-8 streams, argument vectors, status, ordered calls and body text, the in-flight signature at send time, and changes to fixture paths, modes and contents. Normalize the temporary root and random notice filename only. Final snapshots cannot prove all transient writes, concurrency safety or fsync behavior. Isolation is application-level. Only point `--candidate-bin` at reviewed executables that honor these paths and stubs.
* To inspect the reference use `python3 -I -B tests/compatibility/run.py --capture`. This prints observations without updating the oracle. For a future port, supply an executable directory with the six CLI names via `--candidate-bin`. Keep Python wrappers for untouched commands in that directory. Compare against the frozen oracle before interpreting timings.

### Fresh-process benchmark

Apple M5 Pro, 15 logical CPUs, 64 GiB RAM, Darwin 27.2.0 arm64, Python 3.12.0, PyYAML 6.0.5. Environment checked with `uname -smr`, `sysctl -n machdep.cpu.brand_string hw.memsize hw.logicalcpu`, `python3 -V` and `python3 -I -B -c 'import yaml;print(yaml.__version__)'`. The measured command redirected stdout to [baseline.json](../tests/compatibility/baseline.json). SHA-256 `0874738b8cb98cd7e1cbed9f077ca127b7067455115caa0f648739fc9fd99d0f`.

Each row is one complete CLI process per sample, measured with perf_counter_ns from subprocess invocation through captured output and exit. This includes interpreter startup, imports, parsing, matching and any stub processes. Fixture setup and comparison are outside the interval. Two warmup rounds, 31 measured rounds, rotating order, 217 checked samples plus 14 checked warmups. Nearest-rank percentiles, milliseconds rounded here to two decimals. The JSON retains raw samples.

| Case | Min | p50 | p90 | p95 | Max |
|---|---:|---:|---:|---:|---:|
| quota-alert --print, stub OMP | 59.21 | 60.02 | 64.39 | 65.16 | 65.44 |
| quota-alert --print, file | 40.50 | 41.02 | 41.81 | 42.70 | 43.06 |
| quota-gate native-only preview | 50.44 | 51.03 | 51.93 | 53.91 | 55.73 |
| pick, three stubs | 96.50 | 97.50 | 98.15 | 101.54 | 105.77 |
| report-check, two files | 32.68 | 33.39 | 35.73 | 37.17 | 37.31 |
| report-check, 512 files, one glob | 34.31 | 34.77 | 35.97 | 36.46 | 38.02 |
| report-check, same 512 files, 64 globs | 83.30 | 83.98 | 87.06 | 87.69 | 89.20 |

**First port target.** `conductor_orca/scope.py` is a bounded, pure function boundary shared with hooks. The 64-pattern case took 49.21 ms more at p50 than the one-pattern case with identical reported files. This includes larger YAML parsing and matching. `report.check_report` calls `matches` per file, which revalidates entries and builds regex strings while scanning patterns. Test a batch interface that validates and compiles once per list, preserving the original callers, canonical path rejection, Unicode, wildcard semantics, and invalidation of the entire list by one bad entry. Use differential tests before exposing it to either gate. Keep quota-alert --print as an independent operational regression check.

**Limits.** Synthetic sizes do not establish production traffic or CPU attribution. Stub startup is included. Filesystem caches, CPU load and hash randomization were uncontrolled. There is no second implementation or speedup measurement. No live routing, receipt or launch verification, Git diff/identity operations, hook installation, approval replay, concurrency or fault injection beyond the simulated state, Devin account validation, storage changes, real telemetry, scorecard integration or end-to-end automation was tested. Blood selection is pending. The remaining workflows above have source or parser evidence only.
