# Conductor v9 → anomalyco/Blood, kiểm chứng cục bộ ngày 01-01-2027

**Chưa thể thay v9.** Đã chuyển thêm bốn lệnh, nâng tổng số lên 20/24 lệnh không liên kết CPython. Bảy wrapper trong dự án thử nghiệm gọi được chương trình Blood. Bốn lệnh còn chạy nghiệp vụ Python và Claude guard do Conductor quản lý vẫn cần Python. Hai lần dựng sạch cho cùng mã băm của cả 24 chương trình và launcher. Không triển khai, không gửi dữ liệu thật, không gọi nhân sự hay dịch vụ đang hoạt động.

Kết quả ban đầu có thêm 336 ca lỗi khi chạy bản phát hành trong môi trường bị giới hạn. Chỉ khi thay bộ tra thư mục tài khoản bằng bộ thử nghiệm trong bản dựng riêng thì toàn bộ 1.555 kết quả mới trùng với v9, bao gồm cả bốn lỗi có sẵn và một ca bỏ qua. Chưa đủ bằng chứng chấp nhận bản phát hành. NanoBrain chưa được tích hợp thêm và chưa có điểm tổng hợp ba cấu hình.

[All changed files, absolute paths](files.txt) · [build and source manifest](manifest.json) · [second clean build](rebuild2.json) · [evidence checks](verification.txt) · [35 paired timings](performance.md) · [frozen plan](../PLAN.md)

## Eight business services under review

| Service | Actual execution and evidence | Outstanding dependency or limit |
|---|---|---|
| report-glue | [Blood](../standalone/glue.blood) plus glue_groups, glue_layout and glue_facts. [46/46 direct and 46/46 public](glue_cases.txt). Input isolation, fact checks, grouped order, private files, debug output, dry-run, synthetic OMP stream, failure and fallback. [Initial three mismatches](glue-before.txt) concerned JSON order. | OMP remains an external provider when requested. Build reads declarative patterns and templates with [glue_data.py](../glue_data.py). No provider network. |
| model-route | [Blood](../standalone/model_route.blood), routing and route_history. [46/46 controlled comparisons](route.txt) include 18 exits 0, 19 exits 2, eight exits 4 and one exit 11. Tested audit file modes, owner escalation, invalid judge, policy, repair and history. [First run](route-before.txt) caught an invalid tag element. | Production uses the real UID account directory. Its valid protected writes remain unverified. Only the disposable test build substitutes a confined directory. An authorized external judge still needs its configured Python runtime. |
| observer-run | [Blood](../standalone/observer_run.blood), run_meter and run_usage. [24/24 on each route](run_cases.json) cover child arguments, journal, duplicate, malformed, status, signals, denial, resume, Claude and failed ledger writes. One additional [real 30-second poll per side](meter.json) stopped a synthetic child with reason devin_seat_stopped and exit 17. | Uses POSIX spawn/wait and signal bindings, configured child, local usage and optional system SQLite CLI. Logs and run IDs compared after clock and UUID normalization. No real worker or provider. |
| conductor-install | [Blood](../standalone/install_cli.blood) plus install_paths, install_manifest, install_apply, install_check, install_verify and install_detect. [22/22 per route](installer_service_cases.json) compare exit, structured result, file contents and modes under two explicit controls below. All five subcommands, refusal, pending record, uninstall, recovery, tamper, rules and rehearsal. [81 installer tests](checks.txt) passed on final replay. | Git, toolkit clone, policy, OMP config, optional provider dependencies. Routing tested in rehearsal only. Original raw wrapper assertion remains red. |
| quota-gate | Hybrid, still loads CPython and conductor_orca/quota.py. [Preview timing](paired.json), [CLI errors and threshold checks](checks.txt). The controlled unittest run includes 10 quota CLI cases. | Port provider parsing, pacing, reserve, credential metering, lock, notice outbox, retry and ambiguous delivery together. quota-alert is a separate command. |
| route-decision | Hybrid, conductor_orca/route_decision.py. [16 storage-only tests](receipts.json) on [staged Blood](../receipts/receipt_storage.blood) compare bytes, links, mode, digest, refusal, crash boundary, expiry, preview and replay. Six contenders produced one success in each event-reservation, locked-use and atomic-use race in both versions. | No standalone authorization. Owner and delegate event validation, binding, lineage, index verification and predecessor checks still need the full implementation. The test driver cannot be reached from the installed toolkit. |
| dispatch | Hybrid, conductor_orca/dispatch.py. [CLI errors and 399 route/error comparisons](checks.txt). [Release](release.json) passed 63/398 dispatch cases, [fixture account](account.json) 398/398. | Real orchestration, quota, evidence and launch transaction still require CPython. No real dispatch. Isolated receipt tests only cover the file transaction. |
| disk-gc | Hybrid, conductor_orca/disk_gc*.py. Across the three disk modules 68 tests passed, three failed and one errored on each side. Four separate [process-table controls](checks.txt) passed per side. | Inventory, references, staged deletion, approval and reclamation still depend on Python. No host cleanup or live process queries. |

