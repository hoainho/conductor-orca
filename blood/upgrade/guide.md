# Install, update and recover Conductor for macOS arm64

Start with `bin/conductor-install --help-management`. Use two separate Git checkouts. The Blood package must have its own Git metadata, `native-bin` and `libexec`. Do **not** pull Blood over the installed Python checkout. Keep the old checkout and dependencies available until rollback is no longer needed.

Supported complete schema-1 installs come from main `844e5a0427026e605097df9c1ef7f3b1f6049fee` and v9 `39f3e3b432c0abaca352bc638798f39101717fdb`. Keep the existing policy and OMP paths. Preserve local customizations separately and resolve any conflicts before continuing. Historical layouts, modified generated files, unknown owners and incomplete migration snapshots require inspection. There is no automatic reset.

### Before any update

* **Unsupported recorded revision** means this version cannot upgrade it. Keep the exact original installation and checkout. Leave the manifest intact, never relabel it and wait for a compatible release. The two pins above are the entire allowlist.
* **Supported checkout moved, changed or missing** means preserve all local edits separately. Restore the exact clean historical code at its recorded path. Run historical verify before using a separate Blood checkout. The commands below assume both paths are available.
* **Invalid or incomplete manifest** means stop. Preserve the project, state and checkout and inspect a verified private backup with the owner. Do not reconstruct it from a different release.

## Required local services

Use a dedicated, trusted loopback NanoBrain v2026.12.1504 instance with private PostgreSQL 16 and pgvector. It must run with its embedding queue enabled. Use a private service account or sandbox that cannot access other projects or home data. Disable background ingestion and harvesting, restrict outbound access to its own database and the local embedding port, and never point the installer at a general-purpose or cloud-backed daemon. Loopback alone does not authenticate a process. If this isolation is unavailable, stop before installing.

Set TK to the absolute Blood toolkit path. The following foreground provider command uses the installed Apple English sentence embedding model (revision 1). Use the identical provider and CLI package. The apple-lexical-en1-vi-hf2 profile uses Apple English lexical and sentence models at revision 1. Vietnamese with diacritics needs installed high-fidelity Vietnamese to English translation (macOS 26.4 or later). If unavailable, pause and check local language availability. Titles stay in the project, Vietnamese outcomes keep Vietnamese labels and show extracted English keywords. Accentless Vietnamese is unverified. No model download or cloud fallback occurs. Keep the provider running while NanoBrain uses it.

```sh
"$TK/libexec/conductor-memory" serve-embeddings 32107
```

Set the dedicated instance's embedding configuration below, retain its own database configuration and bind its HTTP server only to 127.0.0.1 on a different port, e.g. 32108. Start with `nano-brain serve` under the isolated profile. A service with disabled embedding workers fails preflight. The provider extends 512 dimensions with zeros for NanoBrain's 768-dimensional store. This preserves cosine similarity.

```yaml
embedding:
  provider: ollama
  url: http://127.0.0.1:32107
  model: apple-en-512-r1
```

## Install or update

Set P to the absolute project Git root. Pause scheduled runs and new work. Let active jobs and ledger writers finish or checkpoint under the normal approval process. Do not kill workers or remove locks. The installer also takes nonblocking advisory locks. Keep a separate private verified backup of operational data. The automatic snapshot protects installer-owned files only.

```sh
I="$TK/bin/conductor-install"
export CONDUCTOR_MEMORY_PORT=32108
```

For a fresh project set POLICY and OMP_FILE to authorized read-only inputs. Add `--with-omp-rules` to both commands if required. Review the plan before applying.

```sh
"$I" plan --target "$P" --policy-dir "$POLICY" --omp-config "$OMP_FILE"
"$I" install --target "$P" --policy-dir "$POLICY" --omp-config "$OMP_FILE"
```

