# Provisional b65a84b6 retrieval comparison

Private receipts in `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood/blood/qa_embedding/qa_d042535f`. This is development evidence from the supplied package, independent of subsequent integrated acceptance.

## Unchanged public tests

Both orders and both startup phases reproduced the [9d712b80 results](../qa_927b5644/REPORT.md) on all original public cases. [All raw public scores, outcomes and reasons](public.json) matched the earlier receipts after excluding the package identity. The 18 original cases, 18 additional conditions, four supplementary English paraphrases and nine prior topic controls are separate views with some overlap.

| Cases | Raw winner | CLI | Installed pack |
|---|---|---|---|
| Five public paraphrases | 3 correct, 2 wrong | 3 correct, 2 abstentions | 3 correct, 2 abstentions |
| Direct control | correct | correct | correct |
| Explicit exclusions | 7 correct | 7 correct | 7 correct |
| Four unrelated and one ambiguity | 5 candidates | 5 correct abstentions | 5 correct abstentions |
| Additional conditions | 8 correct and 10 candidates | 18/18 | 18/18 |
| Four supplementary paraphrases | 2 correct, 2 wrong | 1 correct, 3 abstentions | 1 correct, 3 abstentions |

Original public score 16/18 on both surfaces, two misses, zero blocked. The Vietnamese backup and English appliance queries still withhold wrong raw winners. The correct hotel winner for “morning meal at the inn” is still rejected. All seven explicit exclusions, four unrelated controls and the ambiguous outcome behave as expected.

## Public reproductions

[Input-only cases](public-only.json), SHA-256 `bdb320061a4ad1b878267904213f267e2bf902e5afec52047cd742b636ff4c79`. These cases were designed independently of the reserved set. The following mismatches occurred on both b65a84b6 and the private replay of 9d712b80, in both orders before and after restart. The CLI, direct context pack and installed pack agreed.

* “Clean a horse saddle” should abstain. Raw search returned bread first at 0.5791, horse treatment second at 0.4881. The product surfaced horse treatment. A shared animal name does not establish the requested object or action. Check the literal-subject runner-up rule for missing compound objects.
* “Wash the cooking area tiles” should retrieve kitchen floor cleaning. Sweater repair ranked first at 0.5736 against the kitchen event at 0.4818 and was shown. The lead 0.0918 and score satisfy the numerical phrase fallback, although raw values alone cannot determine which branch the product used. Verify evidence for the requested object before accepting a disjoint phrase.
* “Repair a knitted jumper” correctly ranked sweater repair first at 0.5093 against 0.2619, but the product returned `no_informative_match`. The raw lead is substantial, while the raw score is below the 0.55 phrase fallback. The new disjoint-term rule did not recover this case.
* “Deliver a parcel without a signature” ranked the exact event first at 0.6667 over the action prohibition at 0.5666. The product classified the request as `unsupported`. The short-phrase check requires words of at least three letters, excluding the article “a”. Retest normalization of articles while retaining the difference between omitted features and prohibited actions.

## Provenance and reproducibility

[Verified package and dependencies](pins.json). HEAD `b65a84b6194709c9771eb642bd8bbd6e2e0e8eda`, tree `4e85acb88a2d6c48f94b90613403f463f83bb940`, parent `9139041cdc654cbec38e391e98aa972fa24ebb94`. The verified integration ancestor `9d712b80add528def0fa15ec51761e6c4a6ab5fb` is four commits back. Git fsck passed on the private copy. All 318 payload files and executable flags matched. Native and provider SHA-256 `d042535f63043a3c6e999d803ef799c171eae8892bfde8b13c3caa37da01a5c7`, shim `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9`, guide `cdb0c4c66d1ec8016ef45c5fa9106c25994c94385b70d545dece32f4b301758e`. The [comparison build](reference/provenance.json) used a separate, fully verified private copy and matching integrated provider.

