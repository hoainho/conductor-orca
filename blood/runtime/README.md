# Conductor v9 and Blood runtime comparison

Local rehearsal, 2027-01-01. **Partial migration.** The reference is unchanged at `39f3e3b432c0abaca352bc638798f39101717fdb`. No operational checkout, credentials, live automation, deployment or external dispatch participated. No local Harness markers or CLI were present. This report records the high-risk review, separate validation lanes and remaining gaps. NanoBrain session search returned no matching prior context.

## Tóm tắt cho chủ dự án

Đã chạy độc lập 16/24 lệnh và cả bảy lối gọi qua wrapper cài trong thư mục tạm khi chặn CPython. Tám lệnh còn phụ thuộc CPython, gồm cả trình cài đặt Conductor. Trình cài hook Claude đã chuyển sang Blood nhưng hook mà nó tạo vẫn cần Python. Không thay đổi hệ thống đang vận hành.

Trong 201 cặp đo, p50/p95 của pick giảm từ 98,98/105,24 ms xuống 57,26/62,05 ms. Báo cáo Git 32 tệp giảm từ 318,35/333,48 ms xuống 49,30/55,67 ms trong 31 cặp. Các phép đo có tính thời gian khởi động và dùng dữ liệu giả lập tại máy. Điểm độ trễ trên nhóm lệnh đã đo là 4/5 cho v9 và 5/5 cho Blood. Chưa đủ bằng chứng để chấm điểm tổng thể hoặc so sánh cấu hình có NanoBrain. Kế hoạch tích hợp đã được ghi nhận, chỉ triển khai sau khi đạt tương thích độc lập.

Cả hai bản có kết quả giống nhau trên 1.555 bài kiểm thử, gồm 1.550 đạt, một bỏ qua và bốn ca không đạt khi bị chặn quan sát tiến trình. Vẫn còn khác biệt về phần traceback YAML, thứ tự lỗi khi v9 duyệt tập hợp, bộ chấm ngoài không có quyền thực thi và nội dung wrapper. Chưa đủ điều kiện thay thế bản đang dùng.

## What runs

[Manifest](manifest.json) records source hashes, external resources, host and per-executable links. The direct standalone build has 16 commands plus an internal launcher. The assembled checkout includes eight additional commands linked to CPython. A shell launcher runs the actual multicall executable. Explicit interpreter and runpy callers can still invoke the compatibility wrapper, which executes the same binary. Standalone commands do not import a Python service. [Installation](../integrate.py) still uses the hybrid installer to create the seven fixed wrappers. Each wrapper uses the compiled [launcher](../standalone/launch.blood) with private umask, environment defaults, config validation and state guards. Business decisions remain in Blood. The new C interfaces are for libyaml diagnostic locations and the system umask.

The [16-command runs](isolated.txt) and [public replay](public.txt) use `sandbox-exec` with two denied interpreter probes and three denied file probes, isolated PATH and HOME, fixture-only writes, no readable real user home, no Orca invocation and no general network. The fixture permits synthetic Git .py blobs as data and denies their execution. The test-only loopback services bind ephemeral ports. No reference module is required by the standalone child. A Python controller prepares fixtures, executes the unchanged v9 oracle and compares outputs and state. The compiler, integrated build, Python test suite, static resource extraction and analysis scripts are separate build/test dependencies.