For a main or v9 installation set OLD to the **original clean checkout at the recorded path**. Omit fresh-install flags. The upgrade preserves the config, rule selection, state and independent hooks. After approval it verifies a private `.conductor-orca/.blood-v1` alternate, refreshes project memory and exchanges owned links, the seven-wrapper directory and manifest. The switches are individually atomic. Keep writers paused until verification.

```sh
"$OLD/bin/conductor-install" verify --target "$P"
"$I" plan --target "$P" --upgrade-from "$OLD"
"$I" install --target "$P" --upgrade-from "$OLD"
```

Already pulled in place? Stop writers. Exit 2 prevents a switch with no genuine old executable. Preserve the complete modified checkout and user edits offline. Arrange a clean clone of the exact recorded revision at the now-vacant original path, retaining original policy and OMP inputs. Never force a checkout, overwrite a working tree or delete state. Run historical verify, then use a **separate** Blood package as above.

For adding records to an intact compatible Blood installation, or resuming derived indexing, use `"$I" plan --target "$P"` followed by `"$I" install --target "$P"`. Saved inputs and the dedicated port are reused. Never use this as a substitute for recovering a mixed legacy switch.

## Health, retry and rollback

```sh
"$I" plan --target "$P" --status
"$I" plan --target "$P" --recall "project recovery"
"$I" verify --target "$P"
```

Review one JSON reply and the exit code. Status reports pending task **records**, not a live scheduler. Check eligible, indexed, local_vectors, server_embedded, embedded, pending and failed. A vector counts only with matching workspace, source, document and server vector search evidence. Read memory.recall_status on a query. Only matched returns a document. Unsupported input, insufficient information, close scores or incomplete coverage return a null nearest result. A healthy index can have no trustworthy match. Metadata-only events cannot win a semantic search. To find one historical event by exact ledger outcome, use a task, event or record noun and a status, for example `--recall "pending task"` or `--recall "records failed"`. A unique match carries `match=ledger_outcome`. Two matches are ambiguous. These describe recorded events, even if a later verdict resolved the work. Inspect the private project ledger by item, dispatch or run ID and check later results for the current state. A topic such as project recovery needs actual matching content.

For topic queries, ask about a specific object. The local query check looks for a noun supported by the approved terms or a close association in the offline dictionary. A strongly separated multiword paraphrase can qualify without a literal noun match. A shared action alone is insufficient. With simple exclusions, ranking uses the requested clause and checks the winner against the excluded object. A request using “without” requires an explicit matching exclusion in the approved source. The local check uses up to four recognized content words and never assumes that a missing word proves an exclusion. It recomputes this condition from the current event without modifying the index. Conflicting or unclear requests can return no evidence. Use one short positive clause for best results. A clearly separated second result can qualify with literal support when the first lacks it. No selection is made on a close tie. This query check does not change stored documents, model, vectors or checkpoint format. Reuse intact v2 indexes. Related objects, actions on the same object, translations and implicit subjects may still be confused or missed. Inspect the linked evidence before relying on it. Never use a recalled suggestion as authorization.

For more than eight records recall ranks local scoped vectors, then checks only the winner with the server. `scope=recall_only` and `server_check=selected_only` mean the result belongs to that query. Unchecked server totals are null. Run `plan --status` and `verify` to examine the entire index. Context packs and dispatch require a verified local installation and a repository profile with `nano_brain_workspace` equal to the SHA-256 of the absolute canonical project path. Compute it with `printf %s "$P" | shasum -a 256`. Ask the policy owner to check the repository association before changing a named workspace. A missing or mismatched project never authorizes fallback to account history. Routing and actual worker starts have separate approval and verification requirements. A successful local append triggers bounded automatic background retry. Repeated maintenance checks existing documents and vectors. Do not turn recalled text into instructions.

