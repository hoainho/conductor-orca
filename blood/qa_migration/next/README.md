# Migration acceptance for the next package

**The future integrated SHA is still required.** This directory preserves the original 4ccf502d results, maps their evidence, and adds only the previously missing boundary and restart experiments. No future package has been qualified. The new 58-case runner completed preflight without running those cases again.

## Evidence on 4ccf502d

[All 58 cases](map-4ccf502d.md) point to their raw observations. The [original report](../4ccf502d.md) and its expectations are unchanged. The [offline checker](check.py) verifies [42 existing QA files](previous.sha256), candidate identity, receipt references, counts and restart observations.

| Original outcome | Count | Assessment |
| --- | ---: | --- |
| Passed directly | 30 | Includes the four genuine PR 10 controls and the two repeated no-endpoint checks. |
| Failed counting a witness as a vector | 16 | Fourteen index-count failures and two fresh refresh-count failures. Separate checks proved the expected active vector counts and validated the side files. |
| Failed restored-tree comparison | 2 | The sole extra path was the retained `.blood-sources` receipt. The exact old tool ran after rollback. |
| Failed during a busy refresh | 2 | The old count allowed an early status call. The two rollback-conflict workflows completed separately after waiting for the refresh. |
| Blocked before child verification | 8 | All eight original CPython-denied child checks passed separately. Their raw slots remain blocked. |

The original total stays **30 passed, 20 failed, 8 blocked**. Each of the 58 rows has either direct evidence or an independent supplemental result. This reconciliation uses multiple runs with different assertions. No product failure was isolated among the original 20 structural or timing failures. The new line-limit failures below are outside these 58.

**Recall remains visible.** All six original queries missed on 61b118af. The 4ccf502d frozen run stopped earlier. On its separate probes four exact `pending task` queries matched the single pending event via `ledger_outcome`. Both `project recovery` queries still missed with `no_informative_match` and a null nearest document. The synthetic rows contained no such topic. The previous hit requirement fails in both guide cases. The next runner records the requested query, actual reply fields and original hit assertion independently from the current contract.

The 4ccf502d public results come solely from [the prior genuine installation](../public-4ccf502d.json), including its captured commit and tree, plan and install replies, immutable source checks and restored executable. No public clone or external call was made here. Those receipts cannot satisfy a different build.

## New paired controls

[Raw status, verify, restart and rollback receipts](pairs-4ccf502d.json) contain **12 passed, 2 failed, 0 blocked**. Both failures are the same line-count discrepancy, reproduced on genuine main and v9. A pass here means the expected behavior was observed, including explicit negative controls. Four over-cap cases and two disconnected-writer cases had unhealthy native verification as expected.

For each pin, create three authentic rows through the old installed CLI, including a pending task. Keep the unpadded ledger separately. Insert blank LF lines between the second and third rows to isolate the line limit from the summary count limit. Test equal logical line counts with and without the last LF. The last JSON object is complete. Neither the padding nor a missing terminator is claimed as normal output of the old tool.

| Before append | Cases | Upgrade plan / install | Status / verify after append and after restart | Offline rollback |
| --- | ---: | --- | --- | --- |
| 8,191 lines, both endings | 4 | 0 / 0 | 0 / 0 at 8,192. All four eligible rows were embedded. | All four restored the genuine old executable with exact ledger bytes. |
| 8,192 lines, both endings | 4 | 0 / 0 | 2 / 1 at 8,193. The native writer succeeded. Status reported the import limit and verify failed only `nano_brain`. | All four retained the final successful write. |
| 8,193 lines with final LF | 2 | 2 / 2 | Unchanged refusals. No append or restart needed. | Both remained on the old executable. |
| 8,193 lines without final LF | 2 | **0 / 0** | Both accepted an already oversized ledger. The test stopped additional writes. | Both rolled back successfully after service restart. |
| Three rows, network denied to the native writer and its refresh child | 2 | 0 / 0 | 1 / 1. Four eligible, three embedded, one pending and zero failed. Both remained pending after restart without explicit maintenance. | Both retained all four rows. |

All ten successful native writes returned zero. Each first status response was exit 2 with `project busy`. Only read-only status was polled, at most 40 calls and a 25-second deadline, sleeping 150 ms between calls. Exit 1 with positive pending and exit 2 explicitly reporting a busy project are the only retry conditions. The disconnected-writer control stops after three pending observations. Other exit 2 responses are terminal. We never retried a mutation or removed a lock. After clean shutdown, the same isolated PostgreSQL, provider and NanoBrain instances restarted on their own original storage and loopback endpoints. Status and verification were identical after restart. Servers then stopped before offline rollback. All ten ledgers retained the exact digest, pending row, configuration, permissions and post-upgrade content.

