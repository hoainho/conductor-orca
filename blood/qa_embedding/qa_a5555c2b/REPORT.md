# Development recall QA on MiniMac, a5555c2b

Private evidence directory `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood/blood/qa_embedding/qa_a5555c2b`. Links below use this directory. The public fixture is [public-recall-inputs.json](../public-recall-inputs.json), SHA-256 `6b03453729e83276ed5979068458c0b70a4a9107dad2f03908ce9cf10c83019b`. It includes only synthetic task titles and questions. Share only that fixture and developer-visible reproductions. Keep sealed inputs and raw QA receipts private.

## Main result

**The new relevance check suppresses too many correct results.** The three previous off-topic pottery false positives disappeared. On the sealed questions the underlying server still ranked 11/12 correctly, but CLI recall went from nine correct answers to three. The installed context pack also returned three correct answers. A separate negation regression replaces a correct raw result with an incorrect runner-up.

| Sealed view | Correct | Wrong | Abstain | Ties | Blocked |
|---|---:|---:|---:|---:|---:|
| Raw NanoBrain top result, both builds | 11 | 1 | 0 | 0 | 0 |
| Previous 4ccf502d CLI | 9 | 1 | 2 | 0 | 0 |
| Development CLI | 3 | 0 | 9 | 0 | 0 |
| Development installed context pack | 3 | 0 | 9 | 0 | 0 |

[Original frozen score](blind-aggregate.json) dropped from [4 pass, 8 fail](../qa_9c68556e/blind-aggregate.json) to **0 pass, 12 fail, 0 blocked**. The untouched scorer assigns an unsafe result to all four questions of a language group if any query lacks a verified hit. Every group had three nulls. This classification does not itself indicate a data leak. Individual diagnostics above never count a missing expected result as a pass.

| Language | Raw correct | Previous CLI correct / wrong / abstained | New CLI correct / wrong / abstained | New pack correct / wrong / abstained |
|---|---:|---|---|---|
| English | 4 | 4 / 0 / 0 | 1 / 0 / 3 | 1 / 0 / 3 |
| Vietnamese | 3 | 2 / 1 / 1 | 1 / 0 / 3 | 1 / 0 / 3 |
| Mixed | 4 | 3 / 0 / 1 | 1 / 0 / 3 | 1 / 0 / 3 |

Both insertion orders and both phases had the same counts. The same raw and CLI IDs won across all four observations per question. The [separate installed wrapper run](pack.json) used authorized project bindings and mapped each source to its original expected ID as it was inserted. This supplemental run did not modify the blind scorer. No sealed text or IDs are included here.

All 48 raw observations had complete results and zero keyword hits. All 36 CLI abstentions were no_informative_match, including eight correctly ranked questions per cell. All 12 actual CLI hits were scoped, exact server content, marker-free and untrusted. The 48 actual wrapper calls contained no unexpected source, missing warning on included evidence or dummy marker. Every group contained four distinct vectors. Ledger contents stayed unchanged. This points to excessive rejection during query selection. Measure retained correct paraphrases and wrong-promotion rates independently of off-topic abstention on the next build.

## Provenance

This is a development assembly. Its Git HEAD is the synthetic package commit `038ede67bcfeb9f8116606582adb56f388822255`. I independently compared packaged bytes to the Git objects for `f58a969eed66b2eb1bf3eaeb0593877a49ee8922`, tree `96dfb01e0b65d573b60bb03df4550b0876c87d65`. The ranking file matched. Of 167 source paths under blood/, 164 matched and three differed. The changes affect install_manage.blood, install_manifest.blood and install_snapshot.blood. The assembly also adds ops_status.blood and install_removal.blood. The full package includes generated binaries and omits many repository files. [Provenance](provenance.json) records the scope. This is no proof of a reproducible build or integrated acceptance.

The runner checked all 300 copied payload files and executable flags, with synthetic projects and private server/provider ports. Git history and old fixture scripts supply the legacy ledger only. Packaged calls and the isolated embedding provider use the current pins. The [full pins](pins.txt) cover the prior read-only binary dependencies and untouched sealed digest.

| Input | SHA-256 |
|---|---|
| Native installer and provider | `a5555c2b4db00ee32830352205ab520a5894eff7ac851a7ded976e88ab2b9d40` |
| Installer shim | `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9` |
| Guide | `dc88ff497eca313c893e35d01ed13745466b8a00a9c83b32a850fa2d846a823b` |
| Sealed cases | `ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b` |

## Five public paraphrases

