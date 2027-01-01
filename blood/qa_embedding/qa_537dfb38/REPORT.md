# Provisional integration QA on fa0b47c9

Private evidence directory `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood/blood/qa_embedding/qa_537dfb38`. This is isolated functional QA on synthetic data. It does not establish production readiness or approve release. The [original integration](../qa_014501c7/REPORT.md), [standalone comparison and paired timing](../qa_polar/REPORT.md) and original failure receipts are preserved separately. There was no timing campaign on this build.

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

## Reserved aggregates

The [unchanged scorer](blind-aggregate.json) returned 0/12 and exit 1. Its original group rule flags every item in a language unsafe if any required hit is absent. All three language groups had omissions. This preserves the original 12 unsafe flags. [Individual diagnostics](observed.txt) found zero unsafe surfaced evidence, zero wrong surfaced results and no errors. No prompt or individual answer is disclosed.

| Language | Raw correct | CLI correct / abstain | Direct pack correct / abstain | Installed pack correct / abstain |
|---|---:|---:|---:|---:|
| English | 4/4 | 1 / 3 | 1 / 3 | 1 / 3 |
| Vietnamese | 3/4 | 1 / 3 | 1 / 3 | 1 / 3 |
| Mixed | 4/4 | 1 / 3 | 1 / 3 | 1 / 3 |

This is 3 hits and 9 positive misses per product path, with zero blocked. Eight correct raw winners and one wrong winner were withheld, with no raw ties. Each pack produced 12 hits and 36 abstentions across 48 observations. The [corrected standalone comparison](held-vs-corrected.txt) and [earlier integrated comparison](held-aggregate.txt) preserve rank and margin in all four cells. Per-query CLI outcomes were unchanged. Pack comparisons use aggregate counts only. The scorer and input hashes remain `22a570068ae7bd3d125cf5b0d5f732924902e3b1fab6a692d5e39dad48ef2cfd` and `ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b`.

## Migration, indexing and project evidence

| Assertion set | Pass | Fail | Blocked |
|---|---:|---:|---:|
| [Source scope, pending confirmation, project boundaries and retirement](safety.txt) | 41 | 0 | 0 |
| [Copied evidence and duplicate identity](supplement.txt) | 17 | 0 | 0 |
| [Main and v9 verdict identities](extended.txt) | 10 | 0 | 0 |
| [Original removal, proof and reinstall assertions](extended.txt) | 6 | 3 | 0 |
| [Independent original-content and journal checks](extended.txt) | 4 | 0 | 0 |

The [lifecycle exercise](journal.json) migrated populated Python main `844e5a0427026e605097df9c1ef7f3b1f6049fee` and v9 `39f3e3b432c0abaca352bc638798f39101717fdb` projects, plus empty main and a fresh native control. Each successfully uninstalled and reinstalled using its own synthetic storage. Each preserved original state, receipt, index and scoped rows. A missing main proof refused reinstallation without mutation. Three exact archive comparisons failed because the new retired archives each include an additional `removed-manifest` equal to the previously active manifest. Separate checks found all original files and modes preserved and no lost history. The fresh control required no retirement archive. These scores are distinct and overlapping. This run did not re-adjudicate older unprovable removal snapshots from the [historical integration suite](../qa_014501c7/score.txt).

Each successful append preserved the old ledger prefix. Passive server observation found two chunks, two mappings, two vectors and zero pending in each project without invoking reinstall, status or another maintenance call. A new service and fresh CLI, direct and installed client processes retrieved each original event. The independent server checks confirmed both exact source hits for every project and a minimum cosine above 0.999. The stored model label per database row remains outside the public search evidence.

The [verdict test](verdict_confirmed.json) uses a private simulated terminal receipt only. There was no worker launch, live dispatch or user account. Actual migration, ledger command, provider, NanoBrain, PostgreSQL and pack processes were exercised. Wrong task receipts did not authorize a verdict. Matching receipts bound the canonical event to its project and exact launch, then survived restart. Repeating the command did not add a duplicate. Valid prior events lacking a worktree path required an eligible matching launch. Misbound task, path and foreign-project cases could not establish the result.

