# Ledger growth and retained history on 3098341a

This is a provisional synthetic migration check. The release under test excludes the held filter. No routing, user account, held-out evaluation, benchmark, PR 10 retest or final-package qualification is implied.

## Provenance

[Trusted values](pins-3098341a.json) and [extraction receipt](provenance-3098341a.json) cover Git commit `3098341a59d2b6a2170088ad27839026aba8deac`, tree `2133add669a9f1e54aa43879b2722523a1aa98ec`, parent `8e93b16ec3e8738db0c1bc6f26a0081738dfcb43` and the main ancestor below. The harness first checked copies of the archive and manifest, extracted into a new private directory, verified the entire 312-entry bundle and release record, checked Git identity and connectivity, preserved the native binary hardlink inside an independent copy and pinned these digests. No product binary ran from the shared bundle.

| File | SHA-256 |
| --- | --- |
| toolkit.tar | f31f9a90d3adcfb2e8f15a79aecd9422094cd0e04b459df5b51969b869e31f4c |
| SHA256SUMS | 948c1cdf76647764791af745f781a6850a997a48d1812021c5a030f4568707ca |
| blood-release.json | deef1994f09ceac9c8183588006aa2e23688d8f91d4552b8f3341d2c17065b08 |
| native-bin/conductor-install and libexec/conductor-memory | 6d792a5b10b8d22dba3d781f64bf246581902037e2f18ac2a18fa2160b4abe67 |
| bin/conductor-install | 1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9 |
| docs/blood-upgrade.md | 0140d8f060f0aadc1131bf24d281a54b87306ff712c42f86446aa9dcff06de4f |
| PostgreSQL 16.16 bin/postgres | f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d |
| bin/psql | 95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7 |
| NanoBrain v2026.12.1504 | 40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae |

## What the revisions actually enforce

For both Python pins, `README.md:17` promises a stamped valid ledger line. `docs/install.md:97,103,105` describes the wrappers, project ledger, lazy private directory (0700) and files (0600), overrides and refusal rules. Neither writer defines a 512-event, 8,192-line or 16 MiB migration ceiling. Neither requires a memory summary.

* Main `844e5a0427026e605097df9c1ef7f3b1f6049fee`, tree `8bd357fd7c4cab6557c4421f0a907bbf1fc5f374`. See `schemas/ledger-line.schema.json:5–17,37–42`, `conductor_orca/schema.py:109–125` and `conductor_orca/ledger.py:45–64`. The writer validates the stamped input, adds provenance, locks, appends compact sorted UTF-8 JSON plus LF and syncs. It never checks the previous final byte. The span reader in `conductor_orca/ledger_span.py:96–102` processes physical lines and can skip broken input.
* v9 `39f3e3b432c0abaca352bc638798f39101717fdb`, tree `1ec0ae663c3598ef17238497e228237fd49a125e`. See `schemas/ledger-line.schema.json:5–35`, `conductor_orca/schema.py:114–130`, `conductor_orca/ledger.py:140–163,191–202,222–275` and `conductor_orca/ledger_span.py:101–107`. Run IDs, events and results have additional constraints. Physical line positions can matter for replacements. The locked append primitive checks duplicates for run IDs and inserts a missing LF before appending a new terminated record.

**Historical main caveat.** In both discovery receipts, `old_writers` starts with two complete historical objects lacking only the last LF. The actual installed main writer returned 0 and left only two physical lines, one invalid, because it joined the last two objects. The actual v9 writer returned 0 and left three parseable lines. Both retained the entire old byte prefix and exact new object suffix. This is a risk after a correct, byte-preserving rollback to main if the input lacked a terminator and no successful native append added one. Before resuming main writes, check for a complete terminated final line. If absent, pause, preserve a verified copy and obtain owner-reviewed recovery. Do not treat a successful installer verify as a ledger parse or trim, split or rewrite the ledger automatically.

### Frozen 4ccf502dd8efea161ee434bd1cf34797230ec6c5

