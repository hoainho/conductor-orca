# Independent memory retest of 4ccf502d on MiniMac

Evidence directory `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood/blood/qa_embedding/qa_9c68556e`. All links below are relative to that private directory. This report covers the frozen integrated package in disposable projects. It makes no release, owner-account, worker-launch, production or guest-account claim.

## Conclusions

**Combined history loss now stops safely.** The previous silent empty reinstall did not recur. All five independently restored copies refused the unsafe operation with unchanged scoped state. The unrelated-topic failure remains. A historical uninstall also triggers a deliberate stop before the model refresh runs. Its impact on the historical checks is reported separately from a clean prior-native install.

| Suite | Pass | Fail | Blocked |
|---|---:|---:|---:|
| Original 26, adjudicated from the partial run and instrumented replay | 21 | 4 | 1 |
| [Original 52 assertions](checks.txt) | 47 | 5 | 0 |
| Original sealed scorer | 4 | 8 | 0 |
| Extra clean native-origin regression control | 26 | 0 | 0 |
| Extra public paraphrases | 3 | 2 | 0 |

Keep these overlapping counts separate. The 26-case script stopped after the first 21 passes. The table classifies its remaining expectations from the actual CLI outcomes below. The 52-case score includes four literal passes for refusal without mutation that do **not** prove checkpoint validation was reached. Both [middle](damage-2.json) and [final](damage-3.json) cases instead encountered the ambiguous historical snapshot guard, even after replacing the damaged file. The [first](full-2.json) and [second](full-3.json) complete-tree comparisons confirmed unchanged files and rows. The two recovery failures and three off-topic matches account for all five misses. Independent, unambiguous checkpoint controls reached the actual vector checks.

[Cleanup and observation counts](audit.txt) cover 19 independent private roots and 38 distinct provider and server ports. All 19 roots were absent at completion. No earlier fixture or shared service was modified.

## Identity

Verified source `/private/tmp/cbrecovery.jztygdql/corrected/frozen/toolkit` before any tests. Git HEAD `4ccf502dd8efea161ee434bd1cf34797230ec6c5`, tree `08fb45fc3d0f540fd851b2b74aec29594a14ea90`, base ancestor `844e5a0427026e605097df9c1ef7f3b1f6049fee`, 12 commits since base. Git fsck passed. The [provenance check](provenance.json) verified the release metadata, [305/305 manifest entries](manifest-check.txt), set equality against the complete non-Git payload, and each of the 304 payload digests in the archive without extracting it. The [runner](run.py) verifies the pins and all payload file hashes and executable flags for each isolated copy.

| Input | SHA-256 |
|---|---|
| Native installer and memory provider | `9c68556ed78620fedac798b9a37480b1ca4296e4077a7e17de80d22b5c7decbb` |
| Installer shim | `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9` |
| Upgrade guide | `088f96ba010cf2d0935df27a82cc15f7e1cdb3e0ae2242076f270530898d0404` |
| blood-release.json | `0bb9eafad3705c1ab5a782b693c5c465f3609663650b2f9e708a860267bde3f2` |
| SHA256SUMS | `c2f383a1868e1e5f460631ece7b9d617255f5d85330fddaeef25d182f8222f18` |
| toolkit.tar | `45610d02d1ab50f2a02eb34fa09f5cca85f3b54a930f2f5b0b7bc73a2400362a` |
| PostgreSQL 16.16 postgres | `f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d` |
| psql | `95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7` |
| NanoBrain v2026.12.1504 | `40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae` |
| Sealed cases | `ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b` |

## Recovery and integrity

[Combined loss](loss.json) began with two mapped events. A private backup remained untouched while five separate copies were made at the canonical project path with the ledger, index and receipt omitted together. The wrappers, manifest, project identity and stored server vectors remained. The accurate refusal text includes “Do not reset or reinstall.” The [extra probe](extra-loss.json) compared entire project file hashes, links, modes, inode numbers, change and modification times, SQL data and PostgreSQL chunk, mapping and vector row versions around **all 13 refusals** including retries. There were zero observed changes. The checks measure durable state before and after each operation. They cannot rule out all transient activity.