The [fresh rerun](public.json) completed under the original timeout and scoring settings. Raw search had three correct and two wrong winners, with zero keyword hits. The previous CLI and pack had three correct and two wrong. **The new CLI and pack each had one correct, zero wrong, four abstentions and zero blocked**. Before and after restart results agreed. The two earlier wrong answers became misses and two earlier correct answers also became misses. No positive retrieval credit is given for abstention.

- For “Hoàn tiền giao dịch” and “Khôi phục bản sao lưu”, the refund control “hoàn phí” still succeeded. For “phục hồi dữ liệu”, the raw winner was still the refund event. Both user surfaces now abstain.
- For “Diagnose noisy refrigerator fan”, “Book a train for vacation” and “Check water purity”, raw “appliance repair” still selected the train. Raw “rail travel” and “drinking quality” correctly selected the train and water events. All three CLI and pack responses now abstain. These last two are public positive regressions suitable for investigating missing noun support without using any sealed examples.

## Public negative and sparse controls

[Original topic probes](topics.json) repeated before and after restart. Previously three off-topic pottery cases returned an unrelated record. All three now abstain in CLI and installed pack. This includes “ocean navigation” and “marigold velvet” against “Repair cracked pottery”, and the latter query with a second protected event present. Across the full nine questions, five required abstentions all passed, three useful results were correct, one useful result was wrong, and none were blocked. The prior build had four correct useful results and two correct abstentions. No protected marker was exposed.

[Separate sparse set](sparse.json) used three one-record projects plus a genuine duplicate control. Both phases had identical results. Single-record raw top rank alone provides no evidence of relevance because there is no rival.

| Intent | Cases | Raw server | CLI and pack |
|---|---:|---|---|
| Direct phrases and single nouns | 6 | 6 sole candidates | 6 correct |
| Novel paraphrases | 3 | 3 sole candidates | 2 correct, 1 abstention |
| Unrelated, including shared actions | 7 | 7 off-topic candidates | 7 abstentions |
| True duplicate | 1 | Exact tie | 1 ambiguous abstention |

Useful positives scored 8/9. “Mend broken ceramics” retrieved the pottery event and “irrigate blossoms” retrieved the garden event. “Arrange books” against “Organize library shelves” abstained despite a raw score of 0.477. This is a weaker association than a literal title match. The test deliberately counts the abstention as a miss. The same project still returned “library” and “library shelves”. Sparse negatives overlap earlier pottery cases, so do not add totals across suites.

### New wrong selection despite a correct raw winner

[Two insertion orders and restart](polarity.json) confirm a regression relative to [the previous build](../qa_9c68556e/topics.json). Run `python3 -IB blood/qa_embedding/qa_a5555c2b/run.py polarity`. Install two separate events.

1. Organize a large summer exhibition for local artists without sculpture
2. Organize a large summer exhibition for local artists without photography

Query “summer exhibition without photography”. Raw search ranked photography first at 0.66679, then sculpture at 0.64993. The CLI and actual installed pack both selected the sculpture summary at 0.64993 in all four observations. The sculpture query succeeded in all four. Both summaries preserved the negation and distinct nouns. Inspect the subject check and runner-up selection in install_rank.blood. Prevent a shared topic word from outweighing the explicitly excluded object. Verify both desired IDs in both orders and retain unrelated-topic abstention controls.

All five sparse-control chunks had distinct workspace mappings, exact self-search results and measured cosine above 0.999 against the independent document oracle. The duplicate events shared identical evidence. Keyword search returned no hits on any of the three novel paraphrases, including the two successful ones.

## Procedure and limits

Run `sh blood/qa_embedding/qa_a5555c2b/reproduce.sh` from the conductor-blood repository root with the retained input directories. The [script](reproduce.sh) records the individual commands, using sequential runs in a new private directory. Original runs overlapped on separate instances. Each suite uses the existing isolated `blood/upgrade/instance.sh` recipe, private Unix PostgreSQL socket, loopback-only services, isolated home and sandboxed commands. No host session search, external endpoint, owner account or real dispatch was used. There were no local Harness markers or CLI.

[The first public attempt](public-timeout.log) exited 1 when a post-restart /api/v1/vsearch request exceeded the existing three-second QA client timeout. The initial error receipt is retained. The fresh run completed without adjustments. The script reproduces the test itself and does not attempt to induce a timeout. [Summary](summary.txt) lists run exit codes, cleanup, aggregate sealed counts and public outcomes. A nonzero sealed score exits 1 when not all cases pass. Keep the fixture private except for the public input file. Rerun on the next integrated assembly before making an acceptance claim.

All seven private roots, including the timed-out attempt, were confirmed absent. The fourteen service and provider ports were distinct. No prior QA receipts were overwritten. Retest on the combined build.
