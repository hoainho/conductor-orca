# Frozen operator and recovery checks for 61b118af

MiniMac, 2027-01-01. **260/260 operator calls matched expectations. Recovery passed 13 of 14 checks, with one failure and zero blocked.** The separate recovery run made 65 CLI observations. The package can return ready and pass verification after an incomplete project restore. No performance run, final code review or release approval was performed.

## Incomplete project restore can pass

1. Run `python3 -IBu blood/ops_ux/frozen_lifecycle.py restore` from the repository root. It accepts no user project, database or port. It verifies the frozen package, extracts a private copy with its own Git metadata and prepares v9 and synthetic project fixtures.
2. In the matching restore stage the project has an approved document and a ledger entry, two current checkpoints and two SQL-confirmed server vector mappings. Status and verify succeed, and both items are retrievable.
3. The runner temporarily omits **only** the ledger in the disposable restored copy. `plan --target "$P" --status` reports exit 0, ready, eligible 1, local_vectors 1, server_embedded 1, embedded 1, pending 0 and failed 0. `verify --target "$P"` exits 0. The two checkpoint files and two independent scoped SQL rows are still present. The sole diagnosis is “Status check passed. Routing and dispatch remain untested here.”
4. The runner puts the exact ledger back before any more writes. After a second append, restart and offline rollback, both rows remain. The harness exits 1 after cleaning its own fixtures because of the omitted-ledger scenario.

**Impact.** The status counters cover records found in the current source files. A successful check cannot prove all intended history was restored. The same defect reproduced twice on the separate developer package. The guide recommends preserving history and rehearsing a matching restore, but provides no completeness inventory or working database commands. A verified pre-backup inventory should bind project path and revision, file list, content hashes, permissions, ledger length and tail, scoped source IDs and database archive hash. Compare these before enabling writers. On any mismatch, stop and preserve both copies for reconciliation. A recovery check should explicitly report missing expected sources. Extra vectors alone cannot reconstruct an authoritative ledger.

## Functional runs

| Frozen suite | Pass | Fail | Blocked | Outcome |
|---|---:|---:|---:|---|
| Protocol and model controls | 133 | 0 | 0 | 132 closed-stdin calls plus terminal status. Old or unknown provider and local profile, stale hits, missing server confirmation, partial uninstall and interrupted install covered |
| Real queue | 57 | 0 | 0 | 56 scripted and one terminal status. Verified scoped GET and vsearch, pending 1 → 0, confirmed pair 1 |
| Real serve-only negative | 2 | 0 | 0 | Queue capacity 0 refused plan and install with exit 3 |
| Linked guide | 49 | 0 | 0 | Four help calls, link checks, missing prerequisites, interrupted fresh recovery, main and v9 same-path refusal and restoration, side-by-side upgrade and rollback |
| Terminal discovery and contention | 19 | 0 | 0 | Six piped helps matched v9. Terminal help linked management. Busy 2 after append, then read-only plan, rollback and removal retained the ledger |

The previous [1150cf24 operator suite](EVIDENCE-1150cf24.md) used hf1. The new suite expects `apple-lexical-en1-vi-hf2`. The guide case with only an untitled ledger entry now requires `recall_status=no_informative_match` and null nearest even with successful indexing. The archive already contains the linked guide, so the test compares its bytes without replacing it. Dry-run handoff, Vietnamese notice, silent repeat, JSON and terminal behavior passed. No notices or real dispatch were sent. Server per-document model labels remain unverified.

The [developer recovery report](RESTORE-4363bb3d.md) lists the 14 acceptance checks, exact PostgreSQL commands and independent developer run fingerprints. All 14 were repeated on frozen Git content. All outcomes agreed. The successful database operation used **pg_dump and pg_restore in a separate lab procedure**. The installer has no data restore command. Each trial created a new empty private cluster without TCP. The restored project used the original canonical path and a new copy of the data. The original project and stopped source cluster were held separately and checked for unchanged bytes, ownership, modes and links. The saved service port was rebound sequentially after confirming shutdown. There were no shared active instances.

| Frozen observation | CLI and independent evidence |
|---|---|
| Stale document revision | Status 2 requested original inputs and review. Verify 1 |
| Database before ledger append | Status 1, verify 1, recall 1 with no hit. Two local vs one server, pending one, failed zero. Advice asked for verification without diagnosing the missing database row |
| Missing local checkpoint | Status 1 and verify 1. One local vs two server, pending one, failed zero |
| Matching archive | Two eligible records, two current 512-component checkpoints, two server mappings and two distinct SQL vector IDs |
| Missing project ledger | **Failed** as detailed above |
| Additional append, duplicate handling and restart | Three distinct scoped documents and three confirmed vectors. One duplicated document suppressed. Repeated maintenance added zero documents and vectors. Both titled events and the current document survived restart. The English negation was retained |
| Second workspace | One record and vector throughout. No project A results in the scoped project B check. Project B files were unchanged |
| Offline recovery | With services stopped and network denied, status 3 and verify 1. Rollback plan, approved rollback and original v9 verify all exited 0. Later ledger rows, synthetic preferences, 0640 file, 0700 hook and independent copies were preserved |

