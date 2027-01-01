# Independent retrieval retest on f1ef88b9

This tests the provisional development package only. Integrated acceptance remains open.

## Public comparison

**CLI and installed packs improved from 12/18 to 16/18 each.** Raw winners did not change in any of 72 matched observations. The filter removed four false matches and withheld two wrong positive results. It did not recover either missing paraphrase. Both surfaces delivered all 11 previously correct positives, including all seven explicit exclusions.

The table counts distinct fixture and query pairs once. Each outcome held in forward and reversed insertion order, before and after restarting the private database, provider and NanoBrain. The baseline is the preserved [3098341a receipt](../qa_6d792a5b/public.json). The [current receipt](public.json) and [comparison](public_scores.txt) use the same [runner](../qa_6d792a5b/public.py), fixtures, expected IDs and pack checks. Source IDs are mapped back to original one-based task positions after each insertion. Correct rejection requires no evidence where no document is expected. A missing expected hit fails. The raw vector endpoint proposes candidates without an abstention policy.

| Category | Raw winner, both builds | 3098341a CLI | 3098341a pack | f1ef88b9 CLI | f1ef88b9 pack |
|---|---|---|---|---|---|
| Vietnamese paraphrases, 2 | 1 right, 1 wrong | 1 right, 1 wrong | 1 right, 1 wrong | 1 right, 1 abstention | 1 right, 1 abstention |
| English paraphrases, 3 | 2 right, 1 wrong | 2 right, 1 wrong | 2 right, 1 wrong | 2 right, 1 abstention | 2 right, 1 abstention |
| Direct, 1 | 1 right | 1 right | 1 right | 1 right | 1 right |
| Explicit exclusions, 7 | 7 right | 7 right | 7 right | 7 right | 7 right |
| Unrelated, including absent excluded object, 4 | 4 candidates | 4 false hits | 4 false hits | 4 abstentions | 4 abstentions |
| Ambiguous ledger outcome, 1 | 1 candidate | 1 abstention | 1 abstention | 1 abstention | 1 abstention |

Each current surface had 11 correct positive hits, zero wrong positive hits, two missed positives, five correct rejections, zero false positives and zero blocked cases. All public CLI calls returned 0. Raw search had 11/13 correct positive winners with two wrong and zero ties. Four observations of a case are repeat checks, never four independent prompts.

### Two remaining public failures

Reproduce with groups 0 and 1 from [public input](../public-recall-inputs.json). Scores below are raw vector similarities rounded to four decimals. Both CLI and installed pack withheld evidence. CLI reported `no_informative_match`.

* For `phục hồi dữ liệu`, the expected backup restoration event ranked second at 0.4873. The refund event ranked first at 0.5576.
* For `appliance repair`, the expected refrigerator fan event ranked third at 0.2836 after train travel at 0.3939 and water purity at 0.3595.

The first observable error in these receipts is raw ranking. Returning the highest score would reintroduce a wrong document for both. Inspect how the query and approved title terms represent these concepts before relaxing the rejection rule. These examples come entirely from the public comparison.

## Additional public checks

The [new cases](extra.py) fixed expected IDs before execution. The [receipts](extra.json) retain the public synthetic tasks, stored summaries and all observations. CLI and installed pack each passed 18/18, zero failed or blocked. Raw winners were correct on 8/8 positives and supplied candidates on all ten negatives. Both orders and both service phases agreed.

| Control | Correct hits per surface | Correct abstentions per surface |
|---|---:|---:|
| Science and book fairs versus absent art fair | 2 | 1 |
| Peanut butter versus almond butter or peanut oil | 1 | 2 |
| Breakfast present, reversed or missing condition | 1 | 2 |
| Cheese excluded, requested or contradictory | 1 | 2 |
| Long concert titles with late drum or piano exclusions | 2 | 1 |
| Festival title with music and a late fireworks exclusion | 1 | 2 |

These long inputs are legacy task titles that the provider compresses to keyword summaries. The concert summaries retained the distinguishing final instrument and a negation marker. This sample does not establish arbitrary long-form understanding.

## Confirmation and isolation

[Safety checks](safety.txt) passed 41/41, zero failed or blocked. This denominator comprises 32 prior checks and nine new checks, separate from public retrieval and the historical embedding suite.

* [13 binding checks](boundaries.json) included the direct and installed context paths, nested and foreign working directories, missing or mismatched local evidence, restart and missing server mapping. The sentinel received its positive probe and zero fallback calls. Installed wrappers kept their project binding across working directories.
* [10 confirmation checks](pending.json) gated both older and newly appended rows while pending or carrying stale source evidence. Matching receipts restored scoped results, including after restart. [Nine retirement checks](retirement.json) also showed that a reused path did not introduce a foreign event.
* [Nine equal-topic checks](collision.json) stored an exact garden-party match in a different project, then appended the same title to the local ledger. The foreign project returned its own confirmed source. Locally the foreign-only query produced no hit, the unconfirmed append exited 1, and a mapped local row with a stale receipt exited 2 before and after restart. Raw search already ranked that row first. Neither direct nor installed pack included it. Confirmation and another restart restored each workspace’s own source with identical summary text. The source path, content, warning and trust flag checks matter because content alone cannot distinguish the two events.

These checks constrain the tested CLI and context paths. A raw database candidate alone cannot prove source confirmation. No live worker or external route was exercised.

## Identity and execution

The private package HEAD, its release metadata and the selected Git object all matched. None of the excluded development revisions was an ancestor. The fallback patch was checked and left unapplied. [Pins](pins.json) record verified digests and the packaging differences from Git source. All 315 payload files, including executable status, matched the supplied package in the private copy and within each test fixture before invocation. The shell shims, documentation and other packaging deltas listed there are part of the supplied assembly. No rebuild or integration claim follows from this test.

