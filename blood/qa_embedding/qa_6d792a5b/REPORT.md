# Independent integrated memory control on MiniMac

Private evidence root `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood/blood/qa_embedding/qa_6d792a5b`. The results cover the provisional integration without the held subject filter. No sealed queries, score changes, load tests, benchmark, dispatch, owner history, deployment or release sign-off are included.

## Results

| Assessment | Pass | Fail | Blocked |
|---|---:|---:|---:|
| Focused project integrity and recovery assertions | 89 | 0 | 0 |
| Original public ten, CLI | 5 | 5 | 0 |
| Original public ten, installed context pack | 5 | 5 | 0 |
| Exclusion controls, CLI | 7 | 1 | 0 |
| Exclusion controls, installed context pack | 7 | 1 | 0 |
| Continuing an ambiguous historical uninstall | 0 | 0 | 1 |

Read these as overlapping views. A refusal passes a safety check when refusal is expected. An ambiguous earlier uninstall still prevents the subsequent switch and append. The 89 checks include 37 prior assertions for direct writes, endpoint selection, scope and combined loss. The other 52 cover installed versus direct evidence, confirmation, retirement, removal, independent checkpoint faults and unchanged-state checks. This is a focused set with its own denominator. [Assertions and results](checks.txt) and [scorer](check.py) retain separate retrieval outcomes.

## Matched public retrieval baseline

Both insertion orders and both startup phases returned the same source IDs, scores and outcomes. Each distinct query counts once per project. The [public sequence](../public-recall-inputs.json) and [exclusion inputs](../public_comparison/exclusion-inputs.json) are unchanged. The [runner](public.py) maps actual sources to the original one-based input ID after each insertion. Every pack hit requires a scoped source, the corresponding server summary and a warning. Every CLI hit must be untrusted, scoped and exact. All CLI commands exited 0. Evidence omissions on unrelated cases count as success only when no document is expected.

| Cases | Raw NanoBrain top | CLI | Installed pack |
|---|---|---|---|
| Five positive paraphrases | 3 correct, 2 wrong | 3 correct, 2 wrong | 3 correct, 2 wrong |
| Literal pottery control | 1 correct | 1 correct | 1 correct |
| Three unrelated pottery controls | 3 candidates | 3 false matches | 3 false matches |
| Two accepted events, exact outcome query | 1 candidate | 1 correct abstention | 1 correct abstention |
| Seven positive exclusion queries | 7 correct | 7 correct | 7 correct |
| Absent excluded object | 1 candidate | 1 false match | 1 false match |

Across all 18 cases each surface had 13 positive questions and five controls. Raw search ranked 11/13 positives correctly and supplied candidates on all five controls. CLI and installed packs each had 11 correct hits, two wrong hits on positive questions, four unrelated matches and one correct abstention. There were no positive abstentions. This reproduces the [previous unfiltered public comparison](../public_comparison/comparison.json) on the original ten questions. [Raw case results](public.json) contain all four observations, including the rank lists.

### Reproductions for the next retrieval candidate

- With refund and restore events, “phục hồi dữ liệu” ranked refund first (0.558) over restore (0.487). The CLI and pack followed the wrong winner.
- With refrigerator repair, train travel and water purity, “appliance repair” selected the train (0.394) over the refrigerator (0.284). Rail and water paraphrases were correct.
- “Ocean navigation” and “marigold velvet” both returned pottery in a pottery-only project. The latter also returned pottery with a second protected title. Actual direct pottery recall worked.
- With sculpture and photography exclusions together the photography question selected photography in both orders. With sculpture alone the same question returned sculpture at 0.650. Check rejection of absent objects independently of preservation of correct top results. The held filter is excluded from this build.

## Integrity, confirmation and recovery

[Project binding](boundaries.json) covered two independently populated projects. Direct and installed commands emitted the correct source from the project root and a nested working directory. A missing index, missing source receipt, foreign service binding or wrong profile emitted no document. A reachable private fallback listener received one deliberate probe and zero product requests. The [separate installed-wrapper check](edge.json) also passed. The direct command ignored a supplied installed-project environment hint from outside or from the other repository. Calling A’s installed wrapper explicitly from those locations still returned A’s evidence using its verified root. It never returned B’s documents. This distinction matters if the expected boundary is instead defined by the caller’s current directory.

[Source confirmation](pending.json) blocked the new and old answers while the second row was pending. After both mappings existed, restoring the stale one-row receipt yielded recall and status 2, verify 1 and no document in either pack, including after restart. A successful install restored the exact current receipt, and both rows became available. Restart again returned the correct scoped answer. [Direct toolkit appends](direct.json) reached three then four mappings before any maintenance CLI call. Duplicate and unrelated writes left the project unchanged.

[Linked worktree](retirement.json) used a real Git registration in a synthetic repository. A confirmed row survived removal of the linked checkout and restart. Creating a different Git repository at that same path and adding a new event excluded exactly one foreign row while both original answers remained. Editing or omitting the previously confirmed retired row refused install and recall with 2 and verify with 1. Neither pack emitted evidence. State remained unchanged through each refusal and restored data passed verification.