The final original, stale-revision, missing-row and matching service roots were respectively /private/tmp/cbnb.NkXB4du7, /private/tmp/cbnb.SYstCnxQ, /private/tmp/cbnb.CTZNI9Bo and /private/tmp/cbnb.oFOuFdD1. They used service port 63046 sequentially and provider ports 63047, 64777, 65016 and 65385. The matching instance underwent a full stop and restart. Functional queue, negative, guide and busy service ports were 61192, 63048, 63387 and 49890. All test services stopped and their disposable roots were removed. The first frozen restore diagnostic stopped before restoration because a private archive-directory assertion caught inconsistent test paths. A corrected full run used the same private root for archive creation and recovery. Aborted attempts are excluded.

## Identity and replay

The SHA256SUMS manifest verified 292 entries including toolkit.tar. Both the source and unpacked private toolkits resolved to Git `61b118af88c4d0ac9758e32be0d4a5139fa918cd`, tree `74c9207d64f3584a6000b929793b2e7ee98ef1c6`. The runner checked the [same pinned PostgreSQL, NanoBrain, launcher and provider inputs](RESTORE-4363bb3d.md) independently for the frozen run.

| Input | SHA-256 |
|---|---|
| /private/tmp/cbnext.eyeTFReL/frozen/SHA256SUMS | 80ca4189760f95e41bc3e94d734c6ce1215f57b96c5367cb6e69219deb787e72 |
| toolkit.tar | 495361935e23334ebb7685777033dc9eae452a3c032651008f7455cf2caf0f67 |
| native-bin/conductor-install and libexec/conductor-memory | 4363bb3d65a048e19447b3639995e0470268048f1db6da83159803ae664fbfe9 |
| bin/conductor-install | 1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9 |
| docs/blood-upgrade.md | 3a02dfc0c8bf19575c4bf439ae1b364732db97ee63f2192b925ed7f1fab8b268 |
| blood/ops_ux/ops_status.blood | 9d3cd3954c547440c2917babafde010c5d4b2a5165c583ee0c43a0fbb4f0f8ac |
| frozen_lifecycle.py | f54b61bbcfdbe20894e2f736d749a63f3bc45b700d1a83253b31de78893142b0 |
| comparison/frozen_run.py | 4887add57be5edb26f90b7b6f663f3e9e9372c920cd850e839a39d37423994ae |
| Earlier revision dump, 87,694 bytes | f37491c2e4daa2d7f79f56e0aa43756cbb247ffb90057149a09a383c2f7027e5 |
| Before append dump, 96,567 bytes | 0dea409470bd4a4bcd41dc20824b6e3ce01a7abb21fd141d908068c5b123eb8e |
| Matching dump, 109,686 bytes | ff703fca4354adccca52b5a7c95e50ee4361d4b363866d81fc7fe179e72f7c89 |

Use the four portable operator tests listed in [the prior manifest](EVIDENCE-1150cf24.md), plus restore_check.py, frozen_lifecycle.py, the pinned instance.sh, the two historical Git objects and the read-only release and database tools.

```sh
Q=blood/ops_ux
for suite in protocol queue negative guide busy
do
  python3 -IBu "$Q/frozen_lifecycle.py" "$suite" || exit 1
done
python3 -IBu "$Q/frozen_lifecycle.py" restore
```

## Dedicated comparison later

Input preflight and **one untimed synthetic plan, install, verify and append per arm** passed, including a confirmed untrusted recall on the frozen release. No benchmark samples were taken. The old comparison expected a match on an untitled record. A new adapter assigns the identical synthetic title “Task outcome” to all arms and records its SHA-256 `fab165505eed38ac7dedb28dd863459dd0ae792ca2e50b3093bdcfba107c2189`. The frozen package has different internal model identifiers in omp.yml, ledger-record.json and policy/providers.json. All arms receive the same external v9 policy, OMP and titled ledger inputs. Both sets of hashes are saved. Each verify still uses its own bundled self-tests. Interpret verify as setup cost. Preserve historical measurements separately.

Completed preflight commands were `python3 -IBu blood/ops_ux/frozen_lifecycle.py preflight` and `python3 -IBu blood/ops_ux/comparison/frozen_run.py --check`. The dedicated command below is pending an idle MiniMac with no concurrent measurements, the immutable archive and the retained inputs listed in [the comparison report](comparison/BAO-CAO.md). The remaining workloads, 3,314 planned observations and scoring evidence are unverified on this candidate.

```sh
python3 -IBu blood/ops_ux/comparison/frozen_run.py --dedicated &&
python3 -IB blood/ops_ux/comparison/score.py blood/ops_ux/comparison/final-61b118af.json
```

No held-out queries, production data, real user configuration, paid services or other workers' active instances were used.
