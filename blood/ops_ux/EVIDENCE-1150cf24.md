# Operator retest on 1150cf24

MiniMac, 2027-01-01. **260 CLI calls passed, 0 failed and 0 blocked in completed runs.** The count includes repeated checks and expected nonzero exits. This functional rehearsal has no performance or release rating. Earlier results remain in [EVIDENCE-cb97470a.md](EVIDENCE-cb97470a.md) and [EVIDENCE.md](EVIDENCE.md).

| Suite | Original checks | Added checks | Observations |
|---|---:|---:|---|
| Protocol double with native embedding | 116 | 17 | 132 closed-stdin calls and one terminal status. Exact v9 dry-run handoff, JSON, Vietnamese quota notice and silent repeat. |
| Private NanoBrain with real queue | 57 | 0 | 56 scripted calls, one terminal status. Pending 1 → 0, local 1, server 1 and confirmed 1. Scoped GET and vsearch matched the document and score ≥0.99. |
| Private serve-only | 2 | 0 | Queue capacity 0. Fresh plan and install exited 3 without installation. |
| Linked guide and interrupted fresh install | 49 | 0 | Three links resolved. Missing inputs exited 3. Pending install exited 5. A direct retry exited 2. Uninstall, plan, install and verify succeeded. |
| Ordinary help and post-append rollback | 0 | 19 | Six piped helps, one terminal help, twelve lifecycle calls. |

**Discovery.** Ordinary terminal `--help` links to `--help-management` and `docs/blood-upgrade.md`. Piped top-level, plan and install help matched v9 exactly and omit that link. The guide runner's “standard help advertises management: False” refers to captured pipes. A user reading logs needs the separate management help or the guide. A standalone status verb still exits 64. Use `plan --target "$P" --status`. Human and scripted status agreed.

**Server truth.** Fresh plan returned null server count and unverified check. With one local vector, missing, wrong-ID, stale-path, changed-snippet and low-similarity search hits never confirmed recall. Pending work reported pending 1 and failed 0. The extended protocol fixture returned obsolete and null labels in doctor and stats. Status exited 3 and verify exited 1. Stale or individually missing local model and preprocessing fields gave 2 and verify 1. Restoring the original checkpoint and provider metadata restored ready status. Even a successful real search reported `stored_model_label=unverified`. This API cannot attest to a stored per-document model label. The artificial label cases exercised the protocol and private checkpoint only.

**Preservation.** Both historical revisions passed separate-checkout migration, interrupted manifest exchange, rollback, historical verify and removal. Replacing the active checkout in place refused with 2. Preserve all edits offline, restore the exact old revision at its recorded path, verify there and use a separate package. A conflicting wrapper survived partial removal with 4. Fresh recovery retained state and index. On a real v9 migration, immediately after one installed append, rollback plan returned 2 with “project busy; retry after current maintenance”. After two seconds the read-only plan succeeded. Status showed a snapshot and one confirmed embedding. One approved rollback, historical verify and uninstall retained the exact ledger bytes. No mutation was retried. Busy timing is scheduling-dependent. The test fails if it cannot reproduce contention. The automatic snapshot covers installer files. No full external data backup, database restore, real dispatch, reserved input, production or guest-account acceptance was attempted. The legacy test adds a network deny to a profile with a loopback exception, so it alone cannot certify complete loss of connectivity.

## Portable functional files

| Relative path | SHA-256 |
|---|---|
| blood/ops_ux/communication.py | 1a5f342e91689466e668f15f334752b980f2700691ce036b51cfea03b628b466 |
| blood/ops_ux/operator_check.py | eb4ae422f0d90cb92d3089a9f54802d7e0b696537b27940f75155af803e0da49 |
| blood/ops_ux/queue_check.py | c0aec3c7a6df1f70c95177d5540414881e066db491827f5854a2c401c4a2a4ba |
| blood/ops_ux/guide_check.py | 57943165ce7aa43904b26454d3fefeb10af31f5b7de99dbbc57d2391c123d106 |

Separately supply the project launcher `blood/upgrade/instance.sh` (d182e2adf67e4e769ad51d0d552c8462ef412b9265cf75aa192fe8ec8bebfefa), Git objects 39f3e3b432c0abaca352bc638798f39101717fdb and 844e5a0427026e605097df9c1ef7f3b1f6049fee, the package, isolated service binaries and Darwin test environment. Keep `blood/ops_ux/ops_status.blood` separate. Its unchanged SHA-256 was 9d3cd3954c547440c2917babafde010c5d4b2a5165c583ee0c43a0fbb4f0f8ac.

| Verified input | SHA-256 |
|---|---|
| native-bin/conductor-install, libexec/conductor-memory | 1150cf247c713c24d6f0ae07a4bb06383c3bbe743d2c44b99f93d61d08e0dc13 |
| bin/conductor-install | 1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9 |
| docs/blood-upgrade.md | d1e8a50c3241839941b43c1c3db8ea7c8bd28be0beb499b83c602f1e6ce76c33 |
| pg/bin/postgres | f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d |
| pg/bin/psql | 95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7 |
| nano-brain | 40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae |

## Replay

Use fresh private paths for every replay. The service launchers run in separate foreground terminals. Use the newly printed directories for D and N. The regular and negative test roots were /private/tmp/cbnb.VCEur4h2 (63529, 63530) and /private/tmp/cbnb.AdfEsbTO (64569, 64570). Each had its own home and private PostgreSQL Unix socket. Only the pinned service inputs and release were shared read-only. Both launchers exited 0 after interrupt, both databases logged shutdown, no postmaster PID files remained and both pairs of service PIDs were gone.

```sh
R=/private/tmp/cb-upgrade-check-9r3eb7de/release
P=/private/tmp/cbnb.Dm4ClOLZ
Q=blood/ops_ux
umask 077
w=$(mktemp -d /private/tmp/ops-1150.XXXXXXXX)
t="$w/release"
mkdir "$t"
(cd "$R" && tar cf - bin native-bin libexec config/routing-rules.json AGENTS.md README.md docs/install.md docs/blood-upgrade.md tests/fixtures/omp.yml tests/fixtures/ledger-record.json tests/fixtures/worker-report.json tests/fixtures/task-spec.yaml tests/fixtures/bin tests/fixtures/policy rules/ttsr) | (cd "$t" && tar xf -)
shasum -a 256 "$t/bin/conductor-install" "$t/native-bin/conductor-install" "$t/libexec/conductor-memory" "$t/docs/blood-upgrade.md"
python3 -IBu "$Q/operator_check.py" "$t"
sh blood/upgrade/instance.sh "$P" "$R/libexec/conductor-memory"
sed 's|"\$P/nano-brain" serve >|"$P/nano-brain" serve --serve-only >|' blood/upgrade/instance.sh > "$w/negative.sh"
sh "$w/negative.sh" "$P" "$t/libexec/conductor-memory"
python3 -IBu "$Q/queue_check.py" "$t" "$D"
python3 -IBu "$Q/queue_check.py" "$t" "$N" --serve-only
python3 -IBu "$Q/guide_check.py" "$t" "$D"
python3 -IBu "$Q/operator_check.py" "$t" --busy "$D"
```

The original protocol double stopped at the new doctor GET with exit 3. The first extension assumed a non-null memory object on rollback plan. The corrected extension checks labels on memory objects and preserves the historical tests. Aborted diagnostic runs are excluded. Original fixture root was /private/tmp/ops-1150.lNco3of0. The private copies were disposable.
