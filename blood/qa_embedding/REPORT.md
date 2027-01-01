# Independent indexing acceptance on MiniMac

**The queue-enabled build passed 34 of 41 checks.** Five genuine legacy ledger rows produced five independently verified NanoBrain chunk mappings and five local Apple vectors. No new typed summaries were needed. Outstanding issues include loss of task meaning, stale search results in the raw service and incomplete recovery after extended outages or a lost database mapping.

## Evidence by build

| Installer SHA-256 | NanoBrain mode | Passed | Failed | Blocked | Evidence |
|---|---|---:|---:|---:|---|
| `9cbdf0542f93380f9b90590ad058ce24e64febc408967c6a8c8bd50a9aa08c46` | serve-only | 9 | 4 | 0 | [staged.json](staged.json) |
| `88cfe19d67f4a5b43d110dffd6d000447a450dd5f17f423e83876ecd783e7fd5` | serve-only | 12 | 7 | 0 | [integrated.json](integrated.json), [events.json](events.json), [refresh.json](refresh.json) |
| `3da4e6d021708c9f689dc8e9ae3daf3421d13b516cc6f5dec8dbd7413c651d09` | regular serve with dedicated local queue plus serve-only negative | 34 | 7 | 0 | [queue.json](queue.json), [recovery.json](recovery.json), [backlog.json](backlog.json), [revisions.json](revisions.json) |

[check.py](check.py) defines the checks. Suites differ by build. These are independent QA criteria, including diagnostic quality probes and a timed retry observation. The seven failed checks on the latest build represent six findings, with two checks for Vietnamese recall. No release or routing decision follows from this test.

All runs used temporary git clones of legacy revision `39f3e3b432c0abaca352bc638798f39101717fdb`, a separate clone with the supplied staged overlay and disposable project roots. The original installer created the legacy layout and its installed ledger-append wrote the five main records. Inputs were the original fixture, another accepted task, dispatch launch and verdict for one run, and a harness row. A schema-validated judge log and synthetic OTLP failure log were counted as two excluded files. In the older logs-only case status reported ready with zero eligible records and two explicit exclusions. The exclusions are visible. They do not provide searchable coverage of those logs.

**Actual services and fault injection.** All model, installer, HTTP, PostgreSQL and vector results came from real local binaries. No model or server mocks were used. The model-unavailable test denied NaturalLanguage access in a child sandbox. Other faults used process termination, an address reserved without a listener, removing one local vector and deleting one embedding mapping in a new disposable database. The missing mapping simulates damage. No natural occurrence rate is implied. Live MCP recall was skipped under the no-live-service instruction. No repository Harness markers or local CLI were present.

## Server and local evidence on 3da4e6d0

The local queue reported capacity 10000, provider `ollama` and healthy PostgreSQL. The provider was the pinned `conductor-memory serve-embeddings` adapter on its own ephemeral loopback port. The isolated database had only a private Unix socket. On a new upgrade, the preview gave `server_embedded=null` and `server_check=unverified`. The completed install reported `server_check=vsearch`. The serve-only negative exited 3 and preserved the old installation.

| Workspace at observation | Eligible | Local vectors | Scoped DB mappings | Distinct DB vectors | Pending chunks | Exact self hits |
|---|---:|---:|---:|---:|---:|---:|
| Legacy ledger | 5 | 5 | 5 | 5 | 0 | 5 |
| Approved typed outcomes | 4 | 4 | 4 | 4 | 0 | 4 |
| Billing and agriculture | 2 | 2 | 2 | 2 | 0 | 2 |
| Vietnamese tasks | 2 | 2 | 2 | 1 | 0 | 2 |
| No run ID after normalization and replay | 2 | 2 | 2 | 2 | 0 | 2 |
| Same run, separate run and update | 2 | 2 | 2 | 2 | 0 | 2 |
| Automatic refresh after 17 seconds offline | 2 | 2 | 2 | 2 | 0 | 2 |
| Interrupted publication, after repeat install | 12 | 12 | 12 | 1 | 0 | 12 |

