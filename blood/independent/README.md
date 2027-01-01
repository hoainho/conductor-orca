# Conductor v9 on Blood — isolated runtime evidence, 2027-01-01

**Partial migration.** Eleven commands ran as standalone Blood executables with Python access denied. Thirteen still require embedded CPython. The candidate is local and unsuitable for deployment. The reference remains `39f3e3b432c0abaca352bc638798f39101717fdb`. The tracked tree, v9 expectations and prior reports remain intact. [Original inventory](../../docs/compatibility-baseline.md) covers all workflows. [Previous experiment](../vertical/README.md) records the earlier default snapshot failure.

This is high-risk work because it touches decisions about identity, ledger integrity, quotas and filesystem writes. The acceptance checks compare observations on identical synthetic inputs, enforce offline operation, check runtime dependencies and measure the public commands. No Harness markers, local matrix CLI or project-specific story checks were present. The local memory search returned no matching context. No external automation, account data, live dispatch, system configuration or deployment was used.

## What actually runs

The [source](../standalone/) is a multicall executable with distinct command names and modules for parsing, validation, reports, routing, state and telemetry. It embeds the v9 schemas and reuses the Blood scope, findings and SSH host functions. Blood owns argument handling, JSON, scalar interpretation, schema checks, subprocesses, decisions, error streams, file I/O, locking, snapshots, HTTP and OTLP serialization. [bindings.c](../standalone/bindings.c) exposes Darwin executable identity, PCRE2 and libyaml handle/node operations. PCRE2 and libyaml are static dependencies. No Python embed, imports or fallback in these eleven binaries. [Manifest](manifest.json) records compiler, source, launcher and executable hashes, static dependencies and `otool -L` results. The only dynamic library in each standalone binary was libSystem. No undefined Python symbols were found.

The direct build contains just these executables in `$W/bin` plus routing data under `$W/config`. The integrated build places binaries in `$C/native-bin` and the public wrappers in `$C/bin`. A shell exec preserves public paths. Explicit Python invocations for older runpy users exec the same executable. The installer integrity wrapper and programmatic Python imports still require Python. Build/test scripts use CPython 3.12, PyYAML and the v9 fixture suite.

**Integration caveat.** v9 invokes an external Conductor script via `sys.executable`. Blood executes the configured `CONDUCTOR` command directly. An executable with a usable shebang or a compatible executable service is required. A non-executable .py path diverges, and the external script may itself require Python. The isolated tests use a synthetic executable. Real Conductor, ORCA, OMP, sender and judge integration remains unverified. The public timing fixtures use the existing Python external stubs for both sides. These timings include stub cost and are separate from the interpreter-denied proof.

## Workflow evidence

[Strict runner](../standalone_cases.py) copied the eleven standalone programs into a temporary fixture with a restricted PATH. macOS sandbox-exec denied network, Python executables, framework, module/bytecode paths and home directories. Five negative controls confirmed those denials, including a dummy libpython file. Only fixture directories were writable on mutating paths. Synthetic Git .py files were readable as data and denied execution. The v9 comparator and test controller ran separately. All eleven matched for help at 80 and 160 columns and an invalid option. [Detailed observations](isolated.txt) and [related checks](checks.txt) record outcomes.

| Standalone command | Additional runtime needs | Differential coverage |
|---|---|---|
| report-check | Git for worktree validation | 13 frozen observations, 9 malformed JSON diagnostics, 14 real fixture Git cases and index checks. Includes invalid revisions, missing paths, schema precedence, abbreviations, Unicode, newlines, edits, renames, removals, staging, commits and ordered findings. Another test build runs the unchanged patch classifier over 2,000 seeded patches in one isolated process. |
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

All of the following still link CPython 3.12 and consume the earlier adapters. Their CLI and regression observations are mixed-runtime coverage. The port remains unfinished for these workflows.

| Command | Remaining Python responsibilities |
|---|---|
| quota-gate | Provider probes, quota state, pacing, credential selection, routing and outbox |
| model-route | Policy and model choice, judge calls and output |
| report-glue | Grouping, state, judge and report orchestration |
| context-pack | Recall, prompts, judging, rendering and file lifecycle |
| observer-run | Launch, run observation and persistence |
| observer-check | Ledger and evidence verification |
| observer-scan | Inventory, transcript discovery and aggregation |
| dispatch | Preflight, quota, identity, launch, recovery, results and ledger |
| route-decision | Rule evaluation, evidence, state and routing decisions |
| conductor-install | Detection, plan, manifest integrity, install, verify and recovery |
| install-claude-hooks | Settings and hook management |
| session-report | Inventory, filtering and session aggregation |
| disk-gc | Observation, safety decisions, staging, sweep and recovery |

