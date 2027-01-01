# Legacy installation acceptance on MiniMac

This is a local rehearsal with synthetic projects. It exercises actual historical installers and installed writers, followed by the unmodified release executables. It does not run a real dispatch or test a live account. The historical commits are

| Source | Pinned Git object |
| --- | --- |
| main | `844e5a0427026e605097df9c1ef7f3b1f6049fee` |
| v9 | `39f3e3b432c0abaca352bc638798f39101717fdb` |

## Current result on 2027-01-01

[Integrated migration and restore 4ccf502d](4ccf502d.md) recorded 30 passes, 20 failures and 8 blocked checks on the frozen suite. Separate checks for the new source receipt, continuity and recovery recorded 36 passes and one line-limit discrepancy. Both real legacy pins retained new writes and restored the historical executable.

## Earlier build a556304b

[Packaging and reference lifecycle a556304b](a556304b.md) passed 17 lifecycle cases, three isolated build and verification commands, and four synthetic bundle checks. The current source installs Python only. Use the documented main pin for a future migration or start with the verified native package. Earlier recall failures remain recorded separately.

## Earlier build 61b118af

[Frozen integration 61b118af](61b118af.md) recorded 52 passed, 6 failed and 0 blocked under the established expectations. All failures required a search hit for metadata-only records. The new guide excludes them from recall. Six separate checks using the documented abstention behavior passed through migration and rollback, including offline service guidance. The original failures and prior results are retained.

## Earlier build 566775f0

[Preliminary main-based package 566775f0](566775f0.md) passed 58 executions with 0 failed and 0 blocked. Both commands now distinguish unsupported PR 10 installations, repairable supported checkouts and invalid manifests. Use the separate historical fixture source described in the report when the release lacks the old Git objects.

## Earlier build 1150cf24

[Build 1150cf24 migration and newer-pin eligibility](1150cf24.md) passed 30 frozen executions, two guide walkthroughs and four additional reinstall cases. The genuine newer PR 10 installation was safely refused, but its diagnostic gave no recovery action.

## Earlier build cb97470a

[Build cb97470a and shipped guide verification](cb97470a.md) passed all 30 requested executions and both additional offline rollback walkthroughs. A detached refresh can briefly keep the project busy after a successful append. Wait for it to finish before retrying rollback preview.

## Earlier build 3da4e6d0

**Use separate checkouts.** The [queue-enabled suite](final-3da4.json) passed 26 checks, failed 0 and blocked 0. The [prerequisite suite](negative-3da4.json) passed 4 checks, failed 0 and blocked 0. Both exited 0. Two no-endpoint checks occur in both suites. There are 28 distinct checks. Eight Python-denied fixture verifies passed. All 12 cases that independently confirmed server vectors recorded a minimum matching cosine of 1. The queue reported capacity 10000, healthy PostgreSQL and the local Ollama-compatible provider. All private services were stopped.

The release was `/private/tmp/cb-upgrade-check-txvru9tz/release`. The installer and memory provider both hashed to `3da4e6d021708c9f689dc8e9ae3daf3421d13b516cc6f5dec8dbd7413c651d09`. The installer shim hashed to `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9`. The release is an overlay on v9. Its base commit alone cannot identify its contents. The receipts list the 397-file digest and dependency hashes.

On each pin the release refused same-path plan and install with exit 2 and no project changes. The runner left its saved checkout offline, cloned the exact historical commit afresh from local history into the recorded location, ran historical verify and appended a third line. It then upgraded with the separate release, appended a fourth line there, rolled back and confirmed all four lines plus historical execution. This requires access to the recorded Git commit, its inputs, and the original path. The staged README, AGENTS and docs lacked the migration flags when inspected. The sequence below records the path exercised here.

## Compatibility matrix

| Scenario | 88cfe19d main | 88cfe19d v9 | 3da4e6d0 main | 3da4e6d0 v9 |
| --- | --- | --- | --- | --- |
| Separate checkout, default and optional rules | Pass | Pass | Pass | Pass |
| Private scoped backup, policy, pending task and repeated upgrade | Pass | Pass | Pass | Pass |
| New write, rollback, historical append and re-upgrade | Pass | Pass | Pass | Pass |
| Historical ID variant | Excluded `legacy-73` | Pass | Pass | Pass |
| Release verify with Python denied | Failed pick | Failed pick | Pass | Pass |
| Same-path behavior | False rollback success | False rollback success | Refused safely | Refused safely |
| Missing or changed old checkout and altered saved wrapper | Refused | Refused | Refused | Refused |
| Interrupted switch, forward recovery and reversal | Pass | Pass | Pass | Pass |
| Custom wrapper, extra tool, changed rule, mode, configuration and writer conflict | Refused | Refused | Refused | Refused |
| No configured endpoint | Refused | Refused | Refused | Refused |
| Serve-only under the new queue requirement | Accepted | Accepted | Refused | Refused |
| Per-document server vector proof | Unavailable | Unavailable | Confirmed | Confirmed |