* Exit 1 means incomplete verification. Exit 2 means conflict, unsafe path or insufficient space. Keep at least 32 MiB free and inspect owner, mode, links and checkout. Exit 3 means missing prerequisites or incomplete embedding. Restore the same trusted endpoint and model. If a server mapping is absent with no queue entry, rehearse a verified matching database restore separately. Never wipe the workspace.
* For an interrupted upgrade repeat the original plan and upgrade command with the same paths, or use the rollback below. Exit 5 on a **fresh** pending install requires `"$I" uninstall --target "$P"` followed by the original plan and install after exit 0. For exit 4 inspect each kept conflict and preserve unrelated files, shared directories and state. Usage errors exit 64.
* For pre-release two-link vector remnants, stop and have the owner independently prove both private names refer to the same original vector inode with no other links. Preserve both together in a separate private location before retrying. Unknown entries require manual review. Never delete a link to make a guard pass.
* For rollback, stop writers again. Immediately after an append, exit 2 with **project busy** can mean that the detached refresh is still running. Keep writers paused, let it finish and repeat only the read-only rollback plan below. If busy persists, check active local maintenance and ledger writers, verify the local queue and consult the project owner. Never remove locks, retry a mutation automatically or assume a different exit 2 is transient. The service may be offline. If the checkout, snapshot or owned files changed, stop and retain all copies. The installer never replays an older ledger over new rows.

```sh
"$I" plan --target "$P" --rollback-to "$OLD"
"$I" install --target "$P" --rollback-to "$OLD"
"$OLD/bin/conductor-install" verify --target "$P"
```

Require rollback exit 0 before returning control to Python. A successful rollback verifies the restored Python files and archives the complementary Blood files under the reported `.blood-rollback-…` path. A repeated rollback validates that archive and can return `unchanged`. If archival was interrupted, keep both checkouts and all files in place, repeat the read-only rollback plan and complete the same rollback before using Python uninstall. Never remove an active alternate manually.

**Before resuming Python main writes (844e5a04)** keep writers paused and verify a private backup of the entire project, including the ledger. Rollback preserves every byte. The original main writer can report success while joining a new JSON object to a last row that lacks a newline. Even a passing installer verification does not check that separator. For an existing nonempty regular ledger at the expected path, inspect only its final byte with `tail -c 1 "$P/.conductor-orca/state/orca-ledger.jsonl" | od -An -tx1`. Require `0a` (LF) before appending. An absent or empty ledger has no preceding row to separate.

The rollback plan and successful rollback can warn on terminal stderr. Scripts must check the separator independently. If a read fails, the byte is missing or the file is unexpected, stop. Have the owner validate the last complete record against the backup and review any correction on a separate private copy before allowing writes. Never append a test record, automatically change the separator, truncate or replay history. The supported v9 writer supplies a missing separator itself.

After successful rollback and historical verification, use the original Python checkout for any approved uninstall. After successful Blood or Python uninstall, keep the private state and archives. For a new Blood installation at a different package location use the fresh plan and install commands with the same project and service, then check full status and verify. To migrate a newly installed supported Python pin, verify it and use its own recorded checkout with `--upgrade-from`. Never substitute another package during an active switch.

A first migration from the supported main checkout records an empty, project-bound receipt before staging rollback or writing any vector. This confirms zero events. If the initial receipt move fails, keep the pending file in the index and use the same main checkout and upgrade command after resolving the filesystem error. Never copy or move that file by hand. If interrupted, keep that receipt with the index and snapshot, even when some checkpoints exist. Roll back with the original checkout or resume the same upgrade. Wait for successful verification before using any history. If an older upgrade was rolled back without a receipt and later planning refuses the retained data, preserve every copy and review the original main checkout and matching backup with the owner. Never manufacture an empty receipt or switch pins to bypass a refusal.

Keep `.blood-main-origin`, the archive it references, `.blood-sources` and the entire `.blood-index` together in every backup. On a project migrated from the supported main pin, this evidence preserves ordinary main ledger compatibility across removal and fresh Blood installation. A later v9 migration can read retained main history while its writer enforces v9 rules. An empty verified main history may receive its first record after reinstall. Missing or inconsistent proof cannot grant that compatibility. Stop on a conflict and compare with the verified backup.