The installed Conductor-owned Claude guard still calls `python3 -I …/conductor_guard.py pre`. The Blood installer preserves that command and any explicit external guard. [Integration results](guard.json) show the synthetic external block, malformed JSON refusal, allowed read, denied out-of-scope write and 0600 audit on both routes and v9. Python denial prevents the existing guard from running. [Staged flag storage](../guard/flag_writer.blood) and [seen state](../guard/flag_state.blood) passed [16 isolated comparisons](flags.txt), including concurrent-safe file primitives, redaction, hard links, symlinks, confinement, mode tightening, 500-key eviction, 50-session retention and malformed-state recovery. The flags test compares refusals and resulting state, without claiming identical error prose. Rule evaluation, shell analysis, checkpoints and post-event lifecycle still use the original guard. Neither staged driver is in the release command table.

## Remaining sixteen standalone commands

[Direct](isolated.txt) and [public](public.txt) observations matched. [Additional checks](checks.txt) identify fixture-only transports and unmodified CLI calls separately. Each command in the [release smoke](no-provider.json) matched v9 help and left the fixture unchanged with no Python interpreter or provider shim on PATH.

| Command | Paired evidence and external requirements |
|---|---|
| report-check | 13 frozen observations, nine JSON and eight UTF-8 diagnostics, 14 Git cases with index checks. Git needed for repository inspection. Separate 2,000 seeded patches. |
| policy-check | 12 cases using policy files and OMP configuration. |
| new-profile | Five reads plus apply, duplicate, rollback and recovery against the temporary policy directory. |
| alias-guard | 11 cases using local Git, aliases and synthetic pre-push input. |
| install-pre-push | Three tests of file mode, conflict and force in disposable Git repositories. |
| quota-alert | 11 reads and 11 state transitions. Retry 5/0/1, ambiguous 5/1 and interrupted 1. File or external OMP usage and optional sender, all synthetic. |
| pick | 24 synthetic cases using policy, OMP, Orca and external Python status. Separate real-script results below. |
| ledger-append | Three reads and 12 transitions including damaged tail, confirmation and correction. Ledger plus optional Git. |
| reserve-override | 13 cases with synthetic paginated owner lookup, replacement, permissions and symlink refusal. |
| jev-ask | Five core checks plus separate trusted Python judge calls. Ledger and optional export. |
| ledger-span | Four direct checks. Separate transport fixture with 66 ordered payloads and checkpoint failure/recovery. |
| observer-scan | Ten local metadata and collision cases. Session body reads denied. |
| session-report | 17 original tests with 20 report comparisons. Two v9 ledger setup calls. Local session and ledger data. |
| observer-check | Local Phoenix, journal and optional read-only SQLite metadata. Fixture endpoint and cursor failure checks. |
| context-pack | Existing v9 HTTP recall and optional judge scoring. Temporary loopback test double, missing configuration, scored, empty, malformed and bounded output. |
| install-claude-hooks | [21/21 per route](claude_cases.txt) including raw backup, settings, modes, symlinks, conflict and rollback. The installed guard has its own Python dependency. |

