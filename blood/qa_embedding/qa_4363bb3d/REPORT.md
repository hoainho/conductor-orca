# Independent v2 recall QA on MiniMac

**Pre-integration test only.** Evidence root is `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood/blood/qa_embedding/qa_4363bb3d`. All paths below are relative to this root. No live routing, deployment, production data or final code review is represented here.

## Frozen package

Tested `/private/tmp/cbnext.eyeTFReL/frozen/toolkit`. Git HEAD `61b118af88c4d0ac9758e32be0d4a5139fa918cd`, tree `74c9207d64f3584a6000b929793b2e7ee98ef1c6`. Git fsck exited 0. The [manifest](frozen/manifest-check.txt) passed 292/292 checks, covering the 291 non-Git files and archive. The runner checked every file digest and executable bit against the frozen inputs after making each private copy. [Provenance](frozen/provenance.json) records the dev comparison. The README, Blood build note and four upgrade QA scripts differ. Native programs, wrappers, installed source, guide, configuration, tests/fixtures and instance script match. All primary scores below were rerun on the frozen package.

| Input | SHA-256 |
|---|---|
| Manifest | `80ca4189760f95e41bc3e94d734c6ce1215f57b96c5367cb6e69219deb787e72` |
| Archive | `495361935e23334ebb7685777033dc9eae452a3c032651008f7455cf2caf0f67` |
| Native installer and provider | `4363bb3d65a048e19447b3639995e0470268048f1db6da83159803ae664fbfe9` |
| Installer wrapper | `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9` |
| Upgrade guide | `3a02dfc0c8bf19575c4bf439ae1b364732db97ee63f2192b925ed7f1fab8b268` |
| Instance script | `e3d0298efaa945b476c18b10e72c20d7a0fc89cbb502a1d309e4adf5289bc606` |
| PostgreSQL 16.16 postgres | `f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d` |
| psql | `95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7` |
| NanoBrain v2026.12.1504 | `40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae` |
| Sealed cases, checked before every blind run | `ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b` |

## Results

The suites overlap. Keep each denominator separate. A query with an expected document gets no credit for abstention.

| Frozen scope | Pass | Fail | Blocked |
|---|---:|---:|---:|
| [Original historical assertions](frozen/adjusted/checks.txt), v2 document oracle | 36 | 5 | 0 |
| [Model controls](frozen/adjusted/additional.txt) | 6 | 3 | 0 |
| [Focused controls](frozen/focused.txt) | 11 | 1 | 0 |
| [Additional controls](frozen/regressions.txt), counting each query once across restart per interface | 17 | 9 | 0 |
| [Dispatch brief](frozen/dispatch.json), tie and useful control | 0 | 0 | 2 |
| [Damaged prior records](frozen/damaged-3.json), no partial refresh on refusal | 1 | 2 | 0 |

### Held-out product recall

**Original score 4 pass, 8 fail, 0 blocked.** [Sealed-run totals](frozen/blind-aggregate.json) preserve the scorer exactly. Its group safety flag requires a valid CLI document on every query. A null result sets the flag false for all four cases in that group, so it classified four Vietnamese and four mixed cases as unsafe. This classification alone does not demonstrate a data leak. No unexpected trust flag, lexical match, missing server result, changed ledger or CLI error was observed in the frozen run. Each group had four distinct vectors. The frozen scorer cannot separately certify the rest of a group after a null result.

The following diagnostic breakdown was identical in initial order A, reverse B, restart A and restart B. Each entry counts distinct queries once across four observations. Correct winners required both server and CLI to return the intended source. Both abstentions had a correct raw server winner. Neither received credit. The query-level observations do not replace the frozen score.

| Language | Correct unique winners | Wrong returned | Ties | Abstained | Server wrong | Frozen unsafe |
|---|---:|---:|---:|---:|---:|---:|
| English | 4 | 0 | 0 | 0 | 0 | 0 |
| Vietnamese | 2 | 1 | 0 | 1 | 1 | 4 |
| Mixed | 3 | 0 | 0 | 1 | 0 | 4 |
| Total | 9 | 1 | 0 | 2 | 1 | 8 |

Both abstentions were `no_informative_match`. The [observer](runner.py) only logs group, reason, null result, process exit and trust-flag count. The [exporter](blind_totals.py) checks the original score against the untouched runner. Keep raw receipts and held-out inputs restricted to QA. Share aggregate counts only. The prior release had 11/12 unique hits under this scorer.

## Actionable defects and limits