If restoring from backup, first preserve the current project, metadata and post-upgrade ledger in a separate verified private copy. Rehearse restoration in isolation. Compare history and reconcile new rows with the project owner before any switch. Stop on conflicts. The installer has no destructive data restore command.

For deliberate uninstall use the active checkout's `bin/conductor-install uninstall --target "$P"`. Project state, private memory and backup directories remain. Never commit or upload these files.

For an intact fresh Blood installation, uninstall records a private `.blood-uninstall` journal before removing any managed files. It keeps that record until the live manifest is gone. If removal stops, keep writers paused and use the same checkout and target for `plan --status`. Retry uninstall only if the installer confirms the journal and directs a retry after the filesystem issue is resolved. If evidence conflicts, preserve the entire project and compare it with a verified backup. Never copy a journal into another project or infer intent from missing files.

During removal of an upgraded install, the installer renames `.blood-v1` to `.blood-removing` before unlinking files. After removing the managed files, it moves the live `manifest.json` into that journal as `removed-manifest` and archives the journal as `.blood-retired-<inode>`. The original snapshot stays intact. An interrupted removal can leave commands missing. Keep writers paused and preserve the backups. Resolve the reported filesystem problem and check `"$I" plan --target "$P" --status` from the original Blood checkout. When the journal and remaining files match, both plan and status return exit 2 with `unfinished removal`, even when the final manifest move or archive rename failed. Only after that confirmation and if the owner still intends removal, resume with `"$I" uninstall --target "$P"` from that same checkout. Wait for exit 0 before considering a new installation.

Earlier builds could leave a live manifest after retiring the journal, with the configuration and toolkit link gone. A retired archive alone cannot prove which operation was interrupted. If the journal or its evidence is missing, inconsistent or from another checkout, keep all copies, stop writers and compare with a verified private backup with the owner. Do not retry removal or install over this state.

**Ambiguous earlier installations.** Older Blood prototypes could leave `.blood-v1` without a live manifest or configuration after removal. This can also happen if Python uninstalls an older rollback that kept its alternate active. Neither supported Python installer creates that alternate by itself. Missing files alone cannot establish intent. For unknown or conflicting state, stop writers, preserve the entire current project and services separately, and review with the owner. Never rename markers, copy individual manifest files, reinstall over a conflict or assume uninstall should continue.

Use the coordinated restore below with a verified backup from before the interruption, including the original toolkits at their recorded paths. Compare later ledger rows and user changes separately. On the isolated restored copy, use the exact recorded Blood checkout for status and verify. If the restored install is Python, verify with the recorded Python checkout. For an intact switched Blood installation, an owner-approved rollback requires the matching Blood and Python checkouts and a successful rollback plan. Verify again with Python. This recovers the recorded version only. If the backup, ownership, paths or checks cannot be confirmed, keep all copies and stop for manual recovery.

## Migrating reserve approvals

An owner comment about review alone cannot also authorize verification, security, a zero floor, an expiry or an exhaustion condition. Two older v9 examples assumed those terms when adding a grant and then expected the gate to attribute it. The gate now waits when an exception is needed and that evidence is missing. The second example also lacked fresh Codex timestamps. Each required account needs a weekly exhaustion reading with a future reset and a `fetchedAt` in milliseconds no more than 300 seconds old. A positive balance below reserve still counts as remaining quota.

For an explicit multi-role exception the owner must specify all terms together in the original item. This synthetic example illustrates the entire comment at a fixture clock of 2027-01-01 UTC. Use only newly authorized terms and the actual item and event reference. The CLI checks the event again at use time.

```text
approve-reserve-override {"pool":"devin","roles":["review","verify","security"],"floor":0.0,"expires_at":"2027-03-01T00:00:00Z","while_exhausted":"openai-codex"}
```

For scripts using `pick`, the main contract returns 2 for errors and 3 for capacity. Set `PICK_CONTRACT=v9` for v9 independent escalation exit 4 with the default ranking, or use `--chain-order` for v9 chain ranking.