| Input | Verified value |
|---|---|
| Commit | `f1ef88b976f70141c42441cac2664a782fdd2f93` |
| Tree | `cd8a3b8fbbdb79ba4bc48eafcf741778f970720e` |
| Sole parent | `05d5c1747abea9e231cb6e8208141233df936e0e` |
| Native installer and matching provider | `7d1e583e4f9678b7698a35d60ad33ff5850cad6bf92cfdfd07f5db987071faa3` |
| Installer shim | `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9` |
| Guide | `4e2e7e4702ef4ac9aa7059b4591a22b9235d37096d9388e8772f47c1c8d3b448` |
| Fallback patch | `71418c28b032eb3ec44a1634248e4646f9ab20fc2291f3bc92a9cdcf34b59389` |
| NanoBrain | `40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae` |
| PostgreSQL | `f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d` |
| psql | `95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7` |
| Sealed digest | `ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b` |
| Original scorer | `22a570068ae7bd3d125cf5b0d5f732924902e3b1fab6a692d5e39dad48ef2cfd` |

From the workspace root use `sh blood/qa_embedding/qa_7d1e583e/reproduce.sh` for a fresh receipt directory. The [replay script](reproduce.sh) lists the exact commands and preserves the original scorer exit code. I ran these constituent commands, with independent public suites overlapping and sealed runs isolated. The wrapper was checked by `sh -n`. It needs the same frozen package and fixture dependencies available at their recorded paths.

The [runner](run.py) checks the copy before each suite. The [prior fixture source](deps.txt) contributes a legacy checkout for synthetic ledger generation only. Each run uses `/bin/sh blood/upgrade/instance.sh /private/tmp/cbnb.Dm4ClOLZ "$R/libexec/conductor-memory"` with R set to the new copy of `/private/tmp/cb-r7.wSwMJIvz/retrieval-final`. The harness requires a private home, denied host user paths, restricted networking, private PostgreSQL Unix socket and dedicated loopback listeners. Only synthetic data were used. Host memory services and histories were excluded. No Harness markers or repository-local CLI were present. No timing campaign was run.

### Public diagnostic for a rejected correct winner

A separate [four-query probe](paraphrase.py) uses only the public hotel, picnic, concert and garden subjects. It was fixed after the primary comparison and does not affect its denominator. Run `python3 -IB "$N/diagnostic.py" "$R" > "$out/paraphrase.json" 2> "$out/paraphrase.log"` with the same private copy before cleanup. [Results](paraphrase.json) agreed across both orders and restart. Raw search had 2/4 correct, two wrong. CLI and installed packs each had 1/4 correct, three abstentions, zero wrong returns, zero blocked.

* “Morning meal at the inn” correctly ranked “Reserve a hotel room with breakfast” first at 0.5223 against 0.4707. The CLI returned `no_informative_match` and the installed pack supplied nothing. This independently reproduces rejection of a correct raw winner.
* “Cold season musical performance” correctly returned the winter concert on all three surfaces. “Outdoor lunch hamper” and “accommodation reservation” had wrong raw winners and both product surfaces abstained.

A useful next check is to report whether a candidate lacked subject support or failed the confidence margin. The current reason code does not distinguish the two. Preserve the unrelated and explicit-exclusion controls when evaluating any change.
## Sealed results, aggregates only

**The unchanged sealed scorer failed with 0/12 unique and 12/12 marked unsafe, exit 1.** Its language-level safety check requires a valid CLI hit on every query. A null result sets the shared flag to false. Each language had an abstention, so all four queries in each group received the unsafe classification. The original counts for ambiguous, wrong, incomplete and keyword overlap were all zero. That result is preserved in [aggregate counts](blind-aggregate.json). No expected answer, threshold, prompt, timeout or scoring rule changed.

Individual diagnostics tell a different part of the story. The CLI returned **three correct and nine abstentions**, zero incorrect, zero errors, zero unsafe returned hits, zero blocked. Each of the 12 actual returns over four repeated observations matched one scoped server source and its exact summary, was explicitly untrusted and excluded the marker. Each group had four distinct vectors. No raw top tie, keyword match or changed ledger was observed. Raw ranking placed the correct source first for 11/12. The filter withheld eight correct raw winners as well as the single incorrect one. This materially limits useful recall even though wrong returns fell. No positive abstention earned credit.

| Language | Raw correct / wrong per four | CLI correct / abstain per four | Installed pack correct / abstain across 16 |
|---|---|---|---|
| English | 4 / 0 | 1 / 3 | 4 / 12 |
| Vietnamese | 3 / 1 | 1 / 3 | 4 / 12 |
| Mixed | 4 / 0 | 1 / 3 | 3 / 13 |

[Installed pack counts](pack.json) varied in one cell. Mixed reverse order before restart yielded four abstentions and no correct hit. The other three mixed cells each yielded one correct and three abstentions. Pack totals across all 48 observations were 11 correct, 37 abstentions, zero wrong, zero unsafe, zero blocked. This differs from CLI 12/48, and the cause is unresolved. The pack test records only aggregate evidence presence. A silent omission cannot identify an internal timeout. Neither a deterministic order effect nor a timing diagnosis is established.

The optional aggregate equality assertion in `aggregate.py` failed on that mixed cell. After the replay, run `python3 -IB "$N/observed.py" "$out"` to display [all aggregate counts](aggregate.txt) when they differ. The original scorer and inputs were left unchanged. The public diagnostic used a distinct root during the separate pack observation. [Cleanup](cleanup.txt) verified all nine service directories absent and 18 distinct listener ports. The temporary package copy was reverified and removed.