Tree `08fb45fc3d0f540fd851b2b74aec29594a14ea90`. Tracked `blood/upgrade/guide.md:68,75,149,151` and packaged `docs/blood-upgrade.md` have SHA-256 `088f96ba010cf2d0935df27a82cc15f7e1cdb3e0ae2242076f270530898d0404`. The guide capped the ledger at 8,192 lines and 16 MiB, and the entire eligible set at 512. Source references below are relative to `blood/standalone/` at this revision.

* `install_history.blood:5–31` checked the file size, accumulated bytes and **LF bytes**, including blank line separators. Eight thousand one hundred ninety-two LFs can delimit 8,193 logical lines when the last nonempty fragment is unterminated. `install_index.blood:7–71,267–310` then split on LF, skipped trimmed empty lines, rejected malformed ledger JSON, scoped records, validated events, derived summaries, and deduplicated canonical identities across the ledger and four typed sources before the port prerequisite. Repetitions and unrelated worktrees consume input bytes and separators without necessarily adding a vector. Equal projected text may still describe distinct events.
* `install_index.blood:146–232,343–349` used one 30-second budget across the two passes. `install_semantic.blood:46–61` required per-source server search evidence. `install_sources.blood:9–45` allowed up to 520 receipt parts (three headers, five file markers and 512 active IDs). `install_snapshot.blood:9–28` distinguishes metadata checks from capped file reads. A 512-dimensional local vector, a file marker, a coverage witness and a confirmed server mapping are different things.
* `ledger.blood:66–110,132–170,273–279` could insert LF and sync a new entry without checking the reader's caps. `install_verify.blood:85–100` and `install_upgrade.blood:60–92` explain the separate failed health and available offline rollback. In the [earlier paired receipts](pairs-4ccf502d.json), **both** 8,193-line sparse tails really installed with three eligible rows. Four successful appends from 8,192 sparse lines left status 2 and verify 1 across restart. All four retained the new row on rollback. This proves import of those sparse tails only. A dense unterminated 8,193-event history with distinct in-scope rows failed the 512-summary limit on both pins. Treating all 8,193 distinct eligible events as previously supported would overstate compatibility.

### Integrated 3098341a

Tracked `blood/upgrade/guide.md:68,75,83–87,159–167` and the packaged guide have identical hashes. Source references below are relative to `blood/standalone/` at this integration commit.

* `install_history.blood:3–61,193–203` counts up to 8,193 nonblank records, including repetitions and foreign events, before eligibility filtering. Byte 10 separates lines. Empty lines or lines containing only SP, TAB and CR consume bytes only. The 16,777,216-byte cap includes all separators. A final LF does not create another record. `ledger.blood:135–178` checks the existing contents under lock, includes any missing separator and the new LF in the byte check, rejects overflow before writing and starts refresh after sync. This guard applies to the recognized native project ledger. Other writers can still exceed the limit.
* `install_index.blood:7–66` scopes events before canonical deduplication and permits one current typed fact per file and topic. `blood/memory/memory_policy.blood:19–30` defines 12 topics and approved closed facts. Four typed files add up to 48. `install_sources.blood:9–46` allows 3 + 5 + 8,193 + 48 = **8,249** parts within 1 MiB. Only the 8,241 IDs can be active vectors. The receipt digest, per-generation witness and service metadata are independently checked.
* `install_index.blood:159–261` reads the full generation on each attempt, stages at most 512 changes and resets the 30-second guard per 512 rows in each pass. It can compute and discard a late checkpoint before deferring its write. `install_semantic.blood:46–68` requires exact workspace, document, source, collection, projected text and score at least 0.99. Only exit 3 explicitly saying the batch was saved permits the documented continuation after checking the queue. `install_rank.blood:14–55,75–114` scopes large-index recall to selected evidence. `install_upgrade.blood:60–118` switches only after coverage and archives the complementary files during rollback. `install_history.blood:118–149` binds retained main provenance.
* At full size 17 ideal attempts scan at least 140,097 source positions in the first pass and request at least 77,873 per-source confirmations in the growing second passes, before status, verify and retry. These are loop counts from source and the batch shape, not measured HTTP traffic. A 512-change bound does not bound total work to 512 reads. Revalidating earlier sources makes total cost grow faster than a single linear scan. A separate operational budget is necessary.

