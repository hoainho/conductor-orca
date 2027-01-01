## Public results

**8e660fea improved rejection of different actions with the same omission. It also lost all three valid paraphrases containing an omission.** The comparison used fixed inputs and four observations per question. All decisions were stable across both orders and restarts. [Observed deltas from e6e4d903](e6-vs-8e.txt) show that only the action set changed, with four gains and three losses in each of CLI, direct and installed packs, and no change in raw ranking. The changes therefore occur after the independent vector ranking. The black-box evidence cannot isolate the exact internal branch.

| Public cases | Integrated baseline | e6e4d903 | 8e660fea |
|---|---:|---:|---:|
| Original 18 including seven exclusions | 16 | 16 | 16 |
| Fresh 12 | 8 | 9 | 9 |
| Public 17 within the 31 | 13 | 16 | 16 |
| All 31 | 27 | 30 | 30 |
| Typed 25 including the storage question | 25 | 25 | 25 |
| Original file formats 19 | 19 | 19 | 19 |
| Additional 14 headings | 10 | 12 | 12 |
| Omission, polarity and late conditions 18 | 18 | 18 | 18 |
| Supplementary paraphrases 4 | 1 | 1 | 1 |
| Actions 51 | 34 | 39 | 40 |

All counts are correct decisions per product surface, with both packs scored for formatting. No blocked public check. [Full breakdown by path](layers.md) lists correct IDs, wrong positives, abstentions and negative matches for scoped vector search, CLI, direct and installed context separately. The [earlier](../qa_f9f69e1a/comparison.txt) and [corrected](../qa_df885a5e/comparison.txt) receipts include fail cases with expected IDs and status.

* The 51 action controls include 33 positives and 18 negatives. The baseline surfaced 32 correct, one wrong, zero missed, 16 false accepts and two correct rejections. e6e4d903 surfaced 32 correct, zero wrong, one missed, 11 false accepts and seven correct rejections. 8e660fea surfaced 29 correct, zero wrong, four missed, seven false accepts and 11 correct rejections. The last build gained nine and lost three compared with the integrated baseline.
* Each omission singleton had an exact positive and an unsupported action. All six unsupported actions were correctly rejected on 8e660fea versus two on e6e4d903 and zero on 32cf07a1. The exact positive singleton controls were retained. When two qualifying records compete, “Sell a guitar without strings” ranks the repair record first at 0.71956 versus 0.69502 for the sale. Both development builds abstain. The integrated baseline returned the wrong source. The other five exact competing queries pass.
* With only “Repair a guitar without strings” stored, “fix a guitar without strings” still ranks that record at 0.73554. It changes from an accepted match in both earlier builds to `no_informative_match` on 8e660fea. “Produce a printed copy of a book without pictures” and “offer a bicycle for sale without lights” regress in the same way at 0.60350 and 0.59096. All three unqualified paraphrases still pass. A correction must preserve action equivalence in addition to checking the explicit omission.
* When no omission is requested, sale/rental and print/read still cross in both directions. Decorating cake returns baking, folding a blanket returns washing, and fixing a garden shed returns fence repair. Those are the seven remaining false accepts. Keep the meaning of the requested action and object separate, even if the only candidate overlaps a noun.
* The corrected build fixed the prior horse-saddle and watering false accepts, the kitchen-floor wrong winner, and the article in “without a signature”. It still withholds sweater repair, the waterfront home, faucet repair and picking up letters. The same two original public positive misses and three supplementary misses persist. Typed storage examples, all seven explicit exclusions, all ten negative condition cases and the unrelated controls retain their expected decisions.
* LF and CRLF produce the same results. The added note under a Markdown heading now works. A repeated agreeing `Task: Polish a marble statue` beneath the matching heading abstains in both cases. The ten conflicting or prohibitive cases are correctly withheld. Preserve conservative handling of conflicting tasks while distinguishing a repeated label from a different instruction.
