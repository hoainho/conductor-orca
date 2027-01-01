# Offline multilingual QA on MiniMac

**An offline path worked in the SDK probe.** The installed Apple high-fidelity Vietnamese-to-English translator ran under the original file restrictions with all network access denied in the test process. Translating Vietnamese summaries and queries before applying the same English Apple sentence model improved top-1 retrieval from 1/4 to 4/4. This path was tested separately from the packaged provider. The package used `apple-en-512-r1` and reported Vietnamese semantics unverified.

## Results by build

| Scope | Passed | Failed | Blocked | Evidence |
|---|---:|---:|---:|---|
| Prior 3da4e6d0, preserved | 34 | 7 | 0 | [Historical report](../REPORT.md) |
| cb97470a, original checks | 38 | 3 | 0 | [Unmodified score](cb97470a/checks.txt) |
| cb97470a, one corrected assertion | 39 | 2 | 0 | [Corrected score](cb97470a/corrected.txt), [new native rerun](cb97470a/native.json) |
| cb97470a, separate model and holdout diagnostics | 4 | 5 | 0 | [Checks](cb97470a/additional.txt), [evidence](cb97470a/models.json) |

The two 41-case scores describe the same base run. [assess.py](assess.py) replays the old scorer byte-for-byte, then replaces only the check that searched Vietnamese summaries for English words “billing” and “recovery.” A fresh native run used independent projects in both insertion orders. It required the intended IDs, exact safe Vietnamese summaries, correct workspace, document and source, matching text, untrusted recall flag, no exclusion marker, no keyword results, intact ledger and unique ranked winners before and after restart. IDs 1 and 2 won for `hoàn phí` and `phục hồi dữ liệu` with margins 0.061 and 0.079 in both orders. These two known examples do not establish general Vietnamese semantics.

All current receipts record the installer and matching provider SHA-256 `cb97470a23d9bc0f6927509d29fc668c9eb30e9f5926780ffff7e81cbb4d4fee`. The wrapper, upgrade guide, NanoBrain and PostgreSQL pins are in `verified_sha256`. The six fresh service runs used separate temporary roots, v2026.12.1504 regular serve with the local adapter, separate loopback ports, private Unix-socket PostgreSQL 16.16 and the published instance script. All roots were removed after shutdown. The test did not use a live workspace, hosted provider or model download.

### What changed from 3da4e6d0

- [Queue](cb97470a/queue.json) shows five genuine legacy ledger records, five documents, five local vectors, five workspace-matched database mappings, five padded 768-dimensional vectors, five independently verified self hits and zero pending chunks. Minimum independent Apple cosine was 0.999999976. The five-row upgrade took 476 ms in this run. Format-only changes and replay were stable. Run and update events remained distinct. Serve-only was correctly refused.
- [Revisions](cb97470a/revisions.json) shows only current failed for all three storage probes after restart. Raw NanoBrain and Conductor both stopped returning the obsolete passed revision.
- [Backlog](cb97470a/backlog.json) shows successful automatic recovery after 55.01 seconds offline, with two verified mappings before any status, verify or reinstall. The separate 17-second run also recovered. The original three English holdouts had distinct vectors, yet “drinking quality” ranked refrigerator maintenance first. Only two of those three queries matched the intended topic.
- [Recovery](cb97470a/recovery.json) shows both real SIGKILL runs resumed to 12/12 and verified. One .vector-* temporary file remained after the interrupted write. Logical index bytes after recovery were identical in both cases. The package documents retention of unverified fragments. A separate one-mapping deletion in the synthetic database correctly produced status and verify exit 1 with one server mapping, two local vectors, zero database chunks pending and one incomplete record. Reinstall exited 3 and prescribed restoration. Automatic mapping repair and orphan removal remain the two failed expectations.

### Separate compatibility and retrieval tests

