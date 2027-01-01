# Frozen operator and recovery QA · 4ccf502d

MiniMac, 2027-01-01. **The previous missing-ledger failure is fixed in the tested cases.** The installer rejected simultaneous loss of the ledger, index and receipt on both fresh and upgraded projects. There was no false ready response in the tested partial or mismatched restores. The first response to an interrupted upgraded uninstall still needs clearer guidance.

| Group | Pass | Fail | Blocked | Counting unit |
|---|---:|---:|---:|---|
| Original operator coverage | 260 | 0 | 0 | CLI invocations, including deliberate nonzero exits |
| Logical restore | 14 | 0 | 0 | Original recovery scenarios, 65 CLI observations including probes |
| Cold backup and restore | 1 | 0 | 0 | Complete coordinated physical recovery from the packaged guide |
| Partial cold restores | 8 | 0 | 0 | Distinct sets of omitted files on a fresh native install |
| Upgraded installation | 2 | 0 | 0 | Triple loss and interrupted uninstall with successful resume |
| Untimed comparison preflight | 3 | 0 | 0 | Configurations, each with five setup and eleven paired commands |

Do not pool these denominators. The uninstall finding below concerns communication quality. The recovery itself passed. [Private raw outcomes](raw-4ccf502d.json) retain the successful runners’ output, exit codes, tool fingerprints and explanations of aborted fixture diagnostics. The runners record only safe command names, counters, outcomes and synthetic diagnostics. Project data, status payloads, backups and credentials are excluded.

## Identity

Read-only input `/private/tmp/cbrecovery.jztygdql/corrected/frozen/toolkit`. Git resolved to `4ccf502dd8efea161ee434bd1cf34797230ec6c5` with tree `08fb45fc3d0f540fd851b2b74aec29594a14ea90`. The requested base `844e5a0427026e605097df9c1ef7f3b1f6049fee` passed the ancestry check. The direct parent is `ec50c3f3b941ff154944c4035de038700083afec`. All 305 SHA256SUMS entries matched, including toolkit.tar. The runner also verifies the release metadata against the actual files, checks the tree and base, and repeats the manifest checks on the extracted private copies. No candidate command ran from the shared input.

| Component | SHA-256 |
|---|---|
| native-bin/conductor-install and libexec/conductor-memory | 9c68556ed78620fedac798b9a37480b1ca4296e4077a7e17de80d22b5c7decbb |
| bin/conductor-install | 1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9 |
| docs/blood-upgrade.md | 088f96ba010cf2d0935df27a82cc15f7e1cdb3e0ae2242076f270530898d0404 |
| blood-release.json | 0bb9eafad3705c1ab5a782b693c5c465f3609663650b2f9e708a860267bde3f2 |
| SHA256SUMS | c2f383a1868e1e5f460631ece7b9d617255f5d85330fddaeef25d182f8222f18 |
| toolkit.tar | 45610d02d1ab50f2a02eb34fa09f5cca85f3b54a930f2f5b0b7bc73a2400362a |
| ops_status.blood | 9d3cd3954c547440c2917babafde010c5d4b2a5165c583ee0c43a0fbb4f0f8ac |
| NanoBrain v2026.12.1504 | 40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae |
| postgres 16.16 | f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d |
| psql | 95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7 |
| pg_dump | 49a337014950b1bb4f0dd5d23ed76c367d52780e23938abe71a7988f0dd350d9 |
| pg_restore | 41070d1f60916c7133b46099d21ef3aa671a8045eaef2866f490ac7bff26c806 |
| blood/upgrade/instance.sh | e3d0298efaa945b476c18b10e72c20d7a0fc89cbb502a1d309e4adf5289bc606 |
| raw-4ccf502d.json | b4211d4bd8317ec525c27fd0db4a7399701024899c89eea7daa886c82d0001bc |

## Reproduce

From the repository root on the isolated lab host with both historical Git objects, the pinned private binary prefix `/private/tmp/cbnb.Dm4ClOLZ`, and the exact frozen archive above, run the following. The wrappers use existing fixtures under blood/ops_ux and the pinned instance.sh in separate private roots. They accept no existing database, endpoint or user project.

```sh
for suite in protocol queue negative guide busy restore bare upgraded check
do
  python3 -IBu blood/ops_ux/combined/check.py "$suite" || exit 1
done
```

Operator results were 133 calls using the protocol double, 57 using the real queue, two against serve-only, 49 in the guide rehearsal and 19 for help and contention. The terminal advertises management, while piped help preserves v9 output. Both status formats agreed. One JSON response per call, refusal exits, Vietnamese notices, a silent repeat and dry-run handoff passed. No notice or dispatch was sent. The original operator suite now also checks the zero different_project counter and distinguishes the hidden index witness from hexadecimal vector checkpoints. Missing previously confirmed server records must refuse recall and install with 2, replacing the earlier automatic rewrite expectation. There were no dropped operator calls.

The guide rehearsal covered missing inputs, pending fresh installation, preservation on conflict, uninstall and reinstall, automatic refresh, same-path refusal, historical verification, main and v9 side-by-side migration, rollback and removal. The real queue moved one pending record to confirmed, with scoped GET and vsearch. The negative control refused plan and install before project writes. A busy rollback plan returned 2 immediately after append and a subsequent read-only plan passed. Changes to reserve grants, account use, real routing, live workers and multilingual quality were outside this synthetic lifecycle test.

## Logical and physical recovery

