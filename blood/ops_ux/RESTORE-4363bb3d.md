# Developer package recovery rehearsal

MiniMac, 2027-01-01. Developer toolkit only. **13 lifecycle checks passed, one failed, none blocked.** The focused run made 65 CLI observations, including polls and deliberate refusal cases. Both status and verify missed one omitted ledger. The runner exited 1 as designed. A separate documentation gap remains. No final review, dedicated performance run or production acceptance took place.

## Failure to detect an incomplete project

After restoring a matching two-record PostgreSQL archive and project copy, move only the **disposable restored copy** of `.conductor-orca/state/orca-ledger.jsonl` to a private holding directory. Leave the approved document, two local checkpoints and two scoped database vectors intact. Run `bin/conductor-install plan --target "$P" --status` followed by `bin/conductor-install verify --target "$P"`. Status exited 0, reported ready, counted one eligible, one local, one server, one confirmed and zero pending or failed. Verify exited 0. The diagnosis read “Status check passed. Routing and dispatch remain untested here.” The restored project was missing its history. The file was returned byte-for-byte before further work. The same result occurred in an earlier 58-call run.

The check covers records discoverable in the restored source files. It has no independent inventory of what was saved. A successful verification therefore cannot certify recovery completeness. Compare a trusted pre-backup inventory of files, hashes, ledger length and last row, owner, mode, links, workspace identity and scoped document IDs **before** accepting restored status. Stop writers and preserve both copies on any mismatch. An installer enhancement could check a verified inventory during recovery and flag missing sources explicitly. Avoid deleting extra vectors or treating them as authority to reconstruct ledger rows.

## Results by check

| # | Check | Result |
|---:|---|---|
| 1 | Genuine v9 `39f3e3b432c0abaca352bc638798f39101717fdb` install with rules and side-by-side upgrade | Pass. Historical verify, Blood plan/install and verify passed, preserving state |
| 2 | Approved document revision and duplicate | Pass. One current source, one replacement document and vector, one duplicate, stable source URI |
| 3 | Installed append and automatic refresh | Pass. Ledger entry became retrievable with its safe English negation |
| 4 | Private project backup and three PostgreSQL archives | Pass. Independently copied file bytes, modes, owners, groups and links, with pg_restore inventory checks |
| 5 | Restore against an earlier document revision | Pass. Status 2 requested original inputs and review, verify 1 |
| 6 | Restore against the database before append | Pass. Status 1, local 2, server 1, pending 1, failed 0. Verify 1. Recall withheld the hit. Advice pointed to verify but did not identify the old backup |
| 7 | Matching restore into a new cluster and original project path | Pass. CLI, scoped SQL and retrieval agreed on two records with two vectors |
| 8 | Missing local checkpoint in restored project | Pass. Status 1, local 1, server 2, pending 1, failed 0. Verify 1 |
| 9 | Omitted ledger in restored project | **Fail.** Both status and verify returned success |
| 10 | Isolation from project B on the same synthetic service | Pass. Separate workspace and query results, B stayed at one document and vector, unchanged files |
| 11 | Another append and repeated maintenance | Pass. Three records and vectors. Identical install added zero documents and zero vectors |
| 12 | Full service restart | Pass. Three scoped records, three vector mappings and three distinct vectors. Typed record and both ledger events retrieved through CLI, get and vsearch |
| 13 | Offline diagnosis and rollback | Pass. Service stopped and loopback exception removed. Status 3, verify 1, rollback plan 0, rollback 0, original v9 verify 0 |
| 14 | Independent preservation checks | Pass. Cold source database, held original project, backup, project B and current post-restore state preserved. Inactive hook 0700, notes 0640, index 0700 and current checkpoints 0600 |

Direct checks counted distinct document IDs, chunks, pending chunks, mapped chunks and vector IDs by workspace. Matching restore gave [2,2,0,2,2], post-append and restart [3,3,0,3,3] and project B [1,1,0,1,1]. Each reported local vector contained 512 components. The profile was apple-lexical-en1-vi-hf2. Server matches required source, document ID, workspace, exact snippet and cosine ≥0.99. Stored per-vector model labels remain unverified. The test covers one local owner, no cross-account ACL or PostgreSQL role migration.

## Reproduce using fresh synthetic fixtures

