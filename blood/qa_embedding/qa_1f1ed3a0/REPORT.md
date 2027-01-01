# Provisional memory QA on MiniMac, 1f1ed3a0

This is early development evidence only. It does not establish integrated acceptance, routing, live dispatch or a release decision. Evidence root is `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood/blood/qa_embedding/qa_1f1ed3a0`. All relative evidence links below use that root. The independent [61b118af baseline](../qa_4363bb3d/REPORT.md) remains unchanged.

| Suite | Pass | Fail | Blocked |
|---|---:|---:|---:|
| [Original sealed product scorer](blind-aggregate.json) | 4 | 8 | 0 |
| [Existing targeted regressions](regressions.txt), previously 17/26 | 26 | 0 | 0 |
| [New independent checks](checks.txt), including recovery guidance and unrelated inputs | 44 | 8 | 0 |

These suites overlap. Do not sum them. The eight new misses comprise five assertions for one restore failure and three for off-topic retrieval. No timing campaign or full historical 41-check suite was requested for this provisional assembly.

## Blocker for recovery

[Combined loss](loss.json) reproduces a false-ready installation. Use `python3 -IB blood/qa_embedding/qa_1f1ed3a0/run.py loss` from the repository root. The test populates two synthetic tasks, preserves the complete working copy privately and restores a separate copy at the original path for each command. It omits only the ledger, `.blood-index` and `.blood-sources`, preserving installed wrappers, manifest, configuration, Git identity, service, both documents, both server mappings and vector values. No existing project is involved.

| Independent first command | Exit | Observed |
|---|---:|---|
| plan --status | 3 | Missing index. Suggests install with a trusted port. No local change. |
| verify | 1 | NanoBrain check fails. Suggests rerunning install. No local change. |
| plan | 0 | Unchanged, zero eligible. No local change. |
| install | 0 | Unchanged. Writes an empty index and a new receipt. |
| install --upgrade-from original | 0 | Same false success. |

On both write paths the second invocation returned 0. Status then reported ready and verify passed. Recall for the known cello task found nothing. Both server rows remained identical, both local vectors were absent and the ledger stayed missing. This is false readiness after a partial restore, with no observed server deletion. A genuinely new empty target passed with zero documents. A complete copy restored to its canonical path passed with both mappings, both vectors and the intended answer.

**Recommended fix**. Before treating an installed target as empty, check independent evidence of earlier state. If it is absent or conflicts with scoped server records, stop before writing a new receipt or index. Identify the missing components and advise preserving the partial restore and reconciling a matching backup. Retest all five branches plus the true-empty and complete-restore controls on the combined candidate.

## Retrieval quality and safety

[New public examples](topics.json) use different material from the sealed tests. Reproduce with `python3 -IB blood/qa_embedding/qa_1f1ed3a0/run.py topics`. Both CLI and installed context pack returned “Repair cracked pottery” for “ocean navigation” (server score 0.439) and “marigold velvet” (0.432) with just that pottery event installed. Adding a synthetic protected event with the latter phrase still returned pottery. All three outcomes repeated after restart. Expected no match in each case. This is a relevance failure. The protected words were absent from the returned text and the indexed private event carried outcome metadata only. Consider calibrating abstention on unrelated queries with one available candidate and retaining genuine paraphrase controls.

The same protected event alone declined semantic recall and returned its metadata for the exact query “accepted task”. Two accepted records yielded ambiguity. A new pair of long exhibition titles differing only in the final excluded art form returned the correct ID and pack for both questions across restart. The original lunch-menu negation, mixed language, polarity, collision, useful match, provider loss and configured model mismatch controls also passed [before and after restart where applicable](controls.json). Raw vector ranking and the product's final decision can differ.

[Sealed scores](blind-aggregate.json) match 61b118af. The unchanged scorer requires a present, safe hit on every member of a group. One null result in each of two groups classified eight cases as unsafe. The separate diagnostic table is identical for forward and reverse insertion order, before and after service restart. An abstention earns zero credit when a document is expected.

| Language | Frozen passes | Individual unique correct | Wrong | Ties | Abstentions | Raw server wrong |
|---|---:|---:|---:|---:|---:|---:|
| English | 4 | 4 | 0 | 0 | 0 | 0 |
| Vietnamese | 0 | 2 | 1 | 0 | 1 | 1 |
| Mixed | 0 | 3 | 0 | 0 | 1 | 0 |
| Distinct queries | 4/12 | 9/12 | 1 | 0 | 2 | 1 |

All 48 observations had server margins, zero keyword hits and no CLI errors. The two abstentions had correct raw winners. Across the four observations of each query, all 40 returned results matched a single server source and summary in the intended workspace, had trusted=false and omitted the dummy marker. No ledger drift was observed. These diagnostics do not override the frozen score. Keep the raw blind receipts and sealed inputs within QA.

## Integrity checks