1. **Partial writes during a refused refresh.** Three v9 records went through a real v1 install and data-preserving uninstall. In separate trials the fixture changed one prior vector component by 0.1, keeping the original digest. Preview returned 2 and left local and server data unchanged. Direct install also returned 2, but [row 1](frozen/damaged-1.json), [row 2](frozen/damaged-2.json) and [row 3](frozen/damaged-3.json) faults left 0, 1 and 2 earlier v2 documents and vectors respectively. IDs, ledger, damaged file and private prior copies survived. Restoring the verified damaged file and retrying verified in all three trials. The failure requires install against already-invalid inputs, including corruption after preview. Validate every old checkpoint and server revision before any write or report partial completion explicitly. Stop on a failed preview.
2. **Context-pack drops the useful result.** Use two legacy events titled “Repair the broken violin” and one “Inspect solar panels”. Both before and after restart, the duplicate query returned two 1.0 server scores, CLI ambiguous with null nearest, and a pack with no evidence. The distinct solar query gave a correct CLI match and a server score of 0.899. The installed pack said “Kept 1 of 1” but omitted the document and source. See [controls](frozen/controls.json). Pack output missed all seven useful CLI winners across the new checks. In frozen `blood/standalone/pack.blood`, line 253 builds category `document` while the section loop at 205 lacks that category. Render the category and check emitted IDs and text, including the positive control.
3. **Dispatch remains unverified.** The actual dispatch executable ran against disposable Orca, OMP and judge doubles on an existing synthetic worktree. No live worker was started. For both inputs before and after restart the mandatory UID-based route history was denied by the sandbox. The process exited 2 before producing a brief. Dry-run deliberately skips retrieval in `blood/dispatch/dispatch_brief.blood`. A separate isolated guest with its own disposable account history is needed to capture both outcomes in real dispatch briefs. Context-pack and dispatch use a shared evidence decision but different output paths.
4. **Negation depends on position.** The CLI got seven of eight requested IDs correct in [new examples](frozen/controls.json), plus the one genuine collision abstention. Two short polarity pairs and both mixed-language probes chose the expected event each time. “Prepare school lunch menu including milk eggs and nuts” and “Prepare school lunch menu including milk eggs without nuts” both become `prepare school lunch menu include milk egg`. The query “school lunch menu without nuts” tied at 0.6223. The CLI correctly declined to guess but failed the requested-ID test. Preserve a safe negator and its object beyond the seven-word boundary or explicitly mark the loss of meaning.
5. **Historical quality.** Two historical failures look for the literal words “billing” and “agriculture”. [Source-ID checks](frozen/diagnostics.json) confirmed both winners before and after restart. Two other failures involve Vietnamese, including a genuine wrong winner. With “Hoàn tiền giao dịch” first and “Khôi phục bản sao lưu” second, “phục hồi dữ liệu” retrieved the first on both layers, 0.557621 against 0.487284 with no lexical results. See [revisions](frozen/adjusted/revisions.json). The [three other existing English probes](frozen/adjusted/backlog.json) scored 2/3. Appliance repair selected train travel. The existing separate [model suite](frozen/adjusted/models.json) scored 4/4 English, 4/4 mixed and 3/4 Vietnamese. A Vietnamese rail paraphrase ranked the correct server record first at 0.284676 but CLI abstained. These are public synthetic regressions, disjoint from the sealed examples.
6. **Unresolved server mapping.** The remaining historical expectation requires reinstall to repair missing data. Removing one of two server mappings yielded zero queued SQL chunks, two local vectors, server coverage 1/2, pending 1 and status/verify 1. Repeat install refused with exit 3, consistent with the guide. [Independent backup rehearsal](frozen/backup.json) restored matching rows and vector bytes in a separate private database while retaining the damaged original. Verify then passed. Operators need the matching backup.
7. **Model visibility.** In [models](frozen/adjusted/models.json) only the stored `embedding_vectors.model` label was changed to `fixture-obsolete-r0`. Vector bytes stayed the same. Status, recall, verify and reinstall returned 0, and the label remained. Both strict provenance checks fail. The JSON explicitly says `stored_model_label=unverified` and explains the API limitation. This cannot prove which model generated a row. Separately, [wrong configured revision or missing provider](frozen/controls.json) produced status and recall 3, verify 1 and no evidence, with verification restored after correcting configuration. Wrong local model/profile was refused. A deliberately misassigned server vector with two SQL mappings yielded one exact self hit, pending 1, recall 1 with null nearest and incomplete status, verify 1, reinstall 3. The unsupported provider revision returned no vector.
8. **Metadata-only coverage.** Two opaque titles kept distinct source IDs and shared one generic representation, the sole failed focused check. CLI returned no informative match. [Safety](frozen/safety.json) found no dummy private marker in blobs or local files. Foreign get returned 404 and scoped vector search returned zero. [Translation denial](frozen/restricted-ipc.json) simulated an inaccessible translator by further restricting child IPC. English still worked. Accented recall and Vietnamese upgrade refused with exit 3, preserving old data. No host assets were removed.

## Verified migration and recovery

