# Integrated retrieval and recovery QA on 9d712b80

Private evidence directory `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood/blood/qa_embedding/qa_927b5644`. This report covers the pinned integrated archive only. The separate [f1ef88b9 development report](../qa_7d1e583e/REPORT.md) preserves its own inputs and outcomes. These checks use real local NanoBrain with synthetic projects. They do not exercise owner data, production routing, worker launches or deployment.

## Summary

**Scope and recovery guards held in tested cases. Retrieval still rejects useful evidence, and ambiguous historical uninstalls cannot continue automatically.** Three exact archive checks also fail because the documented removal journal gained one file. These scores overlap and should not be summed.

| Scope | Pass | Fail | Blocked |
|---|---:|---:|---:|
| Original historical 26, adjudicated | 21 | 4 | 1 |
| Same 26 on a clean prior-native origin | 26 | 0 | 0 |
| Original focused 52 | 50 | 2 | 0 |
| Original integrity 89 | 86 | 3 | 0 |
| Project binding, confirmation and retirement subset plus equal-topic checks | 41 | 0 | 0 |
| Copied evidence and source identity | 17 | 0 | 0 |
| Public 18, each product surface | 16 | 2 | 0 |
| Additional conditions, each product surface | 18 | 0 | 0 |
| Supplementary paraphrases, each product surface | 1 | 3 | 0 |
| Original sealed group scorer | 0 | 12 | 0 |
| Individual sealed CLI or installed outcomes, each set of 12 | 3 | 9 | 0 |

## Public recall

The 18 matched public cases produced the same raw scores, winners, CLI and installed pack results as the development build. [Detailed public comparison](public_scores.txt) includes all cases and the older 3098341a baseline. The [raw public receipt](public.json) captures both source orders, before and after restarting the provider, database and service. Counts are per distinct query and project, with four observations each. All 72 observations agreed across order and restart. A positive abstention is a failure. Only an expected absence earns credit for showing nothing.

| Category | Raw vector winner | CLI | Installed pack |
|---|---|---|---|
| Vietnamese paraphrases, 2 | 1 correct, 1 wrong | 1 correct, 1 abstention | 1 correct, 1 abstention |
| English paraphrases, 3 | 2 correct, 1 wrong | 2 correct, 1 abstention | 2 correct, 1 abstention |
| Direct control, 1 | 1 correct | 1 correct | 1 correct |
| Explicit exclusions, 7 | 7 correct | 7 correct | 7 correct |
| Unrelated, including one missing excluded object, 4 | 4 candidates | 4 abstentions | 4 abstentions |
| Ambiguous outcome, 1 | 1 candidate | 1 abstention | 1 abstention |

Raw search ranked 11/13 positive cases correctly and supplied candidates on all five controls. Both product surfaces passed 16/18, failed two and blocked none. On 3098341a both passed 12/18, with the same 11 correct hits, two wrong positives and four false matches. No raw winner changed. All delivered public answers were scoped to the expected project and compared against the exact stored summary. CLI trust flags and installed evidence warnings were checked.

[18 additional condition cases](extra.json) passed on both surfaces. The eight positives include a compound object and late exclusions. All ten missing, contradictory or unrelated conditions were rejected. Each order and startup phase agreed. [Four supplementary public paraphrases](paraphrase.json) separately scored two correct raw winners and two wrong. The CLI and pack each delivered one correct, zero wrong, three abstentions and no blocked cases. These extra denominators are independent of the original 18.

### Reproductions safe to share

Use only the [original public inputs](../public-recall-inputs.json) and the new [input-only JSON](../qa_7d1e583e/public-input-only.json) with SHA-256 `10dcf2a75f83b3a0c71476c8d843ae0ce5a005eaac0efbbccaabde65e525d3d0`. Keep the reserved cases and their outputs private.