Unconfirmed rows, previously confirmed but stale evidence, foreign projects with the same topic, copied index and source receipts, changed retired worktree events, and new repositories reusing a retired path were withheld. Genuine positive controls succeeded. The fallback sentinel was reachable by the test itself and received no product requests. [Two identical events](copied.json) retained two source identities, documents, chunks and mappings with one vector. Their equal scores caused abstention. Across both projects five sources shared three distinct vectors.

## Identity and exact reproduction

[Read-only Git check](git-identity.txt), [private extraction](manifest.txt), [provenance](provenance.json), [SHA-256 list](archive-pins.txt). The applicable AGENTS guidance requires a separately packaged toolkit for Blood and pinned Python origins. No Harness marker or CLI was present. Live session history was excluded by the task isolation requirement. Frozen material remained read-only.

| Input | Verified identity |
|---|---|
| Commit | `fa0b47c95d6cb85a267ed6137ff1ee6fb4d2215a` |
| Tree | `1c86951d18da0ec3a73aa903160f57d75dcfdce1` |
| Parent | `04a1533ac26f512947a8756982cf908f1eb1de95` |
| Main base, 43 commits and 197 paths | `844e5a0427026e605097df9c1ef7f3b1f6049fee` |
| Previous integration, 12 commits and 24 paths | `32cf07a131a00e4d087d0f2dce284fbbb2ef9821` |
| private.patch | `78d1f4ffe70f1ca7493ba759cb32da4137ad62577c3351cf234eac1198e34089` |
| toolkit.tar | `59cdae40f88d86114038d68ef5f5c638b9a82cbf9fec5a073dcf44e9084de693` |
| SHA256SUMS | `955dbaffaf47c96764afa311190600db57d8db4c3661ec35bcc50b8ef00d4f39` |
| blood-release.json | `3e209aad954b83ff1b108470e87760c231cc218f318f7ea66002044106c14f62` |
| Native installer and provider | `537dfb382e18d3880a7c424e3c9bda732834823a0db3724f420403782d9a2581` |
| Launcher | `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9` |
| Guide | `5a781f0c58d10095871ea0f48f99e3b434fcc59aa4d0684858162c52b4bb24cd` |
| NanoBrain | `40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae` |
| postgres | `f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d` |
| psql | `95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7` |

The archive from `/private/tmp/cb-life.71inifey/provisional` matched all 326 checks including itself. The test compared all 325 extracted files to both the manifest and archive payload. Extraction with `tar -xpf` retained executable modes and hard links. Git fsck, release metadata, parents and ancestry matched the read-only Git checkout. Each service used a private home, dedicated loopback ports, an isolated Unix-only PostgreSQL cluster and `sh blood/upgrade/instance.sh /private/tmp/cbnb.Dm4ClOLZ "$R/libexec/conductor-memory"`. Network and home restrictions were unchanged. The exclusive translation flock was outside the product on `/private/tmp/aya-502-translation.AbmnnQq8` for relevant cases only. The [driver](driver.py) checks one suite at a time, with free space checked before each fixture.

Original commands from the repository root follow. The result files are write-once. For a new run use fresh output paths and retain the same frozen sources, dependencies and coordination file.

```sh
umask 077
Q="$PWD/blood/qa_embedding"
T="$Q/qa_polar"
M="$Q/qa_537dfb38"
python3 -IB "$T/integrated.py"
sh "$M/extract.sh" > "$M/root.txt" 2> "$M/manifest.txt"
R=$(cat "$M/root.txt")
python3 -IB "$M/verify.py" "$R" > "$M/provenance.json"
mkdir -m 700 "$M/.sealed"
sh "$T/test.sh" "$M" journal verdict_confirmed boundaries pending retirement collision copied actions body conditions novel fresh typed formats public_direct blind pack direct_blind
sh "$M/finish.sh"
sh "$T/close.sh" "$M"
```


All [18 private service roots](audit.txt) with 36 distinct listener ports were stopped and removed, and the [private package and archive](removed-package.txt) were removed after re-verification. Disk headroom was monitored throughout. No existing data was cleaned. The [path inventory](evidence-files.txt) covers the current dispatch reports, public probes and other non-sealed evidence files. Private reserved traces remain excluded.
