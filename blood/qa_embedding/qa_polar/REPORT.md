# Independent retrieval comparison

Private evidence directory `/Users/hoainho/orca/workspaces/conductor-orca/conductor-blood/blood/qa_embedding/qa_polar`. The [completed integration report](../qa_014501c7/REPORT.md) is preserved with its [checksum](integrated-report.sha256). This comparison covers standalone development packages. It confers no release or integration approval.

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