| Public command | Runtime needs and evidence |
|---|---|
| report-check | Git for worktree reads. 13 frozen observations, nine malformed JSON and eight UTF-8 cases, 14 Git comparisons with index checks and 2,000 seeded patches in a separate driver. Ordered findings and one batched blob process. See edge limitations below. |
| policy-check | Policy files and OMP config. 12 comparisons including alias, cutoff, fallback and malformed data. |
| new-profile | Policy files. Five read-only cases plus apply, duplicate, rollback and retry. |
| alias-guard | Git and aliases. 11 comparisons including pre-push stdin. No push. |
| install-pre-push | Git and guard path. Three cases covering conflict, force, mode and shell quoting. |
| quota-alert | Usage fixture or OMP and external sender. 11 reads and 11 transitions. Send, deduplication and reset codes 1/0/0/0/1. Retry 5/0/1, ambiguous 5/1, interrupted 1. |
| pick | Rules, policy and external status, OMP and Orca. 24 cases with synthetic children. Rehearsal only. |
| ledger-append | Ledger and optional Git provenance. Three reads plus 12 transitions, damaged tail, duplicate, correction and confirmation. |
| reserve-override | Local state and external owner lookup. 13 tests covering actor, writer, pagination, symlink, permission and replacement. |
| jev-ask | External executable judge and optional OTLP. Five cases include malformed responses and recovery. Non-executable judges remain a conflict. |
| ledger-span | Results, ledger, lock and checkpoint. Four direct cases. The separate transport test substitutes capture, clock and a write fault. 66 ordered payloads and drop logs, 23 rejected, 20 accepted without saved checkpoint, 23 recovered, 23 skipped. |
| observer-scan | Metadata only. Ten cases with competing roots, exclusions, latest mtime, journal, symlinks and collisions. |
| **session-report** | Session metadata, ledger, synthetic worker receipts. [Paired driver](../session_cases.py) passed all 17 original tests with 20 exact executable comparisons. Two ledger setup calls explicitly use v9. Timestamp handling includes the upper year boundary. Sequential receipt lookup still needs deadline and concurrency verification against v9. |
| **observer-check** | Journal, ledger, rules, local Phoenix, optional read-only /usr/bin/sqlite3 metadata. Unmodified command tested under network denial. [Nine synthetic comparisons](../observer_cases.py) redirect only the test endpoint and freeze the clock in a disposable build and equivalent v9 fixture. Verified request order, missing data, repeated cursor, native and legacy traces, no writes stale IDs [1,3] clearing on recovery, legacy history precedence, account-bound history exclusion, blocks and newer observations. This is a synthetic Phoenix service, with real fixture SQLite and no credential payloads. |
| **context-pack** | Existing v9 local recall and executable judge. [Fixture](../routes_cases.py) exercises absent workspace, empty results, scored hits, rejection, malformed upstream data and byte limits on both direct and installed commands. Fourteen ordered HTTP calls and two judge chunks for the scored file case. Loopback HTTP only. No live memory operations. The existing v9 registered-parent search behavior is separate from the proposed strict adapter. |
| **install-claude-hooks** | Git, project settings and original hook path. [21 comparisons](../claude_cases.py) through each of binary and public routes, including invalid input, symlinks, scope, flags, dispatch environment, apply, idempotence, mode tightening, local settings, edited-file removal, exact recovery and damaged state. The installer itself never invokes Python. The generated guard command intentionally still names the original Python guard, which depends on guard_rules.py and flag_writer.py. No guard was run as part of this installer test. |

## Acceptance limits

