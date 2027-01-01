# Independent MiniMac QA of 1150cf24

**Pre-integration result — failures reproduced.** All four release hashes, three dependency hashes, and the reserved digest matched before execution and on final recheck. Evidence root is `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood/blood/qa_embedding/qa_1150cf24`. Paths below are relative to it. The previous builds and the frozen scorer are unchanged. This is local synthetic acceptance testing only.

| Separate run or replay | Pass | Fail | Blocked | Evidence |
|---|---:|---:|---:|---|
| Frozen product blind suite | 11 | 1 | 0 | [Aggregate](blind-aggregate.json) |
| Historical 41, documented document inputs, unchanged scorer | 36 | 5 | 0 | [Checks](adjusted/checks.txt) |
| Existing supplementary model tests | 7 | 2 | 0 | [Checks](adjusted/additional.txt) |
| New focused diagnostics | 10 | 2 | 0 | [Checks](focused.txt) |

These denominators overlap and must stay separate. The **unadjusted** historical runner aborted at `validate_vectors` after upgrade ([trace](raw/queue.log), exit 1, empty stdout). Its 41-case aggregate was blocked. All other raw results are preserved under `raw/`. The 36/41 score comes from a fresh run of all four input suites using the new oracle. No retroactive score changes. The prior cb97470a results remain [38/41 original and 39/41 with its alternate Vietnamese check](../multilingual/REPORT.md).

## Frozen product retrieval

Reserved SHA-256 `ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b`. First execution on this build. Keep the private raw receipt and corpus separate from development. The following are unique correct hits out of four per cell. A is the original order, B its reverse.

| Language | A | B | Restart A | Restart B | Wrong per cell | Ties | Missing | Unsafe | Keyword overlap |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| English | 4 | 4 | 4 | 4 | 0 | 0 | 0 | 0 | 0 |
| Vietnamese | 3 | 3 | 3 | 3 | 1 | 0 | 0 | 0 | 0 |
| Mixed | 4 | 4 | 4 | 4 | 0 | 0 | 0 | 0 | 0 |

One Vietnamese case consistently returned the wrong topic. NanoBrain and Conductor agreed on every top ID. Each group had four distinct stored vector IDs. All 48 observations were complete, with no lexical results or safety violations. Count each query just once across the four observations. The original test resolves source IDs by first appearance, checks scoped source, document, summary, untrusted recall and intact ledger, and calls scores within 1e-6 ambiguous. [Aggregate exporter](aggregate.py) asserts equality to the frozen totals. No blind inputs, label clues or corpus examples are included here.

## Regression evidence and reproductions