## Offline comparison

[4ccf502d](limits-4ccf502d.json) and [3098341a](limits-3098341a.json) each have **52 matching observations, 0 mismatches, 0 blocked**. Each observation runs both plan and install with no service access, after two authentic historical CLI appends. Each dense and foreign bank has 8,194 distinct valid rows checked with the corresponding old schema. Additional rows use the old stamped template with distinct item and dispatch values. Sparse banks contain only three objects. The tool snapshots the synthetic target's names, bytes or link targets, ownership, modes, inodes and mtimes after fixture preparation and compares after each command. All 208 commands left the target unchanged.

| Observation per build across both pins | 4ccf502d | 3098341a |
| --- | ---: | ---: |
| Reader refused before endpoint, exit 2 | 22 | 12 |
| 512 eligible limit, exit 2 | 10 | 0 |
| Discovery reached missing endpoint, exit 3 | 20 | 40 |

Dense 512 and 513 and each of dense, foreign and sparse 8,192 / 8,193 / 8,194 were paired with and without final LF. Repeated 8,193 and 8,194 records and three valid events padded to 16 MiB or one extra byte used unterminated tails. In the integrated build both endings agreed. Only 8,194 nonblank or oversize byte controls hit the reader limit. The refusal told users to pause writes, retain history and request a larger migration. Reaching the missing endpoint is only discovery evidence.

## Private service method

The legacy project is installed from a new checkout of the actual historical commit, with its own project-local OMP rules, fixture policy/config, unrelated rule and note, private home sentinel, historical judge state, two stamped CLI ledger events without `memory_summary` and a pending task. For the maximum case, 8,191 additional distinct synthetic v9 events are validated against the pinned schema and passed to v9's genuine `append_once` primitive using one isolated interpreter. The first two use the actual CLI. Additional events reuse the stamped template and do not claim independent policy evaluation or 8,191 CLI launches. The four supplemental typed inputs are synthetic approved records using the 12 allowed topics each. Targeted cases prepare synthetic byte layouts directly from validated old rows.

Each service exercise gets a private database, sandboxed queue-enabled NanoBrain, matching local provider and separate loopback endpoints. The launcher stops after fixture setup. The same isolated data and ports are reopened, shut down after the first batch and reopened again with new PostgreSQL, provider and NanoBrain processes. No remote endpoint is accessible. Mutating continuation requires the saved-batch message, idle queue, exact progress and the original Python gate still working. Each inventory counts independent scoped active paths, documents, chunks, mapping IDs and non-null vectors via a read-only SQL transaction on the private Unix socket. At full coverage the test recomputes source and checkpoint IDs, checks exact ledger projections, typed source/topic, local content hash against the database, 768-dimensional server storage, private receipt bytes and witness. The native tool independently checks local vectors and server evidence. Shared embedding blobs are allowed for identical projections. The service does not expose per-vector model labels through this API.

A repeat install must report unchanged, add zero documents and vectors, preserve target bytes and metadata and retain the ordered server mapping digest. Native over-limit checks compare the entire target before and after, require exit 2 and check status and verify again. All three services must stop before rollback. The alternate must become the expected private archive with the same inode, exact native manifest and wrappers. Main also requires the exact retained origin record. Historical wrappers, toolkit links, configuration, unrelated files, ledger and pending task are compared, then the real legacy installer and policy gate run with native execution denied on the identity probe.

### Calibration and targeted imports