The provider reproduced its stored vector at cosine 0.99999998 and returned no vector for an unsupported revision. Denying model access exited 3 with the original installation unchanged. In [models.py](models.py#L83-L85), the fixture changes only `embedding_vectors.model` to `fixture-obsolete-r0` for the one stored vector selected through the project's chunk and embedding mapping. Its 768 values are unchanged. After restarting, status, recall, verify and reinstall all returned 0. The obsolete label remained. Self-similarity therefore cannot attest model provenance. Validate model identity, revision, preprocessing and dimensions for both document and query, and mark stale mappings incomplete until compatible reindexing is verified. This is a metadata fault injection, not an observed upgrade between two installed models.

[Independent synthetic topics](prompts.json) span passenger rail, horticulture, veterinary care and firefighting. With the actual package, unique correct results without a lexical hit were **0/4 Vietnamese, 1/4 mixed and 0/4 English**. All four Vietnamese and all four English rows projected to identical generic summaries within each group, while the mixed set had two distinct representations. The original synthetic ledger bytes were preserved. Once the summarizer loses the topic, translating its generic output cannot recover the intent. Maintain the privacy boundary and avoid sending arbitrary ledger text or private content into any translator.

## Separate Apple SDK capability

[Probe.swift](Probe.swift) uses the public macOS 26.4+ Translation interfaces, as declared in the installed SDK's `Translation.swiftinterface`, plus the revision and language catalog in `NLEmbedding.h` and `NLContextualEmbedding.h`. No live documentation service was queried. The Vietnamese word and sentence revision sets were empty. The catalog listed one shared Latin model with assets. No contextual compilation or repeated load attempt was made.

`LanguageAvailability(preferredStrategy: .highFidelity)` returned installed for vi to en. The low-latency strategy returned supported only. The probe requires an installed pair, `TranslationSession(installedSource:target:preferredStrategy:)`, downloads disabled and a ready session. It never requests assets. The SDK test reads synthetic strings, specifies the input language, translates both sides in separate processes, and passes only English text to the same revision-1 512-dimensional model. English-only inputs pass through unchanged. The runner exits 3 when neither strategy produces a complete run. Its reference ranker rejects mismatched profiles and abstains on identical vectors. This is an application of public APIs, with no guarantee of Apple endorsement for a particular retrieval pipeline.

| Document / query | Raw English model | With high-fidelity translation | With translation and zero source and translated token overlap |
|---|---:|---:|---:|
| Vietnamese / Vietnamese | 1/4 | 4/4 | 3/3 |
| Mixed / mixed | 4/4 | 4/4 | 2/2 |
| English / English | 3/4 | 3/4 | 3/4 |
| Vietnamese / English | 1/4 | 2/4 | 1/3 |
| English / Vietnamese | 1/4 | 4/4 | 2/2 |
| Mixed / Vietnamese | 2/4 | 3/4 | 1/1 |

The last column filters pairs by exact case-folded word overlap against the intended document. It does not eliminate shared stems or synonyms. Ranking uses cosine alone, with inverse order checks, four distinct document vectors per group and no IDs or lexical fallback. [First run](capability.json) and [second run](second_run.json) agreed on all ranked results. These are small synthetic probes, with manually specified language groups. No automatic language detection, broad multilingual quality, OS service internals or clean guest account have been verified.

For a clean guest test, use Apple silicon with the same installed SDK and runtime, an already-installed high-fidelity vi to en pair visible to that account and English sentence revision 1. Run the same sandbox unchanged. A missing pair, non-ready session or unavailable English model must leave multilingual coverage unverified. Record the OS, strategy and preprocessing profile on both sides and rebuild indexes on changes. Translation asset revision identity was not exposed by this probe.

## Reproduction and blind retest

Run from the repository root with Python 3.12, local PyYAML for the old toolkit and the pinned preinstalled dependencies. The SDK probe needs no database. The following commands keep new evidence separate from saved files.

```sh
Q=blood/qa_embedding/multilingual
T=$(mktemp -d /private/tmp/nl-qa.XXXXXXXX)
python3 -IB "$Q/probe.py" > "$T/sdk.json"
for suite in backlog queue recovery revisions models native; do
  python3 -IB "$Q/package.py" "$suite" > "$T/$suite.json" || break
done
python3 -IB "$Q/../check.py" "$T/queue.json" "$T/recovery.json" > "$T/checks.txt"
python3 -IB "$Q/assess.py" "$T"
python3 -IB "$Q/assess.py" "$T" models
```

The last three commands each exit 1 for the recorded failures. To replay just the saved evidence use `python3 -IB "$Q/assess.py" "$Q/cb97470a"` with or without `models`.

For the next immutable checkout, supply the path and independently provided hashes. The runner checks both native binaries against the same digest. It uses the same private dependency prefix and the repository's `blood/upgrade/instance.sh` with the matching provider. The wrapper digest defaults to the current wrapper. Override it with `--wrapper-sha` only for a separately pinned change.

```sh
python3 -IB "$Q/package.py" blind --release "$NEXT_RELEASE" --sha "$NEXT_BINARY_SHA" --docs-sha "$NEXT_GUIDE_SHA" > "$T/blind.json"
python3 -IB "$Q/package.py" models --release "$NEXT_RELEASE" --sha "$NEXT_BINARY_SHA" --docs-sha "$NEXT_GUIDE_SHA" > "$T/models.json"
python3 -IB "$Q/assess.py" "$T" models
```

The blind set is frozen at SHA-256 `ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b`. Only the digest and structure have been checked. **No blind retrieval has been run.** Keep the reserved prompts away from implementation and tuning. [identity.py](identity.py) derives IDs by first appearance in two opposite insertion orders and repeats queries after restart. Four independent topics per language yield twelve query cases. Each case counts once across the observations. It separates ambiguous scores within 1e-6, incorrect winners, incomplete output, keyword overlap and safety failures from unique hits. The blind scorer uses no label substrings. The pre-existing 41 checks and all additional probes stay separate.
