## Retrieval findings

**All eight public suites reproduced 8e660fea exactly.** Across 768 observations in two insertion orders before and after private service restart, [paired comparison](versus-corrected.txt) found no changes in raw results, CLI, direct or installed evidence. The prior errors remain. The [full four-build table](layers.md) gives correct, wrong, missing, rejected and false accept counts separately for each path. No positive abstention was counted as a hit. The same ID and decision recurred in every order and phase. All public cases executed, zero blocked.

| Suite | Raw correct on positives | CLI, direct and installed each, unless marked | Missed positives | Wrong positives | False accepts |
|---|---:|---:|---:|---:|---:|
| Original public | 11/13 | 16/18 | 2 | 0 | 0 |
| Earlier public subset | 7/8 | 16/17 | 1 | 0 | 0 |
| Fresh | 5/6 | 9/12 | 3 | 0 | 0 |
| Expanded, includes earlier subset | 13/14 | 30/31 | 1 | 0 | 0 |
| Typed | 13/14 | 25/25 | 0 | 0 | 0 |
| Omission and late conditions | 8/8 | 18/18 | 0 | 0 | 0 |
| Additional paraphrases | 2/4 | 1/4 | 3 | 0 | 0 |
| Independent actions | 32/33 | 40/51 | 4 | 0 | 7 |
| Original file formats | 11/11 titles | 19/19 both packs | 0 | 0 | 0 |
| Additional body controls | 4/4 titles | 12/14 both packs | 2 | 0 | 0 |

Raw search returned candidates on negative cases. Only surfaced evidence counts as a false accept. The earlier subset overlaps the larger 31. The CLI and raw controls for files use the title, while direct and installed packs receive the full file. The typed operator question “How should storage work” retrieves the correct approved requirements with and without competitors. All seven explicit exclusions succeed, and four unrelated queries and one ambiguous control correctly abstain. The two missed original positives withhold wrong raw winners. The known false accepts for watering the grass and cleaning a horse saddle remain fixed.

The [public action inputs](../qa_polar/public-actions.json) illustrate a remaining trade-off reproduced in the [per-case receipts](comparison.txt). Given only “Repair a guitar without strings”, asking “fix a guitar without strings” ranks that source at 0.735535 and yields no evidence. The same failure occurs for valid book-printing and bicycle-sale paraphrases with an omission. Each plain counterpart succeeds. All six unsupported singleton requests with a shared omission correctly abstain, while four of six unsupported requests without an omission still surface a wrong action. For example, with only “Sell a bicycle”, “Rent a bicycle” returns the sale. Related terms also allow decorating cake to retrieve baking, folding a blanket to retrieve washing and repairing a shed to retrieve fence repair. Check action equivalence independently of object and omission. A second issue appears when repair and sale records both mention a guitar without strings. The exact sale request ranks repair first and the product abstains.

The [heading controls](body.json) preserve notes and refuse conflicting or late prohibitions in LF and CRLF files. A matching task label repeated under the heading is still withheld on both line endings. Keep these cases separate from the [19 file tests](formats.json) that all pass. Narrow lexical subject support and conservative phrase gating still reject several correctly ranked paraphrases. An incorrect or correct raw rank cannot identify the precise product branch on its own.