All [14 original scenarios](../RESTORE-4363bb3d.md) passed on an independent private v9 migration, including duplicate suppression, same-source document revision, project B isolation, preservation of user data and modes, and offline rollback. A stale revision returned 2 and verify 1. The pre-append database now returned 2 and verify 1 for a missing confirmed row. A missing local vector returned 1 with one pending, zero failed. The omitted ledger now returned 2 and verify 1. Matching pg_restore into a new private cluster produced two documents and two mapped vectors. A subsequent append and complete restart produced three of each, with the other project still at one. The query retained the negative meaning, normalized from “without” to “not”. CLI, scoped GET and vector search agreed. The offline status returned 3, verify 1, rollback plan 0, rollback 0 and original v9 verify 0. Both ledger rows survived. The old [61b118af failure](../EVIDENCE-61b118af.md) remains separate.

The independent cold rehearsal ran both **literal shell blocks** in the pinned guide's coordinated backup section. It stopped the private provider, NanoBrain and PostgreSQL, checked clean shutdown, then saved and restored the whole synthetic project including Git, the database and the private profile with mtree and ditto. Both scripts returned 0 without warnings. The archive digest list was preserved independently. The toolkits, policy and OMP fixtures were restored separately. All destinations were absent and used the same canonical paths and numeric owner. Independent file manifests checked contents, owners, groups, modes, links and untouched originals. Nine records and vectors matched before and after recovery. One more append gave ten. Above eight records query-only recall correctly reported selected_only with null whole-index counts and recommended full status and verify. An exact outcome matched once, then abstained as ambiguous after two matching records.

For each fresh negative case the test held the complete restored project aside and used an independent copy at the same path. Omissions were ledger, receipt, index, active witness, ledger plus receipt, index plus receipt, ledger plus index, and all three together. Each independent mtree comparison returned 2. The results for **status, recall, verify, plan and install** were **2, 2, 1, 2, 2** in every case. Terminal and piped status were identical. The message directed the operator to pause writers, preserve both copies, check the matching private backup manifest in isolation, and avoid reset or reinstall. File inventories and independent database counts stayed unchanged. The additional upgraded case with all three absent also refused both `--upgrade-from` plan and install. The complete held project verified again.

## Remaining usability finding

Reproduce with `python3 -IBu blood/ops_ux/combined/check.py upgraded`. After the v9 switch and an append, the test denies only the installer's unlink of its own generated pick wrapper in the disposable copy. The first uninstall exits 2 with a generic I/O error and the wrapper path. It does not explain that removal has begun. The following status also exits 2 and explains how to resume uninstall from the same checkout. Retrying uninstall once the simulated filesystem failure is resolved exits 0. The alternate is retained under .blood-retired-&lt;inode&gt; and the ledger, receipt and index remain intact. Recommend including that resume instruction in the first error after .blood-removing has been created. Never rename the marker manually.

The guide cannot prove completeness if every component and the trusted comparison record are rolled back together. The test concerns a single synthetic user identity and local self-contained database. It did not establish encrypted-volume policy, ACL or extended-attribute restoration, external tablespaces, guest-account acceptance, model labels on individual stored vectors, or production recovery. Every private service stopped. Fourteen private service roots across final and diagnostic trials were confirmed absent. No shared instance, reserved query, external caller or actual user project was used.

## Comparison and five criteria

**Future dedicated command**, only on an idle MiniMac after other campaigns stop.

```sh
python3 -IBu blood/ops_ux/combined/check.py dedicated
```

This will validate the exact inputs, run the rotating 3,314-observation comparison, save a new blood/ops_ux/comparison/final-4ccf502d.json and invoke the scorer. That file was not created during this dispatch. The `check` command ran only untimed assertions and saved zero timing rows. It exercised five setup actions and eleven paired public or installed inputs once on each arm, plus release-only status and recall. The actual controls were v9 39f3e3b432c0abaca352bc638798f39101717fdb, historical Blood 81028f77a4a8880a4b66e4c57e56cc83b4ee3b88b11e01c412e28c885c28c84f, and the frozen mandatory build. The historical control uses different code. A difference cannot be attributed solely to the memory service. The same synthetic titled input hashed to fab165505eed38ac7dedb28dd863459dd0ae792ca2e50b3093bdcfba107c2189. All arms used the same external v9 policy and OMP inputs with their respective bundled verification fixtures.

| Criterion, 20% each | Current evidence | Still needed |
|---|---|---|
| Workflow compatibility | Operator and communication regressions, installed probes | Deduplicated frozen cases, all 24 commands and seven routes, management and approval coverage for this SHA |
| Latency | Untimed input validation only | Dedicated p50 and nearest-rank p95, 31 samples per case and 201 per pick path, end-to-end coverage and completion checks |
| Retrieval | Synthetic known-source retrieval and ambiguity controls | Independent aggregate mean F1@5 and top-one numerator and denominator. No reserved prompts were opened |
| Recovery | Logical restore, physical restore, source-loss controls and interrupted operations | Complete independent interruption, outage, timeout, replay and duplicate result counts for the candidate |
| Isolation | Two synthetic workspaces, source checks and sandboxed services | Full forbidden read, write and payload denominators and an independent violation determination |

[Earlier measured baselines and thresholds](../comparison/BAO-CAO.md) remain historical. No prior optional-memory timing or score was assigned to this package. No overall star rating or release-readiness conclusion follows from this run.