The seven installed tools are alias-guard, context-pack, jev-ask, ledger-append, pick, policy-check and report-check. [45 comparisons](checks.txt) include installed calls and the two context-pack paths. [No-provider failures](no-provider.json) returned 2 for pick and 1 for jev-ask. The supplied executable script did not run directly. The denied suite uses a shell test double named python3 limited to the configured synthetic judge or status operation. Negative controls deny both real interpreters, .py, .pyc and a libpython probe. [Separate integrations](external_cases.json) use actual trusted mode-0600 Python scripts, including three original non-executable cases and nine direct/public cases for success, invalid output, missing file, timeout and refusal. [Ten installed comparisons](installed-external.json) also matched argv, interpreter, output, error, failure, recovery and recorded state. No chmod of a configured script or interpreter fallback.

## Compatibility and release risks

* The original v9 HEAD is 39f3e3b432c0abaca352bc638798f39101717fdb. The original tracked tree and frozen expectations remain intact. The release and direct frozen suites each passed 42/42 across seven groups. Help and usage matched 38 and 24 cases per route. Workflow replay matched 48 observations per interface, including hybrid commands. Unittest totals include direct Python imports, test drivers and hybrid routes. They cannot establish native execution. Nine push/merge-dependent tests were excluded in [the runner](../regression.py). Docker was skipped.
* [Raw final regression](release.json) selected 1,555 identical IDs over 46 modules. v9 returned 1,550 passes, three failures, one error and one skip. The release returned 1,214 passes, 337 failures, three errors and one skip. The 336 additional nonpasses comprise 335 dispatch cases and one quota CLI case. The original fixture monkeypatches Python pwd.getpwuid. Native exec uses the system UID directory and the sandbox prohibits access to user workspaces. [Disposable account build](../fixture_account.py) substitutes that lookup only for a canonical path below its own temporary root. [Controlled result](account.json) matched v9 for every ID and outcome. The production binary has no account override. There is no safe evidence here for a successful release write into a real account. Preserve the denial. A separate disposable OS user or VM is needed for that acceptance test.
* [First release](regressions.json) and [first controlled run](controlled-before.json) showed 22 extra installer mismatches, fixed by preferring an exact option over an abbreviated flag and matching writable temporary directory selection. The remaining shared three failures and one error involve process inspection in disk tests. A synthetic process-table control passed all four on each side. Synthetic mixed health data yielded 1/3 first-pass acceptance, 1/1 Jev agreement and exit 2 for bad duration. The separate health reader is Python tooling. No operational workspace was invoked.
* [YAML before](diagnostics-before.json) matched four of 12 final messages. [After](diagnostic_cases.json) both routes matched 12/12 final messages including class, mark, location, output and exit. Full stderr matched 0/12 because v9 includes Python stack frames. For reported paths, v9 iterates a set in conductor_orca/report.py. Sixteen repetitions per route produced 14 v9 orders per route, compared with stable candidate order. Raw ordering matched 0/16 per route. All five distinct path values and all surrounding findings matched in 16/16 per route. Only the contiguous set-derived range is compared as a multiset. The original raw comparisons remain visible for two path-order differences and four traceback differences. These are observable differences.
* [Original installer snapshot](install-original.txt) fails at observation 1 on seven wrapper bodies and their manifest digests. [Controlled comparison](../wrapper_control.py) verifies exact templates and digests before mapping only those implementation bytes, then matches 9/9 observations per route. Separately, detect names Blood and libyaml in place of python and PyYAML. [The fixture](../installer_service_cases.py) asserts each literal before comparison. This prerequisite message is a visible difference. [Git repack repeats](snapshot.json) passed 6/6 pairs in each of default, foreground and disabled modes. [Object traces](objects.json) show unchanged counts on this run. The [original variability](../independent/snapshot-original.json) remains historical evidence.