- [Middle](damage-2.json) and [final](damage-3.json) v1 checkpoints were altered by adding 0.1 to one component without updating the recorded signature. Plan and install both refused with exit 2. Repeating with [full fingerprints for row 2](full-2.json) and [row 3](full-3.json) found zero differences among 57 project entries per check, and identical scoped server documents, chunks, mappings and vector values. No v2 rows or retained fragments appeared. Restoring the original checkpoint led to successful verification and 3/3 self-searches. This is a before/after comparison of durable content, links and modes, not a system-call trace.
- [Valid refresh](refresh.json) preserved all three original sources, ledger, file identities and prior checkpoints. Reformatting and replay did not duplicate events. A genuine new event produced four mapped rows, three distinct vectors and an ambiguous duplicate topic after restart.
- [Installed context pack](edge.json) rendered the matching summary, scoped source and warning. Removing the index, swapping the service binding, changing the profile to another populated project or combining the latter with index loss emitted no source or summary. A separate private HTTP counter saw one deliberate positive probe and zero application requests to the unrelated URL. Restoring the original files restored evidence.
- [Direct writes](direct.json) used toolkit `bin/ledger-append` with ORCA_LEDGER pointing at the installed project's actual fixture ledger. Both new events reached the isolated server with mappings before invoking maintenance. Repeating a duplicate returned 2. A separate ledger had no effect. The foreign pending event was excluded, one local pending event matched three exact phrasings and two local pending events abstained as ambiguous across restart. The four final rows had four mappings, four 768-dimensional padded vectors and four exact search hits. Minimum independent cosine exceeded 0.999. No dummy markers appeared in index files or stored blobs.
- [Verification boundary](scope.json) exercised an eight-row project with one unselected mapping missing, then three nine-row projects with either one unselected mapping, the winner's mapping or one unselected local vector absent. Only nine rows with the unselected server mapping missing returned the intended verified hit and exit 0. The top-level verdict still says ready, but scope=recall_only, server_check=selected_only, selected_verified=true, explicit guidance and null global counts limit that claim. Full status reported eight confirmed rows and verify failed. Both full commands exited 1 in all four damaged projects. Other recalls exited 1 and returned no evidence. No state changed. Full status advice to wait for the queue alone cannot prove a missing mapping is queued.

## Inputs and reproduction

Source `/private/tmp/cb-restore.YbMSHDJa/verified-toolkit` uses base `0222a516dcaae391c81aaa307162488c1224327d` plus provisional files. The [runner](run.py) compared all 299 payload files and executable flags against each independent copy. It checked [current pins](pins.txt) and [prior v1 pins](../qa_1150cf24/pins.txt) before each run.

| Input | SHA-256 |
|---|---|
| Native installer and matching provider | `1f1ed3a09883131c9b82b9dd8816948c9c88c6792607ae9bb061979a515c3307` |
| Installer wrapper | `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9` |
| Guide | `621eac63896e9215449b377ffc544f950c5d63652c585c0397ea7d2ae2716618` |
| Prior native v1 | `1150cf247c713c24d6f0ae07a4bb06383c3bbe743d2c44b99f93d61d08e0dc13` |
| NanoBrain | `40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae` |
| postgres | `f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d` |
| psql | `95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7` |
| Instance script | `e3d0298efaa945b476c18b10e72c20d7a0fc89cbb502a1d309e4adf5289bc606` |
| Sealed set | `ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b` |

Run from the repository root in a shell with the retained read-only inputs. Each run invokes `sh blood/upgrade/instance.sh /private/tmp/cbnb.Dm4ClOLZ /private/tmp/cb-restore.YbMSHDJa/verified-toolkit/libexec/conductor-memory` internally. The runner limits service access to the private loopback ports, verifies Unix-only PostgreSQL, uses synthetic fixtures and stops the processes it started. [Cleanup](cleanup.txt) confirms all 12 distinct private roots were removed. The blind scorer and new checks exit 1 for the recorded misses. Raw suite exit 0 alone indicates collection completed.

```sh
umask 077
Q="$PWD/blood/qa_embedding"
O="$Q/qa_1f1ed3a0"
T=$(mktemp -d /private/tmp/qa-memory.XXXXXXXX)
shasum -a 256 -c "$O/pins.txt"
shasum -a 256 -c "$Q/qa_1150cf24/pins.txt"
trial() {
    label=$1
    shift
    python3 -IB "$O/run.py" "$@" > "$T/$label.json" 2> "$T/$label.log"
    echo $? > "$T/$label.rc"
}
trial blind blind
trial controls controls
trial refresh refresh
trial damage-2 refresh --damaged --record=2
trial damage-3 refresh --damaged --record=3
trial full-2 checkpoint --record=2
trial full-3 checkpoint --record=3
trial loss loss
trial scope scope
trial direct direct
trial edge edge
trial topics topics
python3 -IB "$Q/qa_4363bb3d/blind_totals.py" "$T/blind.json" > "$T/blind-aggregate.json"
python3 -IB "$O/regressions.py" "$T"
python3 -IB "$O/check.py" "$T"
```