[server.py](server.py) joins document_views, chunks, workspace_ids, embeddings and embedding_vectors by document, workspace and chunk. Every self hit must match workspace, source, document ID, exact snippet, collection and score of at least 0.99. The five legacy scores were 1. Independent [Apple API calls](apple.py) matched every legacy sidecar component exactly. The persisted halfvec values had 512 dimensions plus 256 zeros. Minimum cosine to the independent output was 0.999999976. The numeric comparison and forced self queries demonstrate persistence and identity. Ranking was evaluated separately without source tags. A foreign workspace returned HTTP 404 for get and zero source-specific vector hits. No dummy exclusion marker reached stored text.

The earlier serve-only builds had respectively 43 and 45 pending chunks across the test projects and zero database embeddings or embedding_vectors, despite successful local counts. On both, a real kill during hard-link publication left a .record-* alias and a vector with two links. Status and two upgrade retries each exited 2. A kill between publications resumed 24/24. The intermediate build also doubled the document count from two to four on reformatting and merged a genuine run/update pair. Both issues were fixed in the tested queue-enabled build. Its formatting-only change and exact replay wrote zero new documents and the two event types remained distinct.

## Quality and recovery findings

- **Meaning is lost before embedding.** [revisions.py](revisions.py) takes the old ledger fixture with role implement, outcome accepted and distinct item and dispatch IDs. Item 1 has task `Hoàn tiền giao dịch` and item 2 has `Khôi phục bản sao lưu`. Their UTF-8 values survive in the ledger. Both stored documents already say “Task outcome. The implement task was accepted.” Direct Apple English vectors from the original phrases have cosine 0.89949. This proves they differ, without establishing Vietnamese language support. Queries `hoàn phí` and `phục hồi dữ liệu` should identify 1 and 2. Conductor chose 1 for both before and after restart. The raw server tied both scores and reversed their order across restart. Three unrelated English holdouts about a refrigerator, train and water likewise shared a single generic representation. Expose ambiguous projections, retain authorized topic distinctions and evaluate multilingual handling without sending raw private fields.
- **Known English topics were retrievable.** Disk space, access rights, speed latency and restore backups ranked the expected storage, permissions, performance and recovery topics. Payment reimbursement and apple farming ranked billing and agriculture. Local and raw server top results matched all six before and after restarting PostgreSQL, provider and NanoBrain. Keyword search had zero hits on all six, with a positive literal check on accepted. The two task domains and four typed topics are covered by the candidate vocabulary. Results do not generalize to open-ended tasks.
- **Stale revisions remain visible through NanoBrain.** Replace the only line in outcomes.jsonl from `{"kind":"outcome","approved":true,"topic":"storage","fact":"passed"}` to the same record with `"fact":"failed"`, then repeat install. One current row produced two persisted documents. After restart raw keyword search for storage returned both and vector search ranked obsolete passed at 0.493 above failed at 0.425. Conductor returned only current failed for storage, storage passed and storage failed. Introduce scoped supersession or filter to current sources for raw consumers. Preserve genuine same-run run and update records, which remain two distinct events in the control.
- **Outage length matters.** A real wrapper append automatically indexed online in about 150 ms after return. The 17-second outage recovered to 2/2 by direct database and file observation before any CLI operation. After 55 seconds offline plus 5.13 seconds observing after restart, only 1/2 had a mapping. Status and verify correctly exited 1. Repeating install wrote one document and vector, and verify passed. Provide durable resumption beyond bounded retries or document operator recovery. The 5-second observation is a QA window, not a product SLA.
- **A missing mapping stays missing.** In [backlog.py](backlog.py) remove one workspace-specific mapping for a synthetic document with the original document and sidecar intact. The database still showed zero pending chunks. Status reported two local, one server, one pending and verify failed. Reinstall exited 3 without repairing the mapping. Add scoped requeue and confirm a matching vector before declaring recovery. Removing a local vector separately gave 3 local and 4 server, status and verify failed, and reinstall regenerated the missing local vector.
- **Publication now resumes but leaves a file.** [recovery.py](recovery.py) kills the installer after two published vectors while a .vector-* file exists, then separately between writes. Both kept the old toolkit link and ledger intact, reported incomplete work and recovered to 12/12 on repeat install. The first left one unreferenced temporary file, about 10.4 KB. Consider narrowly scoped cleanup of validated interrupted writes.