1. In the refund versus backup project, “phục hồi dữ liệu” ranks refund 0.5576 above backup 0.4873. In the refrigerator, train and water project, “appliance repair” ranks the train 0.3939 above the intended refrigerator 0.2836 in third place. The CLI returns `no_informative_match` and both product surfaces withhold evidence. Simply accepting the raw winner would deliver the wrong task.
2. With the four public hotel, picnic, concert and garden tasks, “morning meal at the inn” ranks the correct hotel event 0.5223 versus 0.4707. Both product surfaces abstain. The observed raw first score and margin of 0.0516 both fall below the fallback requirements of 0.55 and 0.08 in `blood/standalone/install_rank.blood` at line 220 of the pinned package. The CLI does not disclose the local score on a miss. Raw scores alone cannot prove the exact local branch. A useful diagnostic would distinguish missing noun support, low score and insufficient lead without exposing private query text.
3. The same project returns the right event for “cold season musical performance” on all surfaces. “Outdoor lunch hamper” and “accommodation reservation” have wrong raw winners and are withheld. These cases and the original exclusion checks guard against both indiscriminate suppression and unsafe acceptance.

## Integrity and recovery details

The [original focused checks](checks.txt) scored 50/52, two failed, zero blocked. Both failures concern historical restoration. Four assertions for refusing the damaged historical checkpoints without mutation pass literally, but the actual error is ambiguous removal metadata. Those four do not demonstrate that vector validation was reached. The separate prior-native and current controls below reach that check. The three unrelated matches previously seen on 4ccf502d no longer appeared.

* [Five restored fixtures](loss.json) independently omitted ledger, index and source receipt together while keeping the wrappers, manifest and server rows. Status, plan, plain install and upgrade retry returned 2. Verify returned 1. All [13 operations and follow-ups](extra-loss.json) preserved files, timestamps, both scoped server rows and PostgreSQL row versions. Fresh empty and complete restore controls passed. Durable comparisons cannot exclude every transient action.
* [Current incomplete vectors](extra-checkpoint.json) at positions two and three blocked plan and install with exit 2 and provider refresh with exit 3, with another eligible document waiting. Each refusal left the same three scoped rows, files, timestamps and row versions. Both repaired cases reached four rows and verified. [Middle](native-2.json) and [late](native-3.json) prior-native checkpoints separately produced a damaged-vector error before writes, then passed reinstallation and verify after the missing component was restored.
* [Historical middle](damage-2.json) and [late](damage-3.json) scenarios began with a genuine old Python installation migrated to the previous native package and then uninstalled. The retained snapshot and missing metadata trigger the ambiguous-snapshot refusal before vector inspection. Repairing either checkpoint still yielded install 2 and verify 1. This leaves that origin unable to continue automatically. Preserve the snapshots and consult a verified matching backup. No deletion or marker rewrite was used to force continuation.
* [Binding](boundaries.json) and [sentinel checks](edge.json) found zero fallback requests after successful deliberate probes. Direct and installed context included the right source and warning on positive cases. Missing or mismatched evidence withheld recall. An installed wrapper called from another directory remains bound to its installed project. [Selected verification](scope.json) allowed a verified winner with nine records and one missing unselected mapping only under `recall_only` with `selected_only` and null full totals. Eight records, a missing winner or missing local checkpoint blocked recall. Full status and verify failed on every incomplete project.
* [Direct writes](direct.json) reached three then four mapped events before a maintenance CLI ran. [Pending and stale receipts](pending.json) prevented disclosure of both new and previous rows until confirmation. [Equal topics across projects](collision.json) reproduced an exact raw winner for a locally unconfirmed generation that remained absent from CLI and both context paths through restart. Once confirmed, the two projects returned their own exact sources.
* [Retired worktrees](retirement.json) retained the original confirmed event, excluded the newly reused foreign path and refused altered or missing historical evidence. [Removal controls](removal.json) covered fresh, current main with and without prior activity, and v9 installs. All four current removal and reinstall operations exited 0.
* [Copied evidence](copied.json) passed 17/17 independently, zero failed or blocked. Ten attempts using a foreign receipt, index, both or all three memory inputs, including after restart, returned CLI exit 2 with no evidence from direct or installed packs. Five healthy controls and two ambiguous queries passed. Five events across the two workspaces had five source paths, five documents, five chunks and five mappings but only three distinct stored vector IDs and values. The two equal local events retained separate IDs and mappings with one shared vector. Both ranked at 0.782702 and caused an ambiguous result before and after restart. The scoped DB snapshots stayed unchanged.