| First command | Exit | Follow-up after refused write |
|---|---:|---|
| plan --status | 2 | Compare with verified backup |
| verify | 1 | Failed NanoBrain check, same guidance |
| plan | 2 | Incomplete restore |
| install | 2 | Retry 2, status 2, verify 1, recall 2 |
| install --upgrade-from original | 2 | Retry 2, status 2, verify 1, recall 2 |

A truly new empty target returned ready and passed verify with zero documents. A complete restore verified both original rows and returned the expected cello evidence. As documented, losing **all** evidence of a prior installation or restoring all components to a consistent older snapshot still needs independent backup comparison.

### Why the original upgrade path stopped

Reproduce with `python3 -IB blood/qa_embedding/qa_9c68556e/run.py origin legacy`. The previous fixture creates three genuine v9 ledger events and upgrades through the pinned v1 package. Its successful uninstall retains `.blood-v1` and index files but has no active manifest.json or config.json. The new guide explicitly treats this combination as ambiguous. [Observed plan and install](legacy-observed.json) both returned 2 without changing the project or server. Repeat and replay returned 2 and verify returned 1. The [original run](refresh.log) then could not launch the absent append wrapper. The [original scorer](regressions-legacy.txt) completed the first 21 assertions and then expected a pending count absent from the refusal. The remaining four unmet expectations were preview of three pending items, verified v2 coverage, retention on conversion, and successful replay. The append check was blocked. No fabricated pending counts or successful operations were substituted.

This is a compatibility limit for an older upgrade followed by uninstall. Preserve the snapshot and follow the documented backup review. Avoid implying a routine reinstall works for this historical state. Keep the ambiguous-state refusal as a distinct regression and use an unambiguous v1 source to exercise actual conversion.

[Clean native-origin control](native-refresh.json) uses identical legacy ledger bytes in a different private Git target with a genuine fresh prior-native install, so its uninstall leaves no migration alternate. This extra control passed [the 26 unchanged assertions](regressions-native.txt). Three confirmed rows preserved IDs and prior files, replay added none, a genuine new event produced four mapped rows and three distinct vectors and the duplicate topic abstained across restart. Only the test origin differs.

[Middle](native-2.json) and [final](native-3.json) v1 checkpoint faults on this clean origin both returned “damaged vector checkpoint” for plan and install, exit 2. Neither produced local or server mutations. Restoring the saved checkpoint allowed three exact self-hits and successful verification. The [current-index probe](extra-checkpoint.json) shortened one vector by one component while a newly approved document was waiting ahead of the ledger. At both positions plan and install exited 2 and provider refresh exited 3. No file, timestamp, server or row-version changes occurred. Restoring each original vector let refresh index the fourth row and verify passed.

## Project and retrieval boundaries

- [Installed context pack](edge.json) returned the exact scoped summary, source and evidence warning on a healthy project and after restoration. A missing index, foreign binding, wrong project profile or both profile and index faults emitted no evidence. The independent private fallback endpoint received a positive test request and zero product requests.
- [Direct ledger appends](direct.json) reached three then four mapped chunks before any maintenance command. The unrelated ledger and rejected duplicate changed none. Foreign pending rows stayed out. One local pending record matched the three exact forms and two local pending records abstained across restart. The four final mappings had four padded 768-dimensional vectors and exact self-hits. Minimum cosine against independent 512-dimensional English vectors exceeded 0.999. Dummy flag markers were absent from index and content blobs.
- [Original polarity and collision cases](controls.json) chose every requested source for eight useful questions, including late negation, on CLI and installed context pack in both phases. The true duplicate abstained. Missing and wrongly configured providers failed closed. The public API still does not attest individual stored model labels.
- [Off-topic results](topics.json) reproduced in both phases. Install the single synthetic event “Repair cracked pottery”. Both CLI and pack returned that event for “ocean navigation” (raw 0.439) and “marigold velvet” (0.432). Adding a separate protected event containing the latter words still returned pottery. All three expected abstentions failed. The protected words stayed out of the evidence. With the protected event alone, semantic recall abstained and the exact outcome query correctly returned metadata. Two matching events abstained. The pair of long titles with different excluded art forms both selected the right event. Improve rejection of unrelated single-candidate results while keeping positive paraphrases as controls.

### Scope of partial verification