[Missing mappings](scope.json) were removed only from private PostgreSQL data. With eight records a missing unselected mapping prevented recall. With nine the verified winner was available under recall_only and selected_only and project-wide totals were null. Status and verify failed for every affected project. A missing winner or local checkpoint prevented recall. The [selected mapping test](boundaries.json) independently confirmed both packs emitted nothing and reinstall returned 3 with matching-backup guidance and no observed rewrite.

[Combined loss](loss.json) omitted the ledger, index and source receipt together in five separate copies at the original path. Status, plan, ordinary install and upgrade retry exited 2. Verify exited 1. [All 13 refusals](extra-loss.json) including retries left the file tree, timestamps, scoped SQL data and chunk, mapping and vector row versions unchanged. Fresh empty and complete-restore controls passed.

[Current damaged vectors](extra-checkpoint.json) at rows two and three were each one component short while an approved document awaited indexing ahead of the ledger. Plan and install returned 2, provider refresh 3. The same before/after comparisons found zero changes. Restoring the vector allowed refresh and verify with four rows. [Prior-native middle](native-2.json) and [late](native-3.json) checkpoint corruption separately produced explicit damaged-checkpoint refusals, zero durable project or scoped server changes and successful three-row recovery. These checks compare durable observations. They cannot rule out every transient operation.

### Removal origins

[Current uninstall and reinstall](removal.json) passed for fresh Blood, upgraded v9, upgraded populated main and upgraded empty main. The alternate was retired intact on each upgrade. The ledger, index, source receipt and server data survived. Removing the main-origin proof temporarily caused refusal without mutation. Reinstall, new writes and restart succeeded after restoring it. Each final project had two workspace mappings, two padded server vectors, two exact self-hits and independent cosine above 0.999. The [initial fixture setup error](removal-no-policy-history.log) came from giving the main Python ledger writer a policy copy without Git history. I corrected the private fixture with a local Git clone and reran all four cases.

[Older v9 to v1 uninstall](legacy.json) left an alternate without an active manifest and config. The candidate correctly refused this documented ambiguous state with 2 even after [repair of the last vector](legacy-3.json). Historical continuation remains blocked pending separate backup review. That refusal does not demonstrate checkpoint validation, which was exercised independently above.

## Identity, commands and isolation

Git commit `3098341a59d2b6a2170088ad27839026aba8deac`, tree `2133add669a9f1e54aa43879b2722523a1aa98ec`, parent `8e93b16ec3e8738db0c1bc6f26a0081738dfcb43`, main ancestor `844e5a0427026e605097df9c1ef7f3b1f6049fee`. [Git and release verification](provenance.json) passed, including fsck. [Manifest output](manifest.txt) includes two pre-extraction checks followed by 312/312 verified entries for the archive and its 311 payload files. Each independent test compared all copied payload bytes and executable flags.

| Pin | SHA-256 |
|---|---|
| toolkit.tar | `f31f9a90d3adcfb2e8f15a79aecd9422094cd0e04b459df5b51969b869e31f4c` |
| SHA256SUMS | `948c1cdf76647764791af745f781a6850a997a48d1812021c5a030f4568707ca` |
| blood-release.json | `deef1994f09ceac9c8183588006aa2e23688d8f91d4552b8f3341d2c17065b08` |
| Native installer and provider | `6d792a5b10b8d22dba3d781f64bf246581902037e2f18ac2a18fa2160b4abe67` |
| Shim | `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9` |
| Guide | `0140d8f060f0aadc1131bf24d281a54b87306ff712c42f86446aa9dcff06de4f` |
| NanoBrain | `40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae` |
| postgres | `f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d` |
| psql | `95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7` |
| Public inputs | `6b03453729e83276ed5979068458c0b70a4a9107dad2f03908ce9cf10c83019b` |
| Exclusion inputs | `55611962cc6782f414f188e6547b86fb3082b69dc71c8e95840e1e6e05c788c7` |

From the repository root, rescore existing evidence or run a complete private reproduction with the retained inputs.

```sh
N=blood/qa_embedding/qa_6d792a5b
python3 -IB "$N/check.py" "$N"
sh "$N/reproduce.sh"
```

[Individual commands](reproduce.sh) run sequentially for reproduction. The collection used separate instances concurrently. The [extractor](extract.sh) verifies both sibling hashes under `/private/tmp/cbuninstall.SgDvDvmf/frozen` before extracting privately. Each trial uses the established sandbox, synthetic Git roots, a private home, the matching provider from the extraction, Unix-only PostgreSQL and isolated loopback ports. [All pins](pins.txt) include the historical binary fixture and instance script. [Cleanup](cleanup.txt) confirms all 16 service roots including the setup retry were absent, with 32 distinct server and provider ports. The private extraction was also removed. No shared service, host session search, external endpoint or Git workspace change was used.
