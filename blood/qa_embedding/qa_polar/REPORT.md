# Independent retrieval comparison

Private evidence directory `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood/blood/qa_embedding/qa_polar`. The [completed integration report](../qa_014501c7/REPORT.md) is preserved with its [checksum](integrated-report.sha256). This comparison covers standalone development packages. It confers no release or integration approval.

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

## Reserved suite, aggregates only

[Aggregate results](held-aggregate.txt) preserve the unchanged scorer on the integrated baseline and the corrected build only. e6e4d903 was deliberately public only. The reserved file SHA-256 remains `ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b` and scorer SHA-256 `22a570068ae7bd3d125cf5b0d5f732924902e3b1fab6a692d5e39dad48ef2cfd`.

The original group scorer still gives **0/12, exit 1**, labeling 12 unsafe because a missing required match invalidates each language group. The per-query [diagnostic](../qa_df885a5e/observed.txt) shows zero unsafe evidence surfaced, zero wrong, three correct and nine abstentions on each of CLI, direct and installed pack. English, Vietnamese and mixed language each have one hit and three abstentions in every order and phase. Raw winner IDs and margins were unchanged in every cell. English and mixed had 4/4 correct top results each, Vietnamese 3/4, with no ties. Eight correct raw winners were therefore withheld. On each pack there were 12 correct and 36 abstentions across 48 observations. The integrated baseline had the same CLI and installed pack counts. Its original sealed run did not measure the direct pack. No positive abstention receives credit.

## Method

Each question has a fixed expected source ID or requires no evidence. The tests reverse source insertion order and repeat both orders after restarting the private service. Each case counts once only when all four observations have the same decisions. Positive abstentions count as misses. A returned different source on a positive question counts as a wrong answer. A returned source for unsupported intent counts as a false accept. An unrelated raw candidate is a retrieval diagnostic. It does not mean the product surfaced that candidate.

For each query the driver ran scoped NanoBrain vector search, CLI plan with recall, the direct toolkit context command and the installed wrapper. It checked the candidate snippet against stored text, matched each returned source exactly, checked scope, the untrusted marker and the evidence warning, and verified no extra source URI or changed local state. For file tests only, the CLI and vector endpoint receive the plain title as a control. Both pack commands receive the full task bytes and determine the file score. A title hit alone does not validate a contradictory file.

* The original 18 questions include seven explicit exclusions, four unrelated controls and one ambiguity. The public [12](../qa_014501c7/public-fresh.json) and [17](../qa_d042535f/public-only.json) use their exact input files. The latter are the animals, music and condition groups of 31. The 17 negatives in the larger set are a different slice. Overlapping controls must not be summed.
* The [51 action probes](actions.py) were fixed before any of the three runs. They test singletons and competitors with and without a shared omission. “Sell a bicycle without lights” and “Rent a bicycle without lights” are distinct operations. “Offer a bicycle for sale without lights” is a positive paraphrase. The other pairs cover reading and printing, and repairing and selling. Related-object distractors test object and action separately. Developer-safe inputs only are in [public-actions.json](public-actions.json), SHA-256 `ef7a81934c27de907d53f4bb405e953f67ae190fb5bad400f4939e1394b77ed6`.
* [Fourteen heading tests](body.py) repeat seven files with LF and CRLF. A note and a repeated agreeing task are positive controls. A contradictory task, explicit prohibition and late prohibition are negatives. These are additional to the pre-existing 19 format tests. [Conditions](conditions.py) replay all 18 compound, late and polarity controls and the four extra paraphrases. Typed inputs include the exact operator storage question alone and among competing documents.
* The original baseline comes from [verified 32cf07a1 receipts](baseline.txt). [Supplementary controls](../qa_polar_reference/comparison.txt) use the same retained extraction with fresh private fixtures. Both comparison builds use the original inputs and scoring definitions, independently of developer results. The [pinned files](input-pins.txt) include only public probes and original observation logic. The sealed scorer and reserved input have their own unchanged pins. No reserved item or raw answer is included here.

## Provenance and reproduction

| Field | e6e4d903 public only | 8e660fea corrected |
|---|---|---|
| Git | `e6e4d903a5c27e203be458259bd7fffcc66789cf` | `8e660fea0b6f09681e87865a284100db5134c659` |
| Parent | `78586a87e1e60f62c1d47fa89a12e5705c5d2196` | `e6e4d903a5c27e203be458259bd7fffcc66789cf` |
| Tree | `e0fc4010e461d4ef866944615f48a68e2cd576ea` | `dcc2851513d249498c9e4e064b3e10390a8471f2` |
| Patch | `b83e34936257a7284d1fb44df51691a4b9cea745b0029aec0bc310b6ebe3f65f` | `b087ac4d4f0f4cd0cd765fcab51bf0071286c4a94e2b902e68ef3a92cac3b583` |
| Archive | `a35886c7354a807858ba2231e2f933fc14cf2c2f54a64b9239f12556e59d6acb` | `1ad23aee606b7d0365ff7f4228e4cbf6bcdcb34c4dd5483fb20053d212122707` |
| SHA256SUMS | `25edde492d9d20a312613fce4d728beb80616971718f853a40525c87b804d7b6` | `7bf333f1de7f244cbb878f3ece78368b918aeee681ea5c02699c709452818f9e` |
| Release JSON | `2f210fb41b65b81c135758a98e1b2a0203b0d58ecf63dd2162f30863f62caba4` | `adaf27ea2888fd623d1ef9c0bc7a880b3ec9d50f609e2eb4e86b2e011e62862f` |
| Native installer and memory | `f9f69e1a8d17fc1e232ba52fa1580c9772f72f79b841d51f9c9cba619084b73e` | `df885a5e7f314a351ed6b4273c9cea62c9ffce3397ce8b20b6a6e7ec8fc4032c` |