## Package and reproduction

[Provenance](provenance.json), [manifest check](manifest.txt), [dependency pins](archive-pins.txt) and [scorer digests](scorer-pins.txt) retain identity. The isolated copy passed Git fsck, verified the requested parent and base ancestry, and matched all 316 SHA256SUMS entries. The archive and its extracted non-Git payload were compared separately with the 315 package entries. Each fixture rechecked these files and executable bits.

| Input | Verified value |
|---|---|
| Git commit | `9d712b80add528def0fa15ec51761e6c4a6ab5fb` |
| Tree | `4340e99d9fa72405fc4bf10424d97b528fff9273` |
| Parent | `55d2f6a3206b2f5c8d9d42f8770c726e143c83a7` |
| Base ancestor | `844e5a0427026e605097df9c1ef7f3b1f6049fee` |
| toolkit.tar | `bc377c2c4da59db6fba746a2320b0fbf0aa2ced6e1d0cab5c8c6da99c9fc5a2a` |
| SHA256SUMS | `1454e1377ba2a90efb718053dc6e1a851f37b4a8063a1ddc982c39b90867b7f0` |
| Native installer and provider | `927b5644da09eb8f9648745e08dde07a34870fdcf9fce757e08e0418e43ac75b` |
| Installer shim | `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9` |
| Guide | `cdb0c4c66d1ec8016ef45c5fa9106c25994c94385b70d545dece32f4b301758e` |
| blood-release.json | `7ebc74d8078b3fd4402abdc0d3a06e6d5192e21a2f910db597d7d0d81b11e68d` |
| NanoBrain | `40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae` |
| postgres | `f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d` |
| psql | `95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7` |
| Original sealed digest | `ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b` |
| Original scorer | `22a570068ae7bd3d125cf5b0d5f732924902e3b1fab6a692d5e39dad48ef2cfd` |

Run `sh blood/qa_embedding/qa_927b5644/reproduce.sh` from conductor-blood with the same pinned dependencies, original frozen archive and coordinator-provided coordination file. The [replay wrapper](reproduce.sh) runs the constituent commands below sequentially into a fresh private receipt directory. In this run I overlapped independent English-only groups with the translation group. [driver.py](driver.py) obtains an exclusive advisory lock on `/private/tmp/aya-502-translation.AbmnnQq8` before launching each translation-dependent command, closing the descriptor to child processes and releasing the lock on return. Waiting for the lock does not affect test timeouts. The original scoring and product code are unchanged. This is functional QA with no benchmark.

```sh
umask 077
N="$PWD/blood/qa_embedding/qa_927b5644"
sh "$N/extract.sh" > "$N/root.txt" 2> "$N/manifest.txt"
R=$(cat "$N/root.txt")
python3 -IB "$N/verify.py" "$R" > "$N/provenance.json"
shasum -a 256 -c "$PWD/blood/qa_embedding/qa_1150cf24/pins.txt"
sh "$N/suites.sh" "$R" "$N" translation
sh "$N/suites.sh" "$R" "$N" recovery
sh "$N/suites.sh" "$R" "$N" binding
sh "$N/suites.sh" "$R" "$N" copied
sh "$N/assess.sh" "$N"
```