- **Eight commands still require CPython.** `conductor-install` handles lifecycle, manifest, detect and integrity through Python. `quota-gate` runs provider probes, pacing, credentials, persistence and outbox. `model-route` coordinates routing, risk and judge. `route-decision` enforces authorization, claims and evidence. `dispatch` owns preflight, quota, identity, execution and recovery. `report-glue` groups findings, judge and persisted results. `observer-run` owns fresh-session launch, signal forwarding, credential-bound stop decisions, ledger and replay. `disk-gc` owns inventory, protection, staging and sweep. Their pure kernels do not make the commands standalone. These are unfinished ports. No compiler failure is asserted. Live state verification is outside scope. In particular `conductor_orca/model_route.py::state_directory` derives the account home from getpwuid independently of HOME, so a temporary HOME alone cannot isolate owner records. Use isolated fixtures and continue without weakening that gate.
- Raw edge data [before](edges-before.json), [after](edges-after.json), [review](edges-reviewed.json) and [original boundary replay](boundaries.json). Lone surrogate units now survive report JSON and remain distinct from valid pairs, literal backslashes, replacement characters and existing private-use values. All five single-path cases match byte for byte. One of two multi-path cases also matched bytes in this run. Both match all error objects. V9 iterates a set at conductor_orca/report.py line 228, producing 14 and two distinct orders respectively in 16 fresh processes per input. All other ordering checks remain exact. A document exhausting the available private-use mapping is refused. Arbitrary non-UTF-8 Git path bytes are still unverified.
- Four invalid YAML cases preserve exit 1, empty stdout and the exact final PyYAML diagnostic, including class, line, column and snippet. Full stderr differs because v9 prepends Python frames and source paths. No simulated traceback. The original [external judge comparison](../edge_cases.py) includes arbitrary mode-0600 scripts with no shebang. V9 invokes them through sys.executable. The standalone child gets EACCES and records a failure without changing permissions. Two v9 successes become failures and one v9 refusal differs in content. Exact execution of arbitrary Python scripts conflicts with an interpreter-free runtime. Provide a separately approved executable judge implementation or retain v9 for that workflow. No hidden fallback.
- [Original installer check](install-original.txt) fails at installation snapshot 1. Seven wrapper bodies and the manifest containing their digests differ. The [separate control](../wrapper_control.py) checks the exact native template and SHA before normalizing only that line and digest. Nine observations per candidate path then match, including idempotence, modified-file verification failure, partial uninstall, retained user edits and cleanup. This control does not change the original test. V9 manifests are not interchangeable with candidate manifests. No in-place upgrade or rollback has been validated.
- A second, unrelated Git snapshot issue previously depended on background repacking of loose fixture objects. See [previous original](../independent/snapshot-original.json), [previous isolated controls](../independent/object-controls.json), [current paired repeats](snapshot.json) and [object-only trace](objects.json). The earlier default suite passed 6/6 v9 and 0/6 candidate. This build passed 6/6 on each side under each of default, foreground and disabled maintenance. The object-only observation held 394 v9 and 387 candidate loose objects steady, zero packs. Only process-local Git maintenance variables were varied. A clean repeat cannot rule out future package-dependent races.
- Roll back by selecting the untouched v9 checkout. For an isolated test install, use the original installer from the same candidate checkout to uninstall before replacing that checkout. Keep state and user-modified files. Only fresh temporary projects were exercised. Nothing was promoted.

## Approved next phase

The [plan and scoring contract](../PLAN.md) were recorded before timings. Standalone parity remains open, so the new optional adapter has not started. All recall benchmarks here use synthetic responses for the existing workflow. They do not establish real persistence, document recall quality, isolation, async completion, cost, savings or NanoBrain performance. No live NanoBrain instance or external store was used for integration testing.

## Reproduction

Use the isolated conductor-blood checkout, an existing verified Blood 0.0.29 macOS arm64 archive at .scratch/blood.tar.gz, system Git and sqlite3, local static Homebrew libyaml 0.2.7 and PCRE2 10.50, CPython 3.12 with PyYAML for the build, test controllers and hybrid layer. The archive SHA-256 is `f9d08c66232ecf20ac9b57653e9556fd1f21e956e72cae2ba7cf829e303e7e86`. [Build log](build.txt) shows five standalone tests and 13 adapter tests passed. The compiler issued lint advice and the linker warned that static library objects were compiled for macOS 27 while link targeting 15. Verified only on this Darwin 27.2.0 arm64 host, Apple M5 Pro, 15 logical CPUs and 64 GiB, Apple Git 2.54.0. No older macOS or other platform claim.

The following commands use a new, temporary output directory. No prior generated source, compiler cache or binary from a previous run is required. The archive is verified before extraction. Keep the network denials on the mixed workflow suite. Its default observer endpoint is deliberately unreachable.