## Overhead

Single local observations include sandbox and process startup. They exclude service startup, model installation and fixture creation. Byte counts are logical file lengths, excluding PostgreSQL, WAL and filesystem allocation. No production throughput estimate is implied.

| 3da4e6d0 operation | Elapsed ms | Additional evidence |
|---|---:|---|
| Empty fresh install | 137.46 | No records |
| Five-row plan / upgrade | 393.66 / 486.30 | 3,086 state bytes, 52,220 index bytes |
| Repeat / status / verify | 246.59 / 102.89 / 394.83 | No repeat writes |
| Four typed rows | 446.52 | 41,853 index bytes |
| Resume 12 after mid-write / between writes | 458.82 / 470.33 | 135,171 / 124,782 index bytes |
| Offline verify | 2,894.52 | Failure correctly surfaced |
| Long outage operator retry | 142.15 | One new document and vector |

## Reproduction

Run from the repository root on Apple silicon with Python 3.12, local PyYAML and installed Apple English sentence assets. Replaying the evidence checks needs only Python. Exit 1 records the observed failures.

```sh
Q=blood/qa_embedding
python3 -IB "$Q/check.py" staged
python3 -IB "$Q/check.py" legacy
python3 -IB "$Q/check.py" queue.json recovery.json
```

To rerun the current build, preserve the saved evidence. Each program verifies the pinned hashes in [release.py](release.py), invokes the following recipe internally, and uses the newly printed directory for its own data and ports. Do not run the recipe separately. The script copies its provider into the private directory. The Python runner validates both loopback listeners, stops the private services and deletes only that run's disposable root.

```sh
sh blood/upgrade/instance.sh /private/tmp/cbnb.Dm4ClOLZ /private/tmp/cb-upgrade-check-txvru9tz/release/libexec/conductor-memory
```

```sh
Q=blood/qa_embedding
T=$(mktemp -d /private/tmp/embedding-results.XXXXXXXX)
python3 -IB "$Q/server.py" > "$T/queue.json"
python3 -IB "$Q/recovery.py" > "$T/recovery.json"
python3 -IB "$Q/backlog.py" > "$T/backlog.json"
python3 -IB "$Q/revisions.py" > "$T/revisions.json"
python3 -IB "$Q/check.py" "$T/queue.json" "$T/recovery.json"
```

The historical runs used the earlier offline fixture adapted from blood/memory_instance.sh, omitting all downloads. Historical invocations are recorded below. The scratch packages and pinned binary dependencies are temporary and may expire. Use the captured JSON for historical comparison if they are gone.

```sh
Q=blood/qa_embedding
S=.scratch/candidate-7dds5fcp/toolkit
I=/private/tmp/cb-upgrade-check-_z86qi8u/release
PG=/private/tmp/cbnb.qX0fNqo6/pg
N=$(command -v nano-brain)
python3 -IB "$Q/cases.py" "$S" "$PG" "$N"
python3 -IB "$Q/cases.py" "$I" "$PG" "$N"
python3 -IB "$Q/events.py" "$I" "$PG" "$N"
python3 -IB "$Q/refresh.py" "$I" "$PG" "$N"
```

The staged run predates the extra integrated refresh checks. All evidence was produced using dummy data and local processes. The current release used only the pinned binary dependencies in [release.py](release.py). No source or global settings were modified outside this QA folder.