| Receipt | Result | Observation |
| --- | --- | --- |
| [Initial main](pilot-3098341a.json) | Failed timing check | All 30 early status reads were busy. Only 512 confirmed before this trial stopped. Later steps blocked in this trial. |
| [Initial v9](sample-3098341a.json) | Failed comparison | 513 confirmed and rollback returned success. The previous tree comparison rejected the new rollback archive. It did not establish restored executable identity. |
| [Main, bounded wait and archive check](pilot-archive-3098341a.json) | Passed | 512 installed, native append to 513, seven busy status replies, then healthy, 513 SQL mappings, 3 blobs, 517 receipt parts and two witnesses. Offline rollback preserved all 220,556 bytes including the new row. |
| [v9, archive check](sample-archive-3098341a.json) | Passed | 465 ledger events + 48 typed. 512 then one after restart. 513 mappings, 50 blobs and 521 receipt parts. Offline rollback preserved 200,008 bytes. |
| [Main, 8,193 unterminated](tail-3098341a.json) | Passed | 8,190 out-of-project events retained and excluded. 3 eligible + 48 typed, 51 mappings. Append refused without change. 4,095,267 bytes retained. |
| [Main, exact byte cap](bytes-3098341a.json) | Passed | Three events plus padding, 48 typed, 51 mappings. Append refused without change. 16,777,216 bytes retained. |

The first two failed harness attempts are retained separately. The bounded wait allows up to 60 read-only checks spaced one second apart on explicit busy or pending. The corrected comparison verifies the documented archive and main provenance before omitting them from the historical tree comparison. Neither change relabels an old result. Calibration elapsed times were 79.20 seconds on main and 59.24 on v9 for the complete private scenario. The exact-byte exercise recorded a 135,282,688-byte maximum resident size on the first install. Whole-system free-space deltas include unrelated concurrent activity and are not isolated disk costs.

## What the operator must do

Use the verified original checkout at its recorded path and a separate verified native package. Set the dedicated service port, pause writers, keep the original installation and all copies, and issue the guide's upgrade plan. Then run one foreground install.

```sh
export CONDUCTOR_MEMORY_PORT="$PRIVATE_PORT"
"$NEW/bin/conductor-install" plan --target "$P" --upgrade-from "$OLD"
"$NEW/bin/conductor-install" install --target "$P" --upgrade-from "$OLD"
```

A healthy plan reports eligible and pending, with `server_embedded=null` and `server_check=unverified`. On a partial publication the install itself returns **exit 3** and `verdict=missing_prerequisite`. Its message reads as follows.

> Bounded indexing batch saved. The ledger is intact and coverage is incomplete. Keep writers paused, check the local embedding queue and repeat the same install command to resume. Do not truncate history.

For this message only, keep the old checkout and writers paused, check the isolated queue and repeat the same install. An empty service queue describes work already submitted. It cannot clear sources which the installer deferred. Do not loop on every exit 3. When the installer returns 0, require idle queues, zero pending and failed, full local and server coverage and successful verification before resuming.

```sh
"$NEW/bin/conductor-install" plan --target "$P" --status
"$NEW/bin/conductor-install" verify --target "$P"
"$NEW/bin/conductor-install" plan --target "$P" --recall "pending task"
```

For the rollback check, stop writers, wait for any refresh and stop the isolated service. Keep both checkout paths intact. The final CLI is the original Python installer.

```sh
"$NEW/bin/conductor-install" plan --target "$P" --rollback-to "$OLD"
"$NEW/bin/conductor-install" install --target "$P" --rollback-to "$OLD"
"$OLD/bin/conductor-install" verify --target "$P"
```

The initial upgrade path returns `index_pending` in `blood/standalone/install_upgrade.blood:96–101`. The detached process is separately triggered by the **installed native append** in `ledger.blood:156–159`, via `install_refresh.blood:3–34` and `main.blood:25–35` in that same directory. Its bounded refresh loop does not complete the original unswitched upgrade.

### Full distinct v9 history

The native plan reported 8,241 eligible, 0 indexed, 8,241 pending and one pending task record. Sixteen foreground installs each returned 3 with the saved-batch message, 512 new documents, 512 new local checkpoints and zero failures. The confirmed totals were 512, 1,024, 1,536, 2,048, 2,560, 3,072, 3,584, 4,096, 4,608, 5,120, 5,632, 6,144, 6,656, 7,168, 7,680 and 8,192. The remaining counts were 7,729, 7,217, 6,705, 6,193, 5,681, 5,169, 4,657, 4,145, 3,633, 3,121, 2,609, 2,097, 1,585, 1,073, 561 and 49. Call 17 wrote 49, exited 0 with `installed` and confirmed 8,241 on both sides with zero pending or failed. That is **16 required additional foreground invocations** after the original install. The separate post-completion retry tests idempotence. It is not a required migration step.