```sh
export GIT_OPTIONAL_LOCKS=0 PYTHONDONTWRITEBYTECODE=1
OUT=$(mktemp -d "$PWD/.scratch/replay.XXXXXXXX")
python3 -IB blood/rebuild.py .scratch/blood.tar.gz > "$OUT/paths" 2> "$OUT/build.txt"
W=$(head -1 "$OUT/paths")
C=$(tail -1 "$OUT/paths")
HOME="$W/home" TMPDIR="$W/tmp" BLOOD_OFFLINE=1 python3 -IB blood/independent_manifest.py "$W" "$C" > "$OUT/manifest.json"
for script in standalone_cases session_cases patch_cases export_cases observer_cases boundary_cases; do
  python3 -IB "blood/$script.py" "$W"
done
for script in public_cases routes_cases claude_cases; do
  python3 -IB "blood/$script.py" "$W" "$C"
done
python3 -IB blood/edge_cases.py "$W" > "$OUT/edges-after.json"
python3 -IB blood/edge_review.py "$OUT/edges-after.json"
for dir in bin native-bin; do
  /usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' python3 -IB tests/compatibility/run.py --candidate-bin "$C/$dir"
done
for script in entrypoints workflows git_cases differential health fault_cases state_cases launcher_cases wrapper_control; do
  /usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' python3 -IB "blood/$script.py" "$C"
done
# Retain the original wrapper bytes assertion separately. This one exits 1.
/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' python3 -IB blood/install_cases.py "$C"
```

[Additional checks](checks.txt) include two 42-case frozen replays in seven groups. The 48 workflow observations per invocation method, including invalid options on all 24 names, mix standalone and CPython-backed programs. Programmatic differential, ABI fault-injection, explicit runpy and Python module regression checks do not count as standalone service coverage. The separate scorecard ran from Git object `8a09b0b7dd936f0db18eaed49a3811cc3d7f5b2f` in a temporary fixture. Its unchanged Python reader observed missing, launch, accepted, send-back and mixed ledgers. Acceptance ended at one accepted, first-pass 0.333, Jev agreement 1/1 and malformed duration exit 2.

```sh
for side in ref current; do
  target=.
  if [ "$side" = current ]; then target="$C"; fi
  for i in 0 1 2 3 4; do
    python3 -IB blood/regression.py "$target" "$i/5" > "$OUT/$side-$i.log" 2>&1 &
  done
done
wait
python3 -IB blood/results.py "$OUT"/ref-*.log -- "$OUT"/current-*.log
for target in . "$C"; do
  python3 -IB blood/regression.py "$target" 0/1 'test_v7_approval_uses|test_v8_cli_real_lsof|test_v8_daily_run_removes|test_n4_launchagent' --fixture-ps
done
python3 -IB blood/maintenance.py "$C"
python3 -IB blood/snapshot_pairs.py "$C"
for mode in pick alert-stub report; do
  python3 -IB blood/pickbench.py "$C" --public --case "$mode" > "$OUT/$mode.json"
done
python3 -IB blood/gitbench.py "$C" > "$OUT/report-git.json"
python3 -IB blood/compare.py "$C" --samples 31 --public > "$OUT/paired.json"
python3 -IB blood/pathbench.py "$C" > "$OUT/paths.json"
python3 -IB blood/wrapper_bench.py "$W" "$C" > "$OUT/installed.json"
# Check the durable recorded files against source and raw measurements
python3 -IB blood/check_runtime.py
```

## Regression accounting and remaining dependencies

The [paired results](regressions.json) compare 1,555 identical test IDs across 46 modules in each tree. Both returned 1,550 passes, three failures, one error and a Docker skip. No ID or status differences. The final candidate was rerun after the telemetry fix against the unchanged v9 results. Both sides passed the separate four-case fixture-ps diagnostic. It replaces the denied process observation only in a disposable copy, so those four original failures still count. Nine push/merge methods were excluded. The cloned hook fixture used an explicit disposable Git configuration file in place of a local configuration command. No original test assertions were weakened.

This suite imports Python modules. Even a pass in a module named for a command does not prove which CLI a caller ran. The direct and public denials, installed route tests and separately paired session driver establish native coverage. The health reader, fixture setup, instrumentation, scorecard and Python API tests remain Python. The performance runs use v9's original external Python stubs where required for comparability. The separate denied-access runs use executable shell fixtures.