From the repository root run `python3 -IBu blood/ops_ux/restore_check.py`. The script accepts no live endpoint or project. It imports `communication.py` and `queue_check.py` and verifies pinned inputs before execution. The primary launcher was `sh blood/upgrade/instance.sh /private/tmp/cbnb.Dm4ClOLZ /private/tmp/cb-v2.6vVarEsF/verified-toolkit/libexec/conductor-memory`. The script uses equivalent private launchers for restores and restart. All test services used only private Unix sockets and sandboxed loopback listeners.

The packaged guide tells the operator to preserve the current project, metadata and new ledger and rehearse a matching database restore. It supplies no backup command, completeness manifest or executable database restore sequence. The automatic `.blood-v1` alternate covers installer files. **The following is a lab procedure using the supplied PostgreSQL tools.**

1. Pause all project and service writers, wait for the queue to settle, compare project counts to scoped SQL and preserve both clean checkouts and authorized inputs. This lab used a single synthetic owner and two synthetic projects in one disposable database.
2. Dump the quiescent private cluster's postgres database in custom format. Verify its SHA-256 and table inventory. Stop only the private fixture launcher. Copy the complete project including hidden files and Git metadata without following symlinks. Verify file and link inventory. Move the original fixture aside without modifying its contents. Restore from the checked copy at the original canonical path because workspace identity depends on that path.
3. For each trial initialize a **new, empty** PostgreSQL 16.16 cluster. Use the same extension binaries, private socket and no TCP listener. Replace the launcher's initial extension-creation statement with pg_restore, which restores the extensions in this dump. Never run a clean/drop step. Reuse the recorded service port only after the previous listener is gone. Allocate the new provider its own port. Keep the same provider build and isolate each root.
4. Recheck source inventory, counts, retrieval, pending work and ownership before resuming. Preserve later rows when rolling back. The script verifies all private PIDs stopped and removes only roots it created.

The runner executes these database operations with empty inherited service settings, private HOME and TMPDIR, and an explicit private socket. The flags intentionally omit role and grant restoration for this single-owner lab.

```sh
"$PG/bin/pg_dump" -h "$SOURCE_SOCKET" -d postgres -Fc --no-owner --no-privileges -f "$ARCHIVE"
"$PG/bin/pg_restore" --list "$ARCHIVE"
"$PG/bin/pg_restore" -h "$EMPTY_SOCKET" -d postgres --exit-on-error --single-transaction --no-owner --no-privileges "$ARCHIVE"
```

## Run identity

Source package /private/tmp/cb-v2.6vVarEsF/verified-toolkit. Final synthetic fixture /private/tmp/ops-restore-3cfgf6oe. Service roots /private/tmp/cbnb.2rQUG0lJ, /private/tmp/cbnb.8GdvPCEj, /private/tmp/cbnb.2ccBdlkJ and /private/tmp/cbnb.rdgpSt8j used HTTP 54247 sequentially with provider ports 54248, 54921, 55209 and 55550. All stopped and cleaned. The earlier diagnostic attempt used a port probe unable to distinguish closed TCP connections from a listener. The corrected probe requires an exclusive bind and listen after shutdown. It never terminates a foreign listener.

| SHA-256 input or artifact | Value |
|---|---|
| native-bin/conductor-install and libexec/conductor-memory | 4363bb3d65a048e19447b3639995e0470268048f1db6da83159803ae664fbfe9 |
| bin/conductor-install | 1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9 |
| docs/blood-upgrade.md | 3a02dfc0c8bf19575c4bf439ae1b364732db97ee63f2192b925ed7f1fab8b268 |
| NanoBrain v2026.12.1504 | 40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae |
| postgres | f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d |
| psql | 95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7 |
| pg_dump | 49a337014950b1bb4f0dd5d23ed76c367d52780e23938abe71a7988f0dd350d9 |
| pg_restore | 41070d1f60916c7133b46099d21ef3aa671a8045eaef2866f490ac7bff26c806 |
| instance.sh | e3d0298efaa945b476c18b10e72c20d7a0fc89cbb502a1d309e4adf5289bc606 |
| restore_check.py | a81702fd4b70fe79200dde5568c333764d0c2ce2a2789885877cd0c2d5945a54 |
| Earlier document archive, 87,670 bytes | 6e79fe200a53280b06c9509b2394bfbf598846f60f0bdabc277547a9be9ca496 |
| Before ledger archive, 96,538 bytes | 34a1aba157b0aa7b9a297704ac295a4866e7ca179e823f504192b7b1f2feb0a9 |
| Matching archive, 109,654 bytes | 270cc94267e433be7b09ecd023bb520fb599ab74ce9e192e66e143ab2ba6f40f |

Archives were disposable. The fingerprints identify those runs and will vary with new fixtures.