## Timings and rating boundary

[Full table](performance.md) covers 1,595 measured pairs in 35 fixture rows. Each pair alternates the starting implementation on the same host. Includes fresh process startup, launcher, synthetic children and completion. Times are milliseconds, nearest-rank p50 and p95. These results describe these fixtures only.

| Command and fixture | n pairs | v9 p50 → candidate | v9 p95 → candidate |
|---|---:|---:|---:|
| [pick](pick.json) | 201 | 114.21 → 64.69 | 136.28 → 80.04 |
| [quota-alert stub](alert-stub.json) | 201 | 66.05 → 24.05 | 80.39 → 31.40 |
| [report-check](report.json) | 201 | 36.04 → 5.46 | 38.29 → 6.20 |
| [32-path Git report](report-git.json) | 31 | 342.89 → 53.64 | 354.56 → 59.09 |
| report-glue dry-run | 31 | 30.64 → 5.74 | 31.41 → 6.88 |
| observer-run with /usr/bin/true | 31 | 77.86 → 21.69 | 81.30 → 23.00 |
| conductor-install plan with rules | 31 | 88.66 → 38.32 | 95.54 → 44.61 |
| model-route fixture account and synthetic judge | 31 | 67.29 → 14.72 | 69.46 → 15.08 |

Pick p95 fell by 56.24 ms. Paired bootstrap 95% interval −59.07 to −53.64 ms, 5,000 draws with seed 502. The earlier tail increase did not recur. The first three paths use six warmups. Git and [rotation](paired.json) use two. [Other paths](paths.json), [installed wrappers](installed.json) and [service cases](service-cost.json) use three. Installed timings include sandbox startup on both sides and interpreter denial on the candidate. Public provider fixtures may use Python externally. Git uses one batch in Blood versus 32 show calls. The four-service timing driver uses a temporary account for model-route and a trusted synthetic Python judge. The released program is used for the other three. The original compiler status line was split into [service-build.txt](service-build.txt) before parsing service-cost.json. The replay now sends that line to stderr. The rotation includes hybrid quota-gate. Startup, rejection and successful workflow timings are labeled separately in the full table.

The [five equally weighted criteria and 1–5 thresholds](../PLAN.md) predate these runs. Four internal Python services, the internal guard, and the release account gap prevent the approved next phase. There is no new adapter in this build. The original context-pack HTTP fixture is a mock. It provides no evidence for actual NanoBrain persistence or recall. No star score, three-way gain or token saving is inferred.

| Criterion, weight 20% each | Unchanged v9 | Blood candidate | Blood plus new NanoBrain adapter |
|---|---|---|---|
| Workflow compatibility | Oracle, shared regression failures retained | 42/42 frozen on each route, 20/24 standalone, release acceptance incomplete | Unverified |
| Latency | Measured comparator | Two-way samples above, missing standalone paths | Unverified, including enqueue overhead and time to durable recall |
| Retrieval F1 at five | Unverified | Unverified | Unverified, no labeled corpus or real local index |
| Recovery | Partial fixtures | Partial fixtures, including interruption, rejected notices, retry and replay | Unverified, no outage or restart run |
| Project and data isolation | Partial fixtures | Temporary-state and denied-path checks only | Unverified, no cross-project, payload or duplicate-delivery test |
| Overall | Unverified | Unverified | Unverified |

## Reproduce without previous scratch state