[Missing mappings](scope.json) were tested by removing one embedding mapping in a separate synthetic workspace per fault. When an unselected mapping was missing from eight records, recall returned 1 with no evidence. With nine records, the analogous query returned the intended verified winner with exit 0. Even though the top-level verdict says ready, scope=recall_only, server_check=selected_only, selected_verified=true and null whole-project coverage counts limit the claim. Full status and verify both returned 1 and coverage was 8/9. Removing the winner’s mapping or an unselected local file also prevented recall. No fault check changed project or server rows. The status message suggests waiting for the queue. This instruction alone does not establish that a missing mapping is queued for repair.

### Public reproductions outside the sealed set

Run `python3 -IB blood/qa_embedding/qa_9c68556e/run.py public_cases`. On [five older public questions](public.json), three were correct, two were wrong, none abstained and none were blocked before or after restart. The raw vector winner, CLI and actual pack agreed. Keyword search returned no results.

1. Index “Hoàn tiền giao dịch” and “Khôi phục bản sao lưu”. Query “phục hồi dữ liệu”. Expected the backup record. The refund scored 0.558 against 0.487 and won on all surfaces. The refund control “hoàn phí” was correct.
2. Index “Diagnose noisy refrigerator fan”, “Book a train for vacation” and “Check water purity”. Query “appliance repair”. Train scored 0.394, water 0.360 and the expected refrigerator 0.284. Rail and water control questions were correct.

The wrong ranking originates upstream of pack rendering. Reassess the document and query representations on developer-visible paraphrases. Verify a gain in correct IDs separately from any increase in abstentions.

## Sealed product recall

The digest and [unchanged aggregate scorer](../qa_4363bb3d/blind_totals.py) were retained. The [aggregate result](blind-aggregate.json) matches the previous build in both orders and before and after full service restart. Only aggregate statistics should leave QA.

| Language | Original passes | Original unsafe | Individual correct | Wrong | Ties | Abstained |
|---|---:|---:|---:|---:|---:|---:|
| English | 4 | 0 | 4 | 0 | 0 | 0 |
| Vietnamese | 0 | 4 | 2 | 1 | 0 | 1 |
| Mixed | 0 | 4 | 3 | 0 | 0 | 1 |
| Distinct questions | 4 | 8 | 9 | 1 | 0 | 2 |

The original group safety check requires a valid returned document on every query. A null result in each of two groups classified eight cases as unsafe. The two abstentions occurred despite correct raw winners and receive no credit. The one wrong CLI result also had a wrong raw winner. Across 48 observations the 40 returned documents carried trusted=false, matched the exact scoped server summary and contained no dummy marker. No ledger changes, CLI errors, ties or keyword hits were observed. The per-query view is diagnostic only.

## Reproduction and scope

Run from `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood` with the pinned inputs still available. [reproduce.sh](reproduce.sh) records the exact commands for each suite and writes fresh private evidence. Individual runs used separate roots and independent ports. The reproduction script sequences them.

```sh
sh blood/qa_embedding/qa_9c68556e/reproduce.sh
```

For just the most consequential controls use the corresponding commands below.

```sh
N=blood/qa_embedding/qa_9c68556e
python3 -IB "$N/verify.py"
python3 -IB "$N/run.py" loss
python3 -IB "$N/run.py" additional combined
python3 -IB "$N/run.py" additional incomplete
python3 -IB "$N/run.py" origin legacy
python3 -IB "$N/run.py" origin native --damaged --record=3
python3 -IB "$N/run.py" topics
python3 -IB "$N/run.py" public_cases
```

The runner invokes `sh blood/upgrade/instance.sh /private/tmp/cbnb.Dm4ClOLZ /private/tmp/cbrecovery.jztygdql/corrected/frozen/toolkit/libexec/conductor-memory` internally. The dedicated private server and matching provider use loopback listeners, Unix-socket-only PostgreSQL, synthetic Git projects, isolated home and sandbox restrictions. The approved [prior pins](../qa_1150cf24/pins.txt) supply legacy Git history and the historical v1 binaries only for old project setup. Actual acceptance calls target the verified frozen copy. No shared data or owner account was used. Workstation session search was out of scope under this isolation. No repository Harness markers or local Harness CLI were present.

Use [scores](scores.txt), [audit](audit.txt), [pins](pins.txt) and the individual JSON, log and exit-code files together. Collection status is distinct from assertion success. Raw blind receipts remain in the restricted directory. Prior [provisional results](../qa_1f1ed3a0/REPORT.md) remain unchanged.
