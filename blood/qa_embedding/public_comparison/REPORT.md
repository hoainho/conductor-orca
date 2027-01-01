# Public recall reconciliation

**Both scores are accurate.** QA scored the five Vietnamese and English paraphrases. Runtime also included group 3, query 1 (zero-based), the literal “repair cracked pottery” control. It returns the second record in the two-record project on both builds. This adds one correct and one attempted case. The original [fixture](../public-recall-inputs.json) has 10 questions, comprising six positive, three unrelated and one ambiguous outcome check. Its SHA-256 is `6b03453729e83276ed5979068458c0b70a4a9107dad2f03908ce9cf10c83019b`.

| Set and surface | c3d0f20e / 4a277742 | f58a969e assembly / a5555c2b |
|---|---:|---:|
| Five original positives, raw | 3 correct, 2 wrong | 3 correct, 2 wrong |
| Five original positives, CLI and pack | 3 correct, 2 wrong | 1 correct, 4 abstentions |
| All six positives, raw | 4 correct, 2 wrong | 4 correct, 2 wrong |
| All six positives, CLI and pack | 4 correct, 2 wrong | 2 correct, 4 abstentions |
| Three unrelated controls, CLI and pack | 3 wrong | 3 correct abstentions |
| Ambiguous outcome, CLI and pack | 1 correct abstention | 1 correct abstention |
| All ten, expected behavior | 5 pass, 5 fail, 0 blocked | 6 pass, 4 fail, 0 blocked |

Neither abstentions on positives nor raw hits on negative controls earn credit. The new filter suppresses both previously wrong positives and two previously correct ones. The change in overall score masks the loss on the positive subset.

## Case record

One-based document IDs follow task order within each zero-based group. Each row counts once. All observations were identical before and after restarting the private server, provider and database. Raw top IDs and scores agreed on both builds. “None” is no_informative_match with no evidence. “Amb” denotes an ambiguous ledger outcome with no evidence. A raw first candidate on that control is not proof of an outcome match.

| Group | Query | Expected | Raw top ID and score | Old CLI | Old pack | New CLI | New pack |
|---|---|---|---|---|---|---|---|
| 0 | hoàn phí | 1 refund | 1 · .69236 | 1 | 1 | 1 | 1 |
| 0 | phục hồi dữ liệu | 2 backup | 1 · .55762 | 1 | 1 | None | None |
| 1 | appliance repair | 1 refrigerator | 2 · .39388 | 2 | 2 | None | None |
| 1 | rail travel | 2 train | 2 · .61223 | 2 | 2 | None | None |
| 1 | drinking quality | 3 water | 3 · .64203 | 3 | 3 | None | None |
| 3 | repair cracked pottery | 2 pottery | 2 · .95283 | 2 | 2 | 2 | 2 |
| 2 | marigold velvet | None | 1 · .43202 | 1 | 1 | None | None |
| 2 | ocean navigation | None | 1 · .43858 | 1 | 1 | None | None |
| 3 | marigold velvet | None | 2 · .43202 | 2 | 2 | None | None |
| 3 | accepted task | Amb | 1 · .59565 | Amb | Amb | Amb | Amb |

[Machine-readable results](comparison.json) retain the original query order. I checked both runtime [before](../../upgrade/evidence/subjects/public-full-before.json) and [after](../../upgrade/evidence/subjects/public-full-after.json) receipts against independent first-start and restart results. Runtime receipts did not label startup phase. Neither build had complete phase-labeled evidence for this exact four-group sequence. The older build lacked the explicit phase pair and the newer build's independent receipts split paraphrases and pottery across different service runs. I collected only this missing public comparison, using the [same runner](fixture.py) for [c3d0f20e](reference.json) and [a5555c2b](sequence.json). Each build started an empty isolated instance with its matching provider. It loaded groups 0 through 3 in order, one project per group, appended each task in order and ran each group's questions in fixture order. It then restarted the database, provider and server with the private data preserved and repeated the questions in the same order.

I cross-checked the completed [original positives](../qa_a5555c2b/public.json) and [topic controls](../qa_a5555c2b/topics.json). The [original timeout](../qa_a5555c2b/public-timeout.log) remains a separate failed collection attempt and the completed retry remains the scored run. All raw rankings and scores, CLI IDs, statuses and installed pack IDs agree exactly across the independent phase checks and corresponding runtime receipts. No sealed inputs, scores or raw output were used or changed.

## Exclusion failure

**The first incorrect winner occurs during filtering.** The title projection loses the shared word “exhibition”, which makes the filter sensitive to how it treats the remaining terms. Both projected records retain “not” and their distinct excluded objects. Independent system embeddings of projected content matched all saved vector components exactly. Both local cosine and server ranking put photography first for “summer exhibition without photography”.

| Long title | Local cosine | Raw server | CLI and installed pack |
|---|---:|---:|---|
| 2 · without photography | .666786 | .666792 | Skipped |
| 1 · without sculpture | .649928 | .649928 | Selected, cosine .649928 |

The local lead of .016858 clears the candidate's .01 tie margin. The returned cosine matches the runner-up. The [earlier order and restart checks](../qa_a5555c2b/polarity.json) reproduce the same wrong choice in both orders. The [independent controls](filter.json) narrow it further.

- The photography record alone abstains for the original query. Removing “exhibition” from the query recovers it.
- The sculpture record alone matches the photography query incorrectly. The wrong object can pass even with no runner-up.
- With both shortened titles, projection retains “exhibition” and each query returns the proper excluded object. The original sculpture query also succeeds on the long pair.

The package applies index_grounded after computing both candidate cosines. Review index_anchor and the alternate selection in blood/standalone/install_rank.blood. Test that a shared seasonal or topic term cannot override the explicitly excluded noun. An exact shared word is insufficient corroboration of the excluded object. Keep both positive and absent-object cases. The tests observe selection externally and do not trace private branch execution.

**Developer-safe input-only reproduction** is `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood/blood/qa_embedding/public_comparison/exclusion-inputs.json`, SHA-256 `55611962cc6782f414f188e6547b86fb3082b69dc71c8e95840e1e6e05c788c7`. Load one group per synthetic project. The first pair reproduces the problem, with three additional controls.

## Commands and provenance

From the repository root, the following reads saved evidence and checks all ten cases.

```sh
X=blood/qa_embedding/public_comparison
python3 -IB "$X/reconcile.py"
```

To reproduce the matched sequence and exclusion collections with the retained private packages and binary-only dependencies, use the following commands. They print synthetic observations and clean up their own temporary roots.

```sh
shasum -a 256 -c "$X/pins.txt"
python3 -IB "$X/fixture.py" reference
python3 -IB "$X/fixture.py" sequence
python3 -IB "$X/fixture.py" filter
```

[SHA-256 pins](pins.txt) identify both development packages, their providers and the prior receipts. Reference source c3d0f20e36472ddb6648b1627fa1980e5bf63b30 maps to binary `4a2777422a0c512a79ba81843d34bc1765f1bc29f8a096eb582abb8a81f36c57`. The later f58a969eed66b2eb1bf3eaeb0593877a49ee8922 development assembly maps to `a5555c2b4db00ee32830352205ab520a5894eff7ac851a7ded976e88ab2b9d40`. Both packages carry synthetic Git identities. Neither test implies integrated acceptance. [Cleanup](cleanup.txt) verified three distinct private roots removed and six separate ports. No live account or external service was accessed.