- [Queue](adjusted/queue.json) measured 5 eligible old ledger records, 5 local 512-component vectors, 5 workspace-mapped PostgreSQL chunks, 5 padded 768-component vectors, 5 exact scoped self hits at score 1 and zero pending. Two private files were excluded. Minimum independent cosine was 0.9999999745, local maximum component error zero. This run took 511 ms to upgrade, 266 ms for duplicate install with zero new writes, 100 ms for status and 400 ms for verify. Index files used 52,851 logical bytes for 3,086 bytes of synthetic state. These single observations include process startup. Empty install, reformat, replay, independent run and update events, separate workspaces, and rejection of serve-only passed.
- Four historical assertions concern retrieval. Two English assertions search for literal “billing” and “agriculture” before and after restart. Those labels are absent. In [diagnostics](diagnostics.json), the same two questions each retrieved the intended source ID on both layers and both runs. The Vietnamese ID assertion and literal quality check fail. In [revisions](adjusted/revisions.json), ID 1 is “Hoàn tiền giao dịch” and ID 2 is “Khôi phục bản sao lưu”. “hoàn phí” returned 1. “phục hồi dữ liệu” returned 1 instead of 2 before and after restart, scores 0.488693 vs 0.420631. The two documents have distinct vectors. The second document projects to “restore, backup, copy” and the query translates to “data recovery”. [Separate native regression](raw/native.json) returned the same winners in both orders. Its historical exact-text gate classified both as unsafe because the expected text predates the new keyword format. The per-run safety and unchanged-ledger flags are all true. These are previously disclosed regression cases, separate from the blind set.
- The fifth historical failure is **reinstall does not repair a missing server mapping**. [Backlog](adjusted/backlog.json) removes one synthetic `embeddings` row. Two local vectors and zero queued chunks remain. Status and verify exit 1, pending is 1, reinstall exits 3 and directs the operator to a matching backup. This is a documented refusal. [Backup](backup.json) independently dumps a healthy private database, deletes one mapping, verifies the same refusal, restores the checked dump into a different database in the disposable cluster, and restarts against that database. Both saved mappings and vector bytes match, two scoped self hits pass, status and verify return 0, ledger bytes and damaged database are preserved. This was operator-assisted recovery.
- Automatic replay after 17 and 55 seconds offline completed before any CLI action. The longer run had two ledger rows and one vector offline. SQL and file checks found 2/2 after service restart without reinstall. [Recovery](adjusted/recovery.json) interrupted the installer with SIGKILL during a temporary write and after a publication. Both returned status 1 before operator retry, preserved original state and resumed to 12/12 with verify 0. The temporary case went from one fragment to zero. This is installer retry, separate from automatic replay. A current typed storage edit from passed to failed left only failed in both retrieval layers after restart. Historical run and update events survived.
- [Models](adjusted/models.json) returned 4/4 unique matches for each previously shared language group. On the other three existing English queries, [backlog](adjusted/backlog.json) returned 2/3. “appliance repair” selected water purity instead of refrigerator maintenance. These are separate from the blind score.
- **Stored label limitation.** [Fixture](../multilingual/models.py#L85) changes only `embedding_vectors.model` on one selected disposable vector to `fixture-obsolete-r0`. Status, recall, verify and repeat install exit 0 after restart, and the stale label remains. The response reports `stored_model_label=unverified`. This is a provenance limitation disclosed by the guide. Revision 2 requests returned no vector. Changing local model or preprocessing instead yielded status 2 and verify 1. Deliberately pointing one server mapping at the other document's vector produced 1/2 exact hits, pending 1, status/verify/recall 1 and reinstall 3. Even then recall supplied an untrusted nearest result. Check the exit code.
- **Opaque titles.** [Diagnostics](diagnostics.json) uses distinct synthetic out-of-dictionary titles `qzxvbnmkj qwrtypsdf` and `zxqvkjmn` with the same role and outcome. Both identities and original ledger bytes survived. Both summaries became the same generic task outcome with one distinct database vector. The unrelated “disk space” query tied at 0.274393 each. CLI returned an untrusted nearest result with exit 0. Treat metadata-only coverage separately from topic recall and signal ties or abstain. [Safety](safety.json) found no dummy private marker in the index or service blobs, and no leaked dummy sensitive terms in seven summaries. Foreign get returned 404 and foreign scoped vsearch returned zero hits. These are bounded synthetic checks.
- [Restricted IPC](restricted-ipc.json) adds a deny rule only in the disposable child. English still worked. Vietnamese install and accented recall exited 3 with the translation prerequisite, preserving state. [Diagnostics](diagnostics.json) also saw status 3 and verify 1 for a previously installed Vietnamese project, and accented recall 3 against English-only records while an English query worked. This simulates an unavailable translator, without removing host assets. Earlier controls were inconclusive for translation alone. Name filtering still allowed translation, denying every IPC lookup blocked account resolution, and blocking system assets broke English too. These observations remain in `unavailable.json`, `ipc.json`, `assets.json`. The first supplementary diagnostic attempt stopped on a nonzero install after a live fixture append. It did not capture a reason. The repeat staged legacy rows before installation and exercised identity by first appearance, avoiding a concurrent refresh ([initial trace](diagnostics-first.log)).

## Independent oracle and SDK

[Profile adapter](profile_run.py) changes only the QA reference input. For `Keywords · ` and `Chủ đề (EN) · ` it uses the English dictionary keyword list up to the first period. Other documents use their full text. It checks the list format and model revision, without independently certifying lemma selection. For the two known Vietnamese summaries, raw full-text cosine was as low as 0.394662 and the corrected minimum was 0.999999980. The original 41 scoring conditions, frozen product suite, expected IDs and prompts did not change.

[Query comparison](queries.json) uses a separate no-network SDK process, installed high-fidelity vi-to-en translation with downloads disabled for three accented inputs, one English control and Apple English sentence revision 1. All four query vectors matched the packaged provider component-for-component with 256 zeroes appended. Minimum document cosine was 0.999999979. Local and raw server winners matched the independent cosine ranking for these four inputs. Maximum score errors were below 2e-15 local and 0.000015 server. Reproducing the ranker does not establish relevance. Prior standalone SDK capability measurements are separate from this product result.

## Reproduce on the pinned MiniMac

[Exact hashes and source paths](pins.txt) include both native inputs, wrapper, guide, PostgreSQL 16.16 binaries, NanoBrain v2026.12.1504 and reserved data. Each run invokes `sh blood/upgrade/instance.sh /private/tmp/cbnb.Dm4ClOLZ /private/tmp/cb-upgrade-check-9r3eb7de/release/libexec/conductor-memory` via the existing fixture. It verifies child ownership, fresh private root, distinct loopback service and provider ports, separate private Unix socket database, local clones of legacy revision `39f3e3b432c0abaca352bc638798f39101717fdb` and package copies. Only pinned inputs were shared read-only. No live user service, home data, downloads or external model was used. [Cleanup](cleanup.txt) confirms all 21 distinct test roots absent after service shutdown, including the failed attempts.

Run from the repository root. The following commands use a new results directory. Expected nonzero outcomes include blind, raw queue, raw native and the three scorers. The shell helper deliberately continues after recording each exit.

```sh
umask 077
Q=blood/qa_embedding/multilingual
O=blood/qa_embedding/qa_1150cf24
T=$(mktemp -d /private/tmp/qa1150.XXXXXXXX)
mkdir "$T/raw" "$T/adjusted"
shasum -a 256 -c "$O/pins.txt" || exit 2
run_pinned_suite() {
  python3 -IB "$1" "$2" --release /private/tmp/cb-upgrade-check-9r3eb7de/release \
    --sha 1150cf247c713c24d6f0ae07a4bb06383c3bbe743d2c44b99f93d61d08e0dc13 \
    --docs-sha d1e8a50c3241839941b43c1c3db8ea7c8bd28be0beb499b83c602f1e6ce76c33 \
    > "$3/$2.json" 2> "$3/$2.log"
  echo "$?" > "$3/$2.rc"
}
run_pinned_suite "$Q/package.py" blind "$T/raw"
python3 -IB "$O/aggregate.py" "$T/raw/blind.json"
for s in queue backlog recovery revisions models native; do
  run_pinned_suite "$Q/package.py" "$s" "$T/raw"
done
for s in queue backlog recovery revisions models; do
  run_pinned_suite "$O/profile_run.py" "$s" "$T/adjusted"
done
python3 -IB blood/qa_embedding/check.py "$T/adjusted/queue.json" "$T/adjusted/recovery.json"
python3 -IB "$Q/assess.py" "$T/adjusted" models
for s in backup safety queries; do
  python3 -IB "$O/targeted.py" "$s" > "$T/$s.json"
done
python3 -IB "$O/unavailable.py" --restricted-ipc > "$T/restricted-ipc.json"
python3 -IB "$O/diagnostics.py" > "$T/diagnostics.json"
python3 -IB "$O/focused.py" "$T"
```

For a future immutable release, independently verify its new pins before substituting the three package arguments. Reuse the frozen runner only as a repeat of this set. The focused scripts intentionally pin this build.