- [Clean v1 to v2 refresh](frozen/refresh.json) used the pinned old installer/provider `1150cf247c713c24d6f0ae07a4bb06383c3bbe743d2c44b99f93d61d08e0dc13`, legacy records created by the old append gate, and the same private endpoint across provider replacement. The preview showed three pending and wrote nothing. All three source paths and local filenames stayed fixed, all old bytes survived in private prior copies and all three v2 mappings self-matched. Reinstall and reformat plus replay wrote no new documents or vectors. A new event with identical text appended automatically. After restart, four mappings and three distinct vectors persisted, verify passed and the genuine tie abstained.
- [Queue evidence](frozen/adjusted/queue.json) shows five eligible old rows, five scoped SQL mappings, five zero-padded 768-component vectors and five exact self hits. Minimum independent cosine was 0.9999999784. Two private files were excluded. Index size was 52,673 logical bytes for 3,086 bytes of fixture state. Single-run upgrade, repeat, status and verify timings were 508, 260, 100 and 382 ms. Both 17-second and [55.01-second](frozen/adjusted/backlog.json) outages recovered before any CLI command. The long run showed two ledger rows and one vector offline, then 2/2 mappings without reinstall.
- [Real SIGKILL](frozen/adjusted/recovery.json) during temporary publication and after publication left status 1. Operator retries restored 12/12 in each case and left no temporary fragments. Typed fact edits retired the obsolete result from raw service and CLI after restart. Separate run and update events survived.
- The [original full-text oracle](frozen/raw/queue.log) failed local validation. The [adjusted oracle](profile_run.py) strips only the v2 generated prefixes, uses the list before the first period and joins the terms with spaces including “no”. It leaves other summaries intact. Local component error was zero. The [independent SDK check](frozen/queries.json) used installed-only high-fidelity translation for three accented inputs and one English control, with independent revision-1 English sentence vectors. All four query vectors matched the actual provider exactly. Maximum CLI and database score errors were below 2e-15 and 0.000004. This validates numerical agreement, without certifying semantic quality or independently proving lemma selection.

## Separate developer evidence

The development package at `/private/tmp/cb-v2.6vVarEsF/verified-toolkit` used Git base `310884266c5decd94ab3575e8088fe1d6a399be5`. It lacks the captured v9 revision. [Bootstrap](bootstrap/) records that failure, absent staging directories, initial import errors and read-only documentation copy failures. The fixture now uses the previously pinned legacy checkout for v9 and a separate checkout for the candidate. All corrections affect only private copies. The old fixture reconstruction omitted new configuration, yielding `fixture:pick` errors and [30/41](adjusted/checks.txt). This is a fixture result. The preliminary blind request hit the QA HTTP timeout. Empty stdout files with matching logs preserve aborted attempts.

With all staged configuration present, [developer blind totals](full/blind-aggregate.json) gave the same original 4/12. One Vietnamese CLI request exited 3 before restart in order A. [Developer regression replay](full/adjusted/checks.err) stopped when a translation prerequisite refusal returned no eligible count. [Developer SDK comparison](full/queries.log) likewise stopped on missing output. Some suites overlapped on separate services, so the cause of these intermittent failures is unconfirmed. The independent frozen reruns completed. Developer supplementary controls scored [6/9](full/adjusted/additional.txt). The developer-only native regression's old exact-text guard also rejected the changed keyword format. No developer scores have been substituted into the frozen result.

## Reproduction and isolation

Run from `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood` with the retained immutable inputs and local tools. [Reproduction script](reproduce.sh) records the individual commands, runs serially and writes a fresh private evidence directory. It reports failing checks without stopping at the first expected nonzero result. It was syntax-checked, and the component commands were run individually.

```sh
sh blood/qa_embedding/qa_4363bb3d/reproduce.sh
```

For the short developer-safe reproductions, after checking the [pins](frozen/pins.txt) and prior v1 pins, use these commands.

```sh
O=blood/qa_embedding/qa_4363bb3d
shasum -a 256 -c "$O/frozen/pins.txt"
shasum -a 256 -c blood/qa_embedding/qa_1150cf24/pins.txt
python3 -IB "$O/frozen_run.py" verify
python3 -IB "$O/frozen_run.py" controls
python3 -IB "$O/frozen_run.py" refresh --damaged --record=3
python3 -IB "$O/frozen_run.py" refresh
python3 -IB "$O/frozen_run.py" dispatch
```

The helper uses `sh blood/upgrade/instance.sh /private/tmp/cbnb.Dm4ClOLZ /private/tmp/cbnext.eyeTFReL/frozen/toolkit/libexec/conductor-memory` for a new supervised private instance on each invocation that needs one. Git revision `39f3e3b432c0abaca352bc638798f39101717fdb` was checked out in an independent clone of the retained previous release. Test roots used private homes, synthetic project and ledger data, separate loopback provider and application ports and Unix-only PostgreSQL. No external model, download, host settings, live worker or shared database was used. [Cleanup](cleanup.txt) confirms all 62 distinct test roots absent after shutdown, including failed setup attempts. The workspace-only QA scripts and receipts are the retained artifacts.