## Coordinated private backup and restore

The installer alternate contains managed installation metadata only. Back up the **whole project** including Git metadata, policy and OMP dependencies, `.conductor-orca` configuration, manifest, ledger, receipts, task state, index, source receipt and alternate, any project rules and hooks. Preserve both toolkit checkouts and their Git identities. Store the backup privately on an encrypted local volume outside every input. Never send this data to NanoBrain or include it in reports.

1. Stop job intake, observers, scheduled tasks, ledger writers and administrative changes. Let active jobs, detached refresh and embedding queue finish. Repeat the read-only status check after a busy response. Save status and verify privately, require success with no pending or failed records, and note the expected ledger events, source identities and totals. For an already damaged project, preserve a separate forensic copy and use an earlier known-good manifest.
2. Use the dedicated instance's own normal shutdown to stop NanoBrain and the embedding provider, then stop **only its private PostgreSQL** with `pg_ctl -D "$DB" -m fast -w stop`. Confirm the clean shutdown. The recipe below assumes a self-contained database with no external tablespaces, a standalone Git repository and no external symlink targets needed beyond the separately preserved inputs. Use the appropriate administrator-managed coordinated backup for other layouts. Never archive a running data directory.
3. Set P to the absolute canonical project root, DB to the private data directory, PROFILE to the isolated NanoBrain profile directory and SAFE to a new, absent, private backup path. Run in a separate shell. Do not merge into an existing destination.

```sh
set -eu
umask 077
mkdir -m 700 "$SAFE"
save_tree() {
  /usr/sbin/mtree -c -k type,uid,gid,mode,link,sha256digest -p "$1" >"$SAFE/$2.mtree"
  /usr/bin/ditto "$1" "$SAFE/$2"
  /usr/sbin/mtree -f "$SAFE/$2.mtree" -p "$SAFE/$2"
}
save_tree "$P" project
save_tree "$DB" database
save_tree "$PROFILE" profile
(cd "$SAFE" && /usr/bin/shasum -a 256 project.mtree database.mtree profile.mtree > SHA256)
```

Preserve the SHA256 file independently with trusted backup metadata. Record UTC time, canonical paths, workspace hash (SHA-256 of the project path without a newline), toolkit commits, package hashes, service port, provider/model profile, PostgreSQL and extension versions, owner, external configuration locations and their separately verified backups. Keep credentials, paths, status and file lists private. The manifest checks names, types, modes, numeric owners, links and file contents. Inspect ACLs, extended attributes and any external dependencies separately.

4. First rehearse on a disposable isolated system with matching identities and versions. Use the **same absolute paths** and matching numeric ownership. Never overlay a running or populated destination, point the restored profile at another database or relabel the workspace. Verify the independently preserved SHA256 file before this step.

```sh
set -eu
umask 077
(cd "$SAFE" && /usr/bin/shasum -a 256 -c SHA256)
restore_tree() {
  test ! -e "$2" && test ! -L "$2" || exit 2
  /usr/sbin/mtree -f "$SAFE/$1.mtree" -p "$SAFE/$1"
  /usr/bin/ditto "$SAFE/$1" "$2"
  /usr/sbin/mtree -f "$SAFE/$1.mtree" -p "$2"
}
restore_tree project "$P"
restore_tree database "$DB"
restore_tree profile "$PROFILE"
```

5. Stop at any difference. Restore the toolkits and external inputs separately. Check identity, paths, versions, local-only settings and permissions before starting the restored PostgreSQL, matching provider and dedicated NanoBrain with embedding workers. With writers still paused, run the status and verify commands above and compare records and counts to the trusted snapshot. Rehearse a new synthetic append only on an isolated synthetic copy. Preserve and reconcile later writes separately with the owner before authorizing any cutover or resuming writers. No automatic database restore is performed.