Those commands identify the original execution directory. For replay, use the wrapper to avoid overwriting existing receipts. [suites.sh](suites.sh) lists every invocation, including both damaged row positions. The exact provider comes from the extracted package via `/bin/sh blood/upgrade/instance.sh /private/tmp/cbnb.Dm4ClOLZ "$R/libexec/conductor-memory"`. Each instance uses a fresh home and private PostgreSQL directory with a private Unix socket, isolated synthetic Git repositories and private loopback listeners. The previous pinned checkout supplies legacy installation and original v1 fixtures only. External endpoints, account history and host memory recall were excluded. No repository Harness markers or local Harness CLI were present.

## Serialized sealed results

The unchanged original scorer reported **0/12 unique, 12/12 unsafe, exit 1**. Its other original counts were all zero. It requires every query to return a valid hit before its language group is considered safe. Missing one answer marks all four in that group unsafe. Each group had three abstentions. [Aggregate receipt](blind-aggregate.json) preserves this result. The following diagnostics do not change the score and no positive abstention earns credit.

Raw search ranked 11/12 correctly and one incorrectly, without a tie or keyword match. Individually, the CLI delivered three correct, zero wrong, nine abstentions, zero errors and zero unsafe returns. Each of English, Vietnamese and mixed had one correct CLI hit and three `no_informative_match` abstentions. English and mixed each had four correct raw winners. Vietnamese had three correct and one wrong. Both orders and phases agreed. All 12 actual CLI returns across the four observations verified against one scoped server source, matching content and an untrusted flag. All groups had four distinct vectors and unchanged ledgers.

The [aggregate margin diagnostic](margins.txt) shows that six of eight correct raw winners withheld by the CLI led by less than 0.08, while two led by at least 0.08. One wrong raw winner was also withheld. This is consistent with the package’s conservative phrase fallback. Subject anchoring, absolute cosine, term eligibility and candidate filtering can also affect the decision. No exact internal rejection cause is inferred for a specific sealed prompt. Run `python3 -IB "$N/margins.py" "$out"` on the private receipts to reproduce this aggregate only.

The [independent installed pack](pack.json) supplied one correct answer and three abstentions per language in every phase and order, 12 correct, 36 abstentions, zero wrong and zero unsafe over 48 observations. The extra omission seen once on the development build did not recur under the exclusive lock. Build and scheduling both changed, so this does not prove a cause. The [aggregate diagnostics](observed.txt) contain no prompt or answer text.

## Historical origin and archive checks

The [original regression scorer](score.txt) passed its first 21 checks, including negation, late exclusion, short and mixed language, duplicate-vector ambiguity, offline and wrong provider controls. The [original historical run](refresh.log) failed on append because no wrapper had been installed after the ambiguous snapshot refusal. The [observed replay](legacy-observed.json) showed plan, upgrade, repeat and replay exit 2 and verify 1 without changes. Applying the original expectations, four checks failed for preview, coverage, retention and replay, and new append was blocked. The scorer itself stops on a missing pending count. No replacement values were supplied. [Clean previous-native control](regressions-native.txt) passed 26/26, with distinct sources after reformat, duplicate replay and new event append. Four documents mapped to three distinct vectors, and the duplicate-summary query abstained.

The prior [89 assertions](integrity.txt) scored 86 passed, three failed, zero blocked. The three exact-tree equality assertions for main, v9 and empty main removal failed. A separate [diagnostic replay](journal.json) showed that in every case all original file hashes and modes were unchanged. The sole addition was `removed-manifest`, identical to the prior live manifest, as specified in the pinned guide at line 99. This is an expected contract change. The raw score stays 86/89. The diagnostic used `python3 -IB "$N/driver.py" "$R" "$N" journal journal` and is included in the replay binding checks under the copied group.

[Cleanup audit](audit.txt) verified all 30 private service roots absent, with 60 distinct listener ports. All seven translation-dependent commands logged exclusive access. No earlier failures were overwritten.
