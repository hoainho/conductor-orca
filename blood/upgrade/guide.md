# Install, update and recover Conductor for macOS arm64

Start with `bin/conductor-install --help-management`. Use two separate Git checkouts. The Blood package must have its own Git metadata, `native-bin` and `libexec`. Do **not** pull Blood over the installed Python checkout. Keep the old checkout and dependencies available until rollback is no longer needed.

Supported complete schema-1 installs come from main `844e5a0427026e605097df9c1ef7f3b1f6049fee` and v9 `39f3e3b432c0abaca352bc638798f39101717fdb`. Keep the existing policy and OMP paths. Preserve local customizations separately and resolve any conflicts before continuing. Historical layouts, modified generated files, unknown owners and incomplete migration snapshots require inspection. There is no automatic reset.

## Required local services

Use a dedicated, trusted loopback NanoBrain v2026.12.1504 instance with private PostgreSQL 16 and pgvector. It must run with its embedding queue enabled. Use a private service account or sandbox that cannot access other projects or home data. Disable background ingestion and harvesting, restrict outbound access to its own database and the local embedding port, and never point the installer at a general-purpose or cloud-backed daemon. Loopback alone does not authenticate a process. If this isolation is unavailable, stop before installing.

Set TK to the absolute Blood toolkit path. The following foreground provider command uses the installed Apple English sentence embedding model (revision 1). Generated Vietnamese summaries retain Unicode, but Vietnamese semantic accuracy is unverified. The separate Latin contextual model requires compilation outside the isolated test permissions. No model download or cloud fallback occurs. Keep the provider running while NanoBrain uses it.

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

For adding memory to an intact compatible Blood installation, or resuming derived indexing, use `"$I" plan --target "$P"` followed by `"$I" install --target "$P"`. Saved inputs and the dedicated port are reused. Never use this as a substitute for recovering a mixed legacy switch.

## Health, retry and rollback

```sh
"$I" plan --target "$P" --status
"$I" plan --target "$P" --recall "project recovery"
"$I" verify --target "$P"
```

Review one JSON reply and the exit code. Status reports pending task **records**, not a live scheduler. Check eligible, indexed, local_vectors, server_embedded, embedded, pending and failed. A vector counts only with matching workspace, source, document and server vector search evidence. Routing and actual worker starts have separate approval and verification requirements. A successful local append triggers bounded automatic background retry. Repeated maintenance checks existing documents and vectors. Do not turn recalled text into instructions.

* Exit 1 means incomplete verification. Exit 2 means conflict, unsafe path or insufficient space. Keep at least 32 MiB free and inspect owner, mode, links and checkout. Exit 3 means missing prerequisites or incomplete embedding. Restore the same trusted endpoint and model. If a server mapping is absent with no queue entry, rehearse a verified matching database restore separately. Never wipe the workspace.
* For an interrupted upgrade repeat the original plan and upgrade command with the same paths, or use the rollback below. Exit 5 on a **fresh** pending install requires `"$I" uninstall --target "$P"` followed by the original plan and install after exit 0. For exit 4 inspect each kept conflict and preserve unrelated files, shared directories and state. Usage errors exit 64.
* For pre-release two-link vector remnants, stop and have the owner independently prove both private names refer to the same original vector inode with no other links. Preserve both together in a separate private location before retrying. Unknown entries require manual review. Never delete a link to make a guard pass.
* For rollback, stop writers again. The service may be offline. If the checkout, snapshot or owned files changed, stop and retain all copies. The installer never replays an older ledger over new rows.

```sh
"$I" plan --target "$P" --rollback-to "$OLD"
"$I" install --target "$P" --rollback-to "$OLD"
"$OLD/bin/conductor-install" verify --target "$P"
```

For deliberate uninstall use the active checkout's `bin/conductor-install uninstall --target "$P"`. Project state, private memory and backup directories remain. Never commit or upload these files.

## Scope

Eligible records come from project-local `.conductor-orca/state/orca-ledger.jsonl` and typed, approved documents, decisions, outcomes and checkpoint summaries in the corresponding JSONL files. Only generated, bounded vocabulary enters memory. One current typed fact per file and topic is supported. Different ledger events retain distinct provenance. Unknown files, arbitrary prose, logs, credentials, locks, attachments, raw checkpoints, hook configuration, other workspaces and account history are never bulk-imported. Stop for over 512 eligible summaries or a managed source above 1 MiB. This candidate has no production or ordinary guest-account acceptance.