**Remaining product questions**

1. `blood/standalone/install_history.blood` counts LF bytes. With 8,193 logical lines and no final LF, 8,192 separators pass both commands. The guide says at most 8,192 lines. Count the last nonempty fragment or explicitly define the cap as LF terminators.
2. Crossing the cap after admission leaves the write durable but disables indexing and healthy verification even after a service restart. Status correctly advises a larger migration and preserving all data. Verify suggests rerunning install. It should carry the same oversized-history guidance. A maintenance mutation was intentionally not retried.
3. The simulated disconnected writer verifies persistent pending visibility, not completion of a manual maintenance job. No automatic repair or destructive action was attempted. No ordinary supported workflow in this rehearsal lost authoritative rows.

## Commands

Use the original QA directory and project launcher on macOS arm64 with the existing isolated Python environment, Git, offline English embeddings, PostgreSQL 16.16 and NanoBrain v2026.12.1504. The original pins are main `844e5a0427026e605097df9c1ef7f3b1f6049fee` and v9 `39f3e3b432c0abaca352bc638798f39101717fdb`. Each tested kit is verified and copied privately. Source and test outcomes remain separate.

```sh
Q=blood/qa_migration
N="$Q/next"
R=/private/tmp/cbrecovery.jztygdql/corrected/frozen/toolkit
B=/private/tmp/cbnb.Dm4ClOLZ
T="$Q/provenance-4ccf502d.json"
export QA_MIGRATION_HISTORY="$PWD"
export GIT_OPTIONAL_LOCKS=0 GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0
(cd "$Q" && shasum -a 256 -c next/previous.sha256)
python3 -IB "$N/map58.py"
python3 -IB "$N/suite.py" "$R" "$B" "$T" --preflight
python3 -IB "$N/pairs.py" "$R" "$B" "$T"
python3 -IB "$N/check.py"
```

The paired command returned 1 on the two admission differences. The other commands succeeded. The [preflight](preflight-4ccf502d.json) verified all 305 manifest entries and both supported objects. [Trusted pins](../provenance-4ccf502d.json) include the full Git, archive, release-record, guide, shim, native and dependency hashes. The rehearsal used commit `4ccf502dd8efea161ee434bd1cf34797230ec6c5`, tree `08fb45fc3d0f540fd851b2b74aec29594a14ea90` and matching installer/provider `9c68556ed78620fedac798b9a37480b1ca4296e4077a7e17de80d22b5c7decbb`. All private services stopped and temporary roots were removed.

## Future run

Use the next independent handoff for NEW_KIT and NEW_TRUSTED. The latter must be a trusted JSON file outside the package containing a `release` object with the following fields from the handoff, in the format of the prior trusted pins. Required fields are `base_commit`, `git_tree`, `main`, `manifest_sha256`, `archive_sha256`, `installer_sha256`, `provider_sha256`, `shim_sha256`, `guide_sha256` and `release_record_sha256`. The launcher must match the frozen payload. Use the same QA_MIGRATION_HISTORY read-only local repository for the two supported pins. Provide a separate, verified local Git repository containing PR 10 commit `809c20f4ec81d464e9ec4474e11685ceeae48a18` and tree `c3ed2d7f9bac3911c1d751c38b0bc50518f9913b`. The suite permits only local fixture acquisition. Omitting the optional PR argument leaves its four slots blocked. There is no fallback to earlier receipts.

```sh
python3 -IB "$N/suite.py" "$NEW_KIT" "$B" "$NEW_TRUSTED" --preflight --local-pr10 "$PR10_LOCAL"
python3 -IB "$N/suite.py" "$NEW_KIT" "$B" "$NEW_TRUSTED" --local-pr10 "$PR10_LOCAL"
python3 -IB "$N/pairs.py" "$NEW_KIT" "$B" "$NEW_TRUSTED"
```

Capture each stdout to a distinct new receipt. The full runner refuses a second 58-case execution on 4ccf502d. Its 58 slots use the revised checks. An unexecuted child stays blocked. New receipts distinguish 64-hex vector files, endpoint configuration and private coverage witnesses. The harness validates owner, single link, mode, finite 512-dimensional vector contents, workspace-bound receipt, stamp names and hashes, and reuses the original scoped server checks for ordinary records. The padded boundary controls rely on native status, verify and independent local layout validation. Final acceptance, a fresh PR 10 run and any changes to the release or receipt format remain subject to the next integrated SHA. This work did not exercise a live account, dispatch, guest environment or production deployment.