| Remaining CPython service | Last observed boundary and next independent test |
|---|---|
| conductor-install | The installer can generate and verify the new wrappers. Its own `install.py` lifecycle at lines 447, 509, 560, 708 and 815 still needs the port. Start with read-only plan, then private manifest transactions, interrupted installs and exact ownership checks. |
| quota-gate | `quota.py` provider observations, admission sweep and pending queue at lines 473, 866 and 1318 still run in Python. Use file-backed usage and the original pacing clock fixtures. No real provider probe. |
| model-route | `model_route.py:49` uses account-home protected state. Keep the real path inaccessible. Port preview and test an explicitly isolated build for non-preview writes. |
| route-decision | `route_decision.py:761,937` retain record, evidence verification and launch locks. Test idempotency and simultaneous consumption with synthetic events only. |
| dispatch | `dispatch.py:317,1250,1518` own preflight, single-use claims and startup. No live start was attempted. Keep fake workers and verify unknown outcomes before retrying. |
| report-glue | `glue.py:520,558,663` retain the model subprocess, preserving originals and fallback assembly. The mixed test covers a no-model case. This is the next recommended standalone port because the inputs and fake OMP process can be isolated. |
| observer-run | `observer.py:170,210` retain the provider-bound poll and child lifecycle. Synthetic subprocess groups, signal handling, quota interruption and recovery are still required. |
| disk-gc | `disk_gc_sweep.py:92,505` retain approval and sweep. The real process list remains denied. No operational sweep, staging or deletion was exercised. |

The seven temporary project wrappers exercised 45 observations per side including both direct and installed context-pack scenarios. Rejections covered invalid configuration, symlinked state, hard links, FIFOs and explicit paths. Verified state and ledger privacy under an inherited 022 umask, actual ordered calls, judgment events and preserved ledger on uninstall. A [pre-fix observation](drops-before.json) showed duplicate logging for a two-batch call. The final comparison includes actual drop reasons and counts. [Earlier observer](observer-before.txt) and [session](session-before.txt) failures record the paging-order and date-boundary regressions before correction.

## Before and after, milliseconds

Measured on the same host in alternating AB/BA order per pair, including process startup, launcher and child completion. Public [pick](pick.json), [alert](alert-stub.json) and [report](report.json) include six warm-ups and 201 measured pairs. [Git](report-git.json) uses one trace, two warm-ups and 31 measured pairs, including the Git index and output checks. Git used one cat-file batch in Blood and 32 separate show calls in v9. The [seven-case rotation](paired.json) includes a hybrid gate preview, so it is reported separately. [Other public paths](paths.json) and [installed wrappers](installed.json) use three warm-ups, then 31 alternating pairs each. The installed timings include sandbox-exec on both sides. Only the Blood side is denied Python there. They use synthetic executable providers, a local HTTP test double and temporary state. The help and refusal cases measure startup or validation only. Public alert and pick use the original Python test doubles as external services.