Darwin 27.2.0 arm64, Apple M5 Pro, 15 logical CPUs, 64 GiB, Apple Git 2.54.0, Apple clang 21.0.0, Python 3.12.0 for build, oracle, tests, external Python scripts and the remaining hybrid services. Blood 0.0.29 (#c8e66b85, store #0a10e4f8), static libyaml 0.2.7 and PCRE2 10.50. The [build log](build.txt) includes compiler checks and 5/5 selected tests, plus linker warnings for macOS 27 objects with a 15.0 deployment target. Other OS versions, Intel and Linux are unverified. Use the pinned arm64 compiler archive with SHA-256 f9d08c66232ecf20ac9b57653e9556fd1f21e956e72cae2ba7cf829e303e7e86. The archive is an input, not bundled. Local library headers and archives are fingerprinted in manifest.json. The health reader uses git archive of local revision 8a09b0b7dd936f0db18eaed49a3811cc3d7f5b2f without entering another checkout.

Run at the repository root, providing the archive at the indicated path. [Rehearsal script](../rehearse_services.py) creates a fresh private clone, detached at the frozen v9 revision, and isolated temporary projects. Logs go to a newly printed directory. The [second clean replay](rehearsal.txt) exercised the default suite with the expected original snapshot failure. The newest no-provider, installed-external and receipt drivers were run separately, as were the optional regression, meter and timing phases. They are included in the script for future full runs. Exact commands for the individual benchmarks and targeted checks follow.

```sh
python3 -IB blood/check_services.py
python3 -IB blood/rehearse_services.py .scratch/blood.tar.gz --regressions --meter --timings

# Or rebuild once, then select tests. Use a fresh output path.
set -e
OUT=$(mktemp -d "$PWD/.scratch/service-replay.XXXXXXXX")
python3 -IB blood/rebuild.py .scratch/blood.tar.gz >"$OUT/paths"
W=$(head -1 "$OUT/paths")
C=$(tail -1 "$OUT/paths")
python3 -IB blood/independent_manifest.py "$W" "$C" >"$OUT/manifest.json"
for test in standalone_cases route_cases flag_cases receipt_cases; do
  python3 -IB "blood/$test.py" "$W" >"$OUT/$test.log"
done
for test in public_cases routes_cases glue_cases claude_cases diagnostic_cases external_cases installed_external no_provider_cases guard_integration installer_service_cases run_cases; do
  python3 -IB "blood/$test.py" "$W" "$C" >"$OUT/$test.log"
done
python3 -IB blood/run_cases.py "$W" "$C" --slow >"$OUT/meter.json"
python3 -IB blood/maintenance.py "$C" >"$OUT/objects.json"
python3 -IB blood/snapshot_pairs.py "$C" >"$OUT/snapshot.json"
for i in 0 1 2 3 4; do
  python3 -IB blood/regression.py . "$i/5" >"$OUT/v9-$i.log" 2>&1 || test "$?" = 1
  python3 -IB blood/regression.py "$C" "$i/5" >"$OUT/release-$i.log" 2>&1 || test "$?" = 1
  python3 -IB blood/regression.py "$C" "$i/5" . --fixture-account "$W" >"$OUT/account-$i.log" 2>&1 || test "$?" = 1
done
for side in release account; do
  python3 -IB blood/service_results.py "$OUT"/v9-*.log -- "$OUT"/"$side"-*.log >"$OUT/$side.json"
done
for mode in pick alert-stub report; do
  python3 -IB blood/pickbench.py "$C" --public --case "$mode" >"$OUT/$mode.json"
done
python3 -IB blood/gitbench.py "$C" >"$OUT/report-git.json"
python3 -IB blood/compare.py "$C" --samples 31 --public >"$OUT/paired.json"
python3 -IB blood/pathbench.py "$C" >"$OUT/paths.json"
python3 -IB blood/wrapper_bench.py "$W" "$C" >"$OUT/installed.json"
/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' python3 -IB blood/service_bench.py "$W" "$C" >"$OUT/service-cost.json"
```

There is no repository Harness marker, schema directory or scripts/bin/harness-cli here. No matrix or story gate is claimed. The pinned checkout, captured outcomes and scripts are the local evidence. Historical ledgers and expectations from the earlier runs are kept separately. No compiler limitation is claimed for the remaining business logic. Next integrate fully verified receipt handling and quota transitions before dispatch, and complete guard evaluation and disk retention independently. Do not enable the adapter until the remaining internal paths have passed. For rollback, keep using the untouched v9 toolkit. Uninstall any temporary rehearsal from its original candidate checkout before moving it, retaining state and user changes. No production rollback is needed.