### Prior results retained

- The original worktree candidate at `.scratch/candidate-7dds5fcp/toolkit` had native SHA-256 `9cbdf0542f93380f9b90590ad058ce24e64febc408967c6a8c8bd50a9aa08c46`. Exploratory runs of both historical installs with rules passed the side-by-side lifecycle with local vectors. Main's Python-denied verify failed at fixture:pick. No full matrix or server-vector claim for that build.
- The second release at `/private/tmp/cb-upgrade-check-_z86qi8u/release` had native SHA-256 `88cfe19d67f4a5b43d110dffd6d000447a450dd5f17f423e83876ecd783e7fd5`. [Initial full run](integrated.json) recorded 15 pass, 9 fail, 0 blocked. The failures were six Python-denied fixture:pick checks, two same-path false successes and one omitted main ID. The [focused rerun](queue-control-88cf.json) recorded 2 pass, 8 fail, 0 blocked, including acceptance of serve-only by both old-source migrations. The old provider rejected `serve-embeddings`. There is no positive queue evidence for that release.
- The [first queue run](queue-3da4.json) recorded 24 pass, 1 fail, 0 blocked. My test computed a source path without the v9 update event's required ` Progress update.` suffix. The actual scoped document and vector matched the complete summary with cosine 1. The corrected test includes the suffix for update events and still requires exact summary, source, document ID and workspace. No repository golden files were modified.

## Reproduction

Run from the repository root on macOS with Git, Python 3.11+ with PyYAML, sandbox-exec, and the offline Apple English sentence model. The temporary paths below were supplied for the run. For a later rerun use equivalent immutable staged Git clones containing both pins, and the same verified binaries. Do not point at a live project or database. The runner has no target or existing service option. Save new JSON separately to retain the original receipts.

```sh
Q=blood/qa_migration
B=/private/tmp/cbnb.Dm4ClOLZ
R=/private/tmp/cb-upgrade-check-txvru9tz/release
H=3da4e6d021708c9f689dc8e9ae3daf3421d13b516cc6f5dec8dbd7413c651d09
shasum -a256 "$R/native-bin/conductor-install" "$R/libexec/conductor-memory" "$R/bin/conductor-install" "$B/pg/bin/postgres" "$B/pg/bin/psql" "$B/nano-brain"
python3 -IB "$Q/run.py" --release "$R" --sha256 "$H" --pg "$B/pg" --brain "$B/nano-brain" --service queue
python3 -IB "$Q/run.py" --release "$R" --sha256 "$H" --pg "$B/pg" --brain "$B/nano-brain" --service serve-only --cases queue_required missing_service
python3 -IB "$Q/run.py" --release "$R" --sha256 "$H" --cases conflicts missing_service
```

The queue run invokes `sh blood/upgrade/instance.sh /private/tmp/cbnb.Dm4ClOLZ /private/tmp/cb-upgrade-check-txvru9tz/release/libexec/conductor-memory` itself. Do not start a second copy. It reads the new instance's printed directory, checks service identity, queue health and separate ports, then stops it and removes only the fixture it created. The control starts an independent serve-only process against a new socket-only database. A failed dependency blocks dependent cases while offline checks continue. Exit 0 means all selected cases passed, 1 includes failed assertions, and 2 without failures means a dependency blocked coverage.

For the earlier build, the two invocations below correspond to `integrated.json` and `queue-control-88cf.json`. They use the original local-vector contract. The second additionally applies the new negative expectation to the old release. Counts overlap. The initial full run predates the extra Python-denied probe on the historical ID case and used umask 077 throughout. The targeted rerun uses umask 022 for normal installs.

```sh
R=/private/tmp/cb-upgrade-check-_z86qi8u/release
H=88cfe19d67f4a5b43d110dffd6d000447a450dd5f17f423e83876ecd783e7fd5
python3 -IB "$Q/run.py" --release "$R" --sha256 "$H" --pg "$B/pg" --brain "$B/nano-brain" --service serve-only
python3 -IB "$Q/run.py" --release "$R" --sha256 "$H" --pg "$B/pg" --brain "$B/nano-brain" --service serve-only --cases normal in_place queue_required
```