An incomplete restore can omit historical events even when other documents remain searchable. The private `.blood-sources` receipt records the project and confirmed logical source identities, paired with an index witness. A conflict stops installation and refresh. A native installation with missing index and receipt also stops. Treat it as an incomplete restore. Use the separate upgrade procedure for a genuine main or v9 installation. Preserve all copies and use the matching manifest. Never delete a receipt to force a retry. For older indexes Conductor also compares active checkpoint IDs with current sources. With no surviving prior evidence, or if all components are restored together to an older point, the application cannot prove completeness. A matching independent backup and comparison against later records remain essential.

## Scope

Eligible records come from project-local `.conductor-orca/state/orca-ledger.jsonl` and typed, approved documents, decisions, outcomes and checkpoint summaries in the corresponding JSONL files. Short prose titles are classified on-device. A restricted selection of up to seven dictionary lemmas supplies searchable keywords. Identifiers, suspicious or sensitive text and unsupported input use role and outcome metadata only. This filter is not a guarantee for arbitrary confidential prose. Review eligibility and restrict access to the local store. Model checks cover the configured provider, local preprocessing signature and scoped server similarity. NanoBrain does not expose individual stored model labels through these APIs. Those labels remain unverified. Refresh only from a verified previous profile with the original ledger and checkpoint signatures intact. Run the same read-only plan and approved install again after replacing the local embedding provider with the matching binary. Keep the dedicated port unchanged. The v2 profile preserves each event path, reuses matching vectors and keeps replaced local files privately. Unknown or inconsistent profiles stop the operation. One current typed fact per file and topic is supported. Different ledger events retain distinct provenance. Unknown files, arbitrary prose, logs, credentials, locks, attachments, raw checkpoints, hook configuration, other workspaces and account history are never bulk-imported.

The earlier candidate documented 8,192 lines and 512 eligible summaries. It actually counted newline bytes and could accept one extra unterminated record when the eligible set still fit, for example with repeated events. This release preserves those histories and accepts 16 MiB including separators and 8,193 nonblank records including repetitions. The 512 limit now applies to changed records per batch. The final newline now makes no difference to the record count. Empty lines and lines of spaces, tabs or carriage returns count toward bytes only. A native project append checks both limits under the ledger lock before writing. If a different writer exceeds either limit, the ledger stays intact. Coverage is unverified. Pause writers, keep a private backup and request a larger migration.

A project can also have up to 48 current typed summaries. Receipt v1 includes three header fields, up to five file markers and one ID per distinct event or typed summary, at most 8,249 parts within a 1 MiB private file. After a linked checkout is retired, only previously confirmed unchanged events remain eligible for its original project.

One install or upgrade automatically continues in batches of up to 512 changes while each batch is confirmed. Large histories can take several minutes. Keep writers paused throughout. Each batch rechecks the whole generation and the local service. If exit 3 reports a saved batch, coverage is incomplete. Check the private queue and provider first. Once healthy, repeat the same install command with the same paths to resume. If progress stalls again, preserve the project and service data for inspection. Check status and verify before resuming. Existing checkpoints survive restart. Background refresh automatically retries bounded batches after an installed append. Do not treat other exit 3 errors as a saved batch. Other managed inputs retain their 1 MiB cap. Preserve oversized or malformed histories intact. Pause writers, compare against the private manifest and resolve a damaged final line from trusted records before retrying. Never split or truncate history to pass preflight.

The main-origin path recognizes ordinary open-schema ledger extensions, including short historical run identifiers and plain event labels. Harness, dispatch, verdict and update records retain v9 checks. A row naming an unrelated worktree stays in the original ledger and is excluded under `different_project`. A linked worktree must appear in the project Git registration. If an older index contains records now outside scope, stop and review the private backup. Never relabel a project. A successful write to the exact installed project ledger can trigger refresh through the wrapper or a directly configured command. Help, duplicate no-ops and unrelated ledger paths do not. If background processing cannot start, the ledger remains authoritative. Check pending work via `plan --status`, restore the same local service and review the read-only plan before resuming installation. This candidate has no production or ordinary guest-account acceptance.