The common ancestor is `32cf07a131a00e4d087d0f2dce284fbbb2ef9821`. Shared shim SHA-256 is `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9` and guide SHA-256 is `e8e4bc2a31c7cd175e9dc7205f7466e98380f22c4810acd5d6a0366d2b9555ba`. Both archives come from `/private/tmp/cb-polar.WOn2B7Ts/evidence` under scoped and release respectively. Each new private extraction uses `tar -xpf`, matches the entire 324-entry inventory including archive, and checks 323 payload files and modes before using the paired provider. Git objects, release metadata, pins and ancestor distance are independently checked. See [six-commit provenance](../qa_f9f69e1a/provenance.json), [seven-commit provenance](../qa_df885a5e/provenance.json) and [binary dependencies](../qa_df885a5e/archive-pins.txt).

The following are the original commands from the repository root. These receipts are write-once. Use a fresh output location for replay. [Preparation](prepare.sh), [trial sequencing](test.sh), [public analysis](score.py) and [cleanup](close.sh) keep the reference extraction only through the paired comparison. The original integrated package and dependencies must be present. The runner uses the same isolated home, private Unix-only PostgreSQL, dedicated loopback ports, denied external traffic, synthetic legacy records and service helper as the integrated run. Translation trials use an exclusive outer lock on `/private/tmp/aya-502-translation.AbmnnQq8` with no lock descriptor inherited by the product.

```sh
umask 077
Q="$PWD/blood/qa_embedding"
T="$Q/qa_polar"
U="$Q/qa_polar_reference"
E="$Q/qa_f9f69e1a"
Z="$Q/qa_df885a5e"
sh "$T/prepare.sh" "$U"
sh "$T/test.sh" "$U" actions body conditions
python3 -IB "$T/score.py" "$Q/qa_014501c7" "$T/baseline.json" > "$T/baseline.txt"
sh "$T/prepare.sh" "$E"
sh "$T/test.sh" "$E" actions body conditions novel fresh typed formats public_direct
sh "$T/close.sh" "$E"
sh "$T/prepare.sh" "$Z"
mkdir -m 700 "$Z/.sealed"
sh "$T/test.sh" "$Z" actions body conditions novel fresh typed formats public_direct blind pack direct_blind
python3 -IB "$Z/observed.py" "$Z" > "$Z/observed.txt"
python3 -IB "$T/aggregate.py" "$Z" > "$T/held-aggregate.txt"
python3 -IB "$T/paired.py" "$T/paired" > "$T/blocks.txt"
python3 -IB "$T/timing.py" "$T/paired" > "$T/timing.txt"
sh "$T/close.sh" "$Z"
sh "$T/close.sh" "$U"
```

## Matched Vietnamese and mixed direct context timing

The previously reported increase in warmed p95 **did not recur in this sample**. The two order blocks differed materially. The data cannot establish a general speed change.

| Direct command | Baseline p50 / p95 ms | Corrected p50 / p95 ms | Paired change p50 / p95 ms |
|---|---:|---:|---:|
| Developer initial observation, 24 per build | 528.32 / 995.16 | 515.14 / 1818.58 | unavailable |
| Independent warmed, 24 per build | 617.97 / 1190.85 | 540.47 / 1019.46 | −34.00 / +55.29 |
| First direct after service startup, 4 per build | 1117.93 / 1278.90 | 1023.07 / 1489.85 | +4.07 / +210.95 |

The initial figures come from the independent developer report at `/private/tmp/cb-polar.WOn2B7Ts/evidence/report-vi.md`. The [new comparison](timing.txt) measured 16 faster and eight slower paired warmed calls. Forward order median difference was −117.56 ms and reverse +4.27 ms. The marginal warmed p95 difference was −171.39 ms. Paired deltas compare the same input, order and phase before taking a percentile. They differ from the difference of percentiles. First-call p95 is the maximum of only four observations and rose by 210.95 ms. Two of the four first-call pairs were slower.

Each warmed series returned 20 correct decisions in 24 attempts, with four missed positives from the same backup paraphrase, zero wrong answers and zero false accepts. Direct and installed text matched in 24/24 per build. No timeout, preface error, unsafe evidence or dropped timing. First calls were 4/4 correct for each build. No decision changed. One-minute load averages at warmed calls had medians 7.28 and 8.93, with p95 8.08 and 11.12. The lock serialized local translation cases only. Startup, cache effects and concurrent activity remain potential confounders.

The [independent driver](vi_trial.py) uses the exact two public Vietnamese questions and four public cross-language questions specified by the reproduction guide through multipart.py and paraphrases.py. For each warmed call it obtains raw search, CLI and installed pack first, writes the public UTF-8 JSON task, then times a fresh, sandboxed direct process with a 4096-byte budget, monotonic nanosecond clock and 45-second timeout. p50 is the median and p95 uses nearest rank. The isolated profile alias is fixture instead of local. The independent restart includes private provider and database. First calls are the first direct invocation after setup or restart, with the same initial query, without flushing system caches. They are excluded from warmed data.

The [outer driver](paired.py) used balanced forward A-B then reverse B-A, one fresh private cluster at a time, with one exclusive lock outside all timed commands. The [blocks](blocks.txt) show four removed private roots. The lock wait was under 1 ms. For a quiet replay after cleanup run `sh blood/qa_embedding/qa_polar/timing-replay.sh` while the frozen archives are available. This wrapper was syntax checked. The original run used the retained verified extractions and commands above. All 3 supplementary baseline, 8 public-only, 11 corrected and 4 paired service roots were removed. The private extraction copies were removed with the scoped cleanup script. The frozen originals were untouched.