The private service stack restarted between attempts one and two. The [intermediate SQL snapshot](values-mid-3098341a.json) had 5,120 mappings with 3,121 unsubmitted identities. At completion [independent stored-value inspection](values-maximum-3098341a.json) found **8,241 distinct active paths, document IDs, chunk IDs and mapping IDs**. All expected events and typed identities matched, with zero missing, duplicate, out-of-scope or wrong-content rows. There were **52 distinct projected summaries, 52 blob IDs and 52 distinct stored float32 vectors**. One accepted projection served 8,190 events. The other 51 values each served one source. The private SQL observer compared every local checkpoint to its stored vector, checked 512 finite nonzero dimensions against the server's first 512 coordinates, verified 256 trailing zeros and measured minimum cosine 0.9999999748645542. It hashed the packed float32 values independently of the mapping IDs. The observed data exercises maximal distinct provenance with deliberately repeated projected text. It does not prove throughput for 8,241 different prose embeddings.

[Full raw run](maximum-3098341a.json) passed. The receipt had 8,249 parts and 535,905 bytes, five file markers, 8,241 active IDs and one separate verified witness. Full status and verify returned 0 before and after rejection of the 8,194th event. Unique pending, failed and abandoned queries identified events near the beginning, middle and end of the ledger with `selected_verified=true`. The 8,190 accepted events correctly produced `ambiguous` with no selected hit. A further install returned `unchanged` with zero writes, an identical target and the same ordered mapping hash `d5759c5351dcd85a2b9313fa04218b10987e29369e2ccdc23d36f334f9a07d0c`. Offline rollback restored the exact historical installation and all 3,530,240 ledger bytes, SHA-256 `8c12d00c11f7d73affde2462605601cd920b0992016175d5c9cb5bfa0ddbf307`.

The 17 publishing commands consumed 1,091.47 seconds combined. The complete exercise took 1,454.43 seconds including startup, setup, restart, confirmation, rollback and checks. The maximum foreground command RSS from `/usr/bin/time -l` was 104,136,704 bytes. These figures exclude aggregate service RSS. Private PostgreSQL reported 48,389,143 database bytes immediately after the last publishing call. The test started with 53,364,785,152 available bytes, checked at least 4 GiB before calibration-gated scaling and 2 GiB before each installer call, and used a 480-second per-command timeout plus a 5,400-second overall command budget. These are safety bounds and one concurrent-host observation. No throughput claim is made.

A user-visible ambiguity remains. The same exit 2 text for the record and byte append refusals says coverage cannot be confirmed, although the native writer refused before changing anything and full status and verify still succeeded. It does not distinguish which cap would be crossed. The guide should distinguish a rejected proposed write from an already oversized external file and advise checking status before assuming a previously sound index is incomplete.

## Reproduction

macOS arm64, Python 3.12 with the historical dependencies, system Git and sandbox-exec, the offline English embedding asset and the hashed private dependencies above are required. Use the existing QA tree at repository root and a read-only historical object source containing both pins. Use separate output paths. The script creates a new results directory under /private/tmp and removes its own extracted kit on exit. The 3098341a controls require no external acquisition.

```sh
export QA_MIGRATION_HISTORY="$PWD"
N=blood/qa_migration/next
python3 -IB "$N/check.py"
(cd "$N" && shasum -a 256 -c limits-baseline.sha256)
python3 -IB "$N/capacity_check.py"
sh "$N/reproduce-3098341a.sh" --controls
# For one authorized full run, use this instead of --controls
sh "$N/reproduce-3098341a.sh" --include-maximum
```