| Fixture | Pairs | v9 p50 | Blood p50 | Δ ms | v9 p95 | Blood p95 | Δ ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| Public pick | 201 | 98.98 | 57.26 | -41.72 | 105.24 | 62.05 | -43.19 |
| Public quota-alert stub | 201 | 61.19 | 22.69 | -38.50 | 67.03 | 24.99 | -42.04 |
| Public report-check | 201 | 34.21 | 5.29 | -28.92 | 36.19 | 5.83 | -30.36 |
| Public report-check with 32 Git paths | 31 | 318.35 | 49.30 | -269.05 | 333.48 | 55.67 | -277.81 |
| Public `install-claude-hooks trial --remove` | 31 | 35.26 | 12.55 | -22.70 | 38.18 | 13.29 | -24.88 |
| Public `observer-check --bot-root bad` | 31 | 57.54 | 5.04 | -52.50 | 60.36 | 6.07 | -54.29 |
| Public `session-report --ledger empty.jsonl --omp-sessions empty --claude-projects empty --as-of 2026-11-24T00:00:00Z` | 31 | 38.28 | 5.25 | -33.03 | 40.97 | 5.67 | -35.30 |
| Public `context-pack personal missing --task task.yaml` | 31 | 35.18 | 4.85 | -30.33 | 35.64 | 5.46 | -30.19 |
| Public `policy-check --json` | 31 | 36.35 | 5.47 | -30.88 | 40.26 | 6.50 | -33.76 |
| Public `observer-scan --seen absent --ledger absent --omp-sessions empty --claude-projects empty` | 31 | 57.60 | 5.42 | -52.18 | 61.18 | 6.25 | -54.93 |
| Public `new-profile trial --bot Example --root ./other` | 31 | 25.52 | 5.19 | -20.34 | 28.13 | 5.71 | -22.41 |
| Public `alias-guard absent trial` | 31 | 27.15 | 5.00 | -22.15 | 27.60 | 5.48 | -22.12 |
| Public `install-pre-push trial --profile example` | 31 | 36.18 | 12.78 | -23.39 | 38.38 | 14.87 | -23.50 |
| Public `ledger-append record.json` | 31 | 68.58 | 32.59 | -35.99 | 75.30 | 36.59 | -38.71 |
| Public `reserve-override list` | 31 | 66.18 | 7.25 | -58.94 | 69.97 | 8.25 | -61.73 |
| Public `ledger-span --ledger absent --results absent --state export.json --endpoint invalid` | 31 | 55.08 | 11.13 | -43.95 | 58.53 | 12.33 | -46.19 |
| Public `jev-ask --questions missing` | 31 | 49.07 | 7.02 | -42.05 | 51.52 | 7.44 | -44.08 |
| Installed `report-check --help` | 31 | 49.77 | 13.73 | -36.04 | 54.33 | 16.72 | -37.61 |
| Installed `report-check worker-report.json task-spec.yaml` | 31 | 56.05 | 13.48 | -42.58 | 61.21 | 14.83 | -46.38 |
| Installed `policy-check --json` | 31 | 56.59 | 13.23 | -43.36 | 63.75 | 14.49 | -49.26 |
| Installed `pick personal implement --json` | 31 | 90.39 | 20.64 | -69.75 | 104.76 | 27.34 | -77.42 |
| Installed `ledger-append ledger-record.json` | 31 | 58.26 | 23.46 | -34.80 | 59.73 | 23.90 | -35.83 |
| Installed `jev-ask --questions {}` | 31 | 67.89 | 15.01 | -52.88 | 70.34 | 15.56 | -54.78 |
| Installed `context-pack recall unit --task spec --item 42` | 31 | 114.65 | 26.94 | -87.71 | 132.47 | 29.54 | -102.93 |

Raw samples and nearest ranks are in the linked JSON. Pick p95 changed by −43.19 ms, with a paired bootstrap 95% interval of −46.61 to −40.55 ms (5,000 draws, seed 502). The prior pick tail increase did not recur. Synthetic child process latency cannot establish production performance.

## Preliminary scorecard

| Criterion | v9 | Blood only | Blood with new NanoBrain adapter | Evidence and reason |
|---|---|---|---|---|
| Workflow compatibility | Oracle | Incomplete | Unverified | 42/42 frozen cases per tested route and 16/24 standalone CLI processes. Eight hybrid commands, the downstream guard and raw differences prevent complete acceptance. |
| Latency on measured standalone paths | 4/5 | 5/5 | Unverified | Relative to itself v9 is 1.00. Worst observed candidate ratio across this table was 0.590 for pick p95. Scope excludes unported workflows. |
| Expected-document retrieval | Unverified | Unverified | Unverified | Existing HTTP responses are mocks and no labeled retrieval corpus was run. |
| Recovery | Unverified | Unverified | Unverified | Installer and ledger recovery tested. No complete outage, retry and restart matrix across three configurations. |
| Project and data isolation | Unverified | Unverified | Unverified | Process denials and filesystem guards were tested. No cross-project memory test or approved-payload verification yet. |
| Equal-weight overall | Unverified | Unverified | Unverified | All five measured criteria are required. |

No async enqueue, completion or retrieval overhead was measured. The adapter remains deferred until standalone parity. The timing rating is a diagnostic for this table only. It is not an overall product rating.