From conductor-blood run `sh blood/qa_embedding/qa_d042535f/reproduce.sh` with the pinned inputs available. The [wrapper](reproduce.sh) lists the commands and creates new private outputs. I ran the constituent commands, overlapping the independent English-only tests with the translation suite. The [suite list](suites.sh) passes each label and suite to `python3 -IB "$N/driver.py" "$R" "$out" LABEL SUITE`. The outer exclusive lock covers every translation-dependent invocation and is closed to children. [Reference runs](reference.sh) are English only. Each private service used a clean home, PostgreSQL Unix socket, distinct loopback ports, denied host user paths, verified binaries and its matching provider. Only synthetic state was used. No real dispatch, external calls, benchmark or release action was performed.

## Paired new controls

[Public comparison](compare.txt) normalizes each source to its original one-based ID. Both insertion orders and each service phase agree. These are independently prepared synthetic events and typed controls, with the product’s public operator question retained. The 9d712b80 data for these controls were freshly generated under [reference](reference/) using the matching pinned service. All negative cases require no surfaced evidence. No positive abstention earns credit.

| Set | Raw search in both builds | 9d712b80 product | b65a84b6 product | Lost passes |
|---|---|---|---|---:|
| Independent 31 | 13/14 positive winners, 17 candidates | 27/31 | 27/31 | 0 |
| Input formatting 19 | Plain-title control only | 11/19 | 19/19 | 0 |
| Typed documents 25 | 13/14 positive winners, 11 candidates | 13/25 | 25/25 | 0 |

* [Independent subjects](novel.json) produced 11 correct hits, two missed positives, one wrong positive, one false accept and 16 correct rejections on each build. CLI, direct and installed packs agreed. These results include a weak two-object ambiguity, opposite instructions, omitted features and unrelated subjects. Four failures persist, zero blocked.
* [Pack formatting](formats.json) improved by eight on both direct and installed paths, with 11 correct hits and eight correct rejections, zero failures or blocked. The focused comparisons cover LF, CRLF, wrapped text, Markdown headings, JSON, YAML, contradictory body text, opposite intent and malformed input. Raw and CLI here use the plain query as a control. Only context packs parse the exact task file bytes, so only they get a format score.
* [Typed documents](typed.json) improved by 12, with 14 correct hits, 11 correct rejections and zero blocked on the CLI and both pack paths. “How should storage work” and its question-mark variant returned the approved storage requirements source alone and with competing documents. In the unpunctuated case raw cosine was 0.3253. Permissions correctly overrode a wrong raw winner. These gains are evidence for typed fact matching and input handling. They do not establish a general improvement in raw semantic ranking.

## Previously sealed aggregate outcomes

**No new correct CLI answer was recovered.** Across both orders and both phases the same three were correct, the same nine abstained with `no_informative_match`, and none was wrong, blocked or a CLI error. The unchanged scorer exited 1, with 0 unique, 12 unsafe and zero in all other categories. This shared safety condition fails a language when an expected answer is absent. It is retained literally, independent of the observed trust and scope of actual returns. No positive abstention received credit.

The [per-language counts](blind-aggregate.json) show one CLI hit and three abstentions for English, Vietnamese and mixed each. Raw winners were correct for 4/4 English, 3/4 Vietnamese and 4/4 mixed. There were no top ties or keyword overlaps. [Aggregate comparison](held_comparison.txt) checked unchanged server winners and margins against 9d712b80 without revealing any text or identifiers. Eight correct winners were withheld, six with raw leads below 0.08 and two with larger leads. The raw server lead does not identify which local lexical, score or condition rule rejected a specific case.

Sealed digest `ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b`. Original scorer SHA-256 `22a570068ae7bd3d125cf5b0d5f732924902e3b1fab6a692d5e39dad48ef2cfd`. All translation-dependent checks took the shared lock before launch. No prompt, answer, timeout or threshold changed.

[Installed pack results](pack.json) matched the CLI counts in every language, both orders and both phases. Each surface delivered 12 correct over 48 observations and abstained 36 times, with zero wrong, unsafe or blocked returns. The 12 returned CLI results verified source, content and trust. [Cleanup](audit.txt) verified all 12 service roots removed, including the matched integrated controls, with 24 distinct listener ports. The private candidate and reference package copies were also removed.