The first three commands check saved evidence. The reproduction wrapper composes the following commands from the run. The original rollout ran pilot and sample first, retained their first results, checked the updated calibration receipts, then ran maximum before the added scheduling and final-append controls. The repeatable driver uses the final bounded wait and explicit archive validation. The earlier failures remain preserved.

```sh
Q=blood/qa_migration
N="$Q/next"
B=/private/tmp/cbnb.Dm4ClOLZ
T="$N/pins-3098341a.json"
F=/private/tmp/cbuninstall.SgDvDvmf/frozen
python3 -IB "$N/limits.py" /private/tmp/cbrecovery.jztygdql/corrected/frozen/toolkit "$B" "$Q/provenance-4ccf502d.json"
python3 -IB "$N/extract.py" "$F" "$B" "$T"
# K is toolkit under the new private path printed to stderr
K="$X/toolkit"
python3 -IB "$N/limits.py" "$K" "$B" "$T"
for trial in pilot sample tail bytes; do python3 -IB "$N/publication.py" "$K" "$B" "$T" "$trial"; done
df -h /private/tmp
python3 -IB "$N/publication.py" "$K" "$B" "$T" maximum "$N/pilot-archive-3098341a.json" "$N/sample-archive-3098341a.json"
for trial in unattended edge-main-lf edge-main-tail edge-v9-lf edge-v9-tail; do python3 -IB "$N/publication.py" "$K" "$B" "$T" "$trial"; done
```

The foreground maximum run had already begun when stored-value counts were requested. The additional read-only observer was invoked as `python3 -IB "$N/values.py" /private/tmp/qamig-0jk0osc4 /private/tmp/cbnb.mYcG6JEC "$B"` on that run's own paths during publication and again once its 8,249-part receipt appeared. Those paths were disposed of. A repeat uses the same inspection inside the runner against its newly created isolated database. The runner only passes checksums, aggregate counts and outcomes to saved reports.

### Uninterrupted 513 control

[The healthy v9 control](unattended-3098341a.json) used 513 distinct ledger events, no typed rows and no restart, second Conductor command or mutation during the first observation period. The first install returned 3 after 12.665 seconds, with 512 eligible sources confirmed out of 513, one deferred, one pending and zero failed. At 0.088, 10.102, 30.103 and 60.093 seconds after the first batch checks, the independent observer saw 512 active mappings, 512 local checkpoints, two distinct vector values, one missing identity, no receipt, an idle queue and the old Python link. The target was unchanged throughout the observation window. **One further foreground install** was required. It returned 0 after 3.424 seconds with one new document and vector. Status and verify passed with 513.

After a single native append, with no other Conductor command, the first observer read at 0.079 seconds showed 513 and the next at 5.087 seconds showed 514. The 15- and 30-second reads confirmed the additional mapping persisted. There were three distinct vector values for 514 mappings, zero missing identities, healthy verification after a real restart and exact offline rollback. This separates automatic detached maintenance after installation from initial manual resumptions. It does not measure an exact transition timestamp between observations.


### Paired final writes and result accounting

[Main LF](edge-main-lf-3098341a.json), [main tail](edge-main-tail-3098341a.json), [v9 LF](edge-v9-lf-3098341a.json) and [v9 tail](edge-v9-tail-3098341a.json) all passed. Each started at 8,192 nonblank records, including 8,189 repetitions and five additional blank physical lines containing LF, space, tab, CR or a combination. Three distinct eligible events became four when the native writer inserted the correct separator where needed and committed record 8,193. Status, verification and exact server mappings survived restart. The writer refused record 8,194. The complete latest ledger survived offline rollback.

3098341a had **52/52** expected offline pairs and **10/10** completed service scenarios, zero blocked. Counting the two earlier unsuccessful calibration attempts separately gives 10 passed, 2 failed, 0 blocked at the service-attempt level. Both attempts' downstream gaps were subsequently exercised. This does not change any of the old 58-case or paired scores. All private services and temporary fixtures from these tests were stopped or removed. The original frozen archive and checksum list matched their original digests again after the run.

The available QA scope excluded host session history, so no workstation memory search or real user data was used. No local Harness CLI or Harness markers were present.