## Safe upgrade and rollback sequence exercised

1. Stop writers and allow background indexing to finish. Keep the original pinned, clean checkout at its exact recorded canonical path `$OLD`. Place the release in a **separate** Git checkout `$NEW`. Keep both through rollback. Retain the recorded policy, OMP inputs and project path `$P`.
2. If an in-place pull already replaced the original toolkit, stop using the wrappers. Retain the changed checkout and user edits separately. Restore the exact pristine historical checkout at the original path before proceeding. A copied shim or a Git archive cannot establish historical execution. The rehearsal models path replacement with isolated clones and never issues a network pull.
3. On a synthetic project, verify the historical installation first. Supply the dedicated queue-enabled service's loopback port on first plan and install. Stop on any error and inspect the cause. The following commands are the tested sequence with fixture-specific variables.

```sh
"$OLD/bin/conductor-install" verify --target "$P"
CONDUCTOR_MEMORY_PORT="$PORT" "$NEW/bin/conductor-install" plan --target "$P" --upgrade-from "$OLD"
CONDUCTOR_MEMORY_PORT="$PORT" "$NEW/bin/conductor-install" install --target "$P" --upgrade-from "$OLD"
"$NEW/bin/conductor-install" verify --target "$P"
"$NEW/bin/conductor-install" plan --target "$P" --status
"$NEW/bin/conductor-install" plan --target "$P" --recall 'pending task'
```

4. For rollback after new writes, stop writers again and wait for the refresh to release the project lock. With both paths intact run

```sh
"$NEW/bin/conductor-install" plan --target "$P" --rollback-to "$OLD"
"$NEW/bin/conductor-install" install --target "$P" --rollback-to "$OLD"
"$OLD/bin/conductor-install" verify --target "$P"
"$P/.conductor-orca/bin/policy-check" --json
```

An interrupted swap was recovered by resuming the same command or running the rollback from the separate release. A missing or modified checkout requires restoring the pristine pin first. Keep the live ledger, configuration and private index in place. Restoring an old state snapshot would discard later writes. For an already switched same-path **88cfe19d** installation, the isolated recovery required running that build's rollback while still at the updated path, then restoring the original checkout there and verifying it. A `rolled_back` response alone was insufficient. No cross-version repair of that earlier installation by a later binary was tested.

## What was measured

- The runner clones from local Git objects, reproduces the shipped working tree in a private copy with its own hard links, checks file modes and bytes, and uses a private HOME and clean environment. All fixture commands run without external network access. Historical tools run with Python. Release verification runs both with Python available and with Python execution denied. Fixture smoke cannot establish live routing.
- The pinned tools install the wrappers and create the rows using their own `tests/fixtures/ledger-record.json` and installed `ledger-append`. No row carries `memory_summary`. A pending task retains its lineage and checkpoint. The fixture judge process is a bundled double. Its actual historical judge log, private files and account sentinel stay outside the summary corpus. The main-only `legacy-73` string is accepted by the historical writer and consumed by its ledger span reader. v9 also exercises its UUID update event.
- The harness compares files, ownership, permissions and symlink values, plus inode and modification time for read-only operations and authoritative state. It checks the scoped 0700 alternate, private 0600 copies, all seven old and new wrappers, optional rule links, and an unrelated rule. It verifies refusal for a held writer lock, custom wrapper, added file, changed rule, edited configuration, unsafe mode, missing or dirty old checkout and changed alternate.
- The active native launcher's digest must match the release binary. With native launch and native-bin execution denied the real old policy gate must still pass and match its original SHA-256. This control fails while native is active. Historical verify and a real old append after rollback test usability. The same-path test never counts a refusal as a successful upgrade.
- The queue test requires 512 finite nonzero local vector components per checkpoint and both server and local counts. It independently requests each scoped document and performs `/api/v1/vsearch` with the source tag. A match requires the same workspace, source, document ID, exact summary and collection with cosine at least 0.99. An unverified preview supplies no embedding evidence. The older serve-only tests prove only stored documents and local vectors.
- Interruption tests kill the actual installer after the toolkit symlink switches and before the manifest changes. Missing that window fails the case. Both resume and reversal use the public installer. Power loss remains untested.
