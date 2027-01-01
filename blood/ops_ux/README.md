# Checking and recovering a Blood installation

Retested on macOS with [candidate `cb97470a`](EVIDENCE-cb97470a.md). [Earlier results](EVIDENCE.md) cover `3da4e6d0` and `88cfe19d`. Use the **separate Blood toolkit checkout** for management. Set `TK` to its absolute path, `P` to the project Git root and `OLD` to the original clean legacy checkout at its recorded absolute path. Keep both checkouts available. Stop project writers before changes. Review each plan and obtain approval for its exact scope before applying it.

## First setup

Read `$TK/docs/blood-upgrade.md` for the private service configuration. Standard `--help` omits the management flags. Use a dedicated loopback NanoBrain v2026.12.1504 service with private PostgreSQL 16, pgvector, an enabled embedding queue and the local Apple English 512-dimensional provider running. Serve-only mode cannot complete this setup. Set `PORT` to the NanoBrain port, distinct from the provider port. Export it for both the first plan and install. Subsequent checks reuse the saved port.

```sh
I="$TK/bin/conductor-install"
"$I" --help-management
export CONDUCTOR_MEMORY_PORT="$PORT"
```

**Fresh project.** Set `POLICY` and `OMP_FILE` to the approved read-only inputs. For rehearsal use the toolkit fixtures `tests/fixtures/policy` and `tests/fixtures/omp.yml`.

```sh
"$I" plan    --target "$P" --policy-dir "$POLICY" --omp-config "$OMP_FILE"
# After approval
"$I" install --target "$P" --policy-dir "$POLICY" --omp-config "$OMP_FILE"
"$I" verify  --target "$P"
```

**Existing legacy project.** The tested pins are main `844e5a0` and v9 `39f3e3b`. Verify with the old installer first. Upgrade reuses configuration, rule choices and project state. Omit fresh-install flags.

```sh
"$OLD/bin/conductor-install" verify --target "$P"
"$I" plan    --target "$P" --upgrade-from "$OLD"
# After approval
"$I" install --target "$P" --upgrade-from "$OLD"
"$I" verify  --target "$P"
```

**Already replaced the original checkout in place?** Stop. This build refuses same-path migration with exit 2. Preserve the replacement separately and restore the pristine historical revision at its recorded path, including its original commands. Run the historical verification above before continuing. A previous build could say `rolled_back` while wrappers still launched Blood. Keep writers stopped until the restored historical installer verifies successfully.

## Everyday checks

```sh
"$I" plan --target "$P" --status
"$I" plan --target "$P" --recall "How should storage work"
"$I" verify --target "$P"
```

Use a nonsensitive query. Recall can return one untrusted summary and its source. It never grants permission. Status and recall return one JSON object on stdout. Scripts should inspect the exit code, `verdict` and `memory` fields. The terminal shows the same JSON with `progress`, `diagnosis`, `next` and `rollback`. A passing check leaves routing and dispatch unproven.

| Reading | Meaning and next step |
|---|---|
| `ready` (0) | Run verify. Zero eligible summaries means there was nothing to embed. |
| `attention` (1) | Inspect verify checks. `indexed` counts confirmed documents and `local_vectors` counts local checkpoints. `server_embedded` requires matching server vector search evidence. `embedded` counts matches on both sides. A null server count means unverified. |
| `pending > 0` | Check the queue and repeat status. Pending work can coexist with `failed = 0`. If the service recovers and only memory remains incomplete, review the original plan before retrying the approved install. Check memory even if the file verdict is `unchanged`. |
| Refusal (2) or prerequisite missing (3) | Preserve the project. Resolve the reported conflict or restore the dedicated service and provider. Check status and the original plan before retrying. An install can return 3 with pending vectors. |
| Usage (64) | Read stderr and use `--help-management`. A standalone `status` verb is unsupported. |

## Interruption, rollback and removal

- **Fresh install interrupted (5).** Record the error and use uninstall below. Resolve any retained conflicts and wait for uninstall to exit 0. Repeat the original plan, review it, then run the approved install and verify. A pending manifest can refuse an in-place retry.
- **Upgrade interrupted.** Keep writers stopped. Recheck the same upgrade plan with both checkouts intact. After review, repeat the approved upgrade or plan rollback. A snapshot directory alone cannot prove that rollback will succeed.
- **Rollback.** Only a prior migration with a valid snapshot can use these commands. Verify from the historical checkout before resuming work.

```sh
"$I" plan    --target "$P" --rollback-to "$OLD"
# After rollback approval
"$I" install --target "$P" --rollback-to "$OLD"
"$OLD/bin/conductor-install" verify --target "$P"
```

For approved removal of an active Blood install, run `"$I" uninstall --target "$P"`. After verified rollback, use `"$OLD/bin/conductor-install" uninstall --target "$P"`. Exit 4 requires reviewing `kept[].reason`. Back up the individual conflicting file or link before resolving it and retrying. Never delete listed directories, user data, state, snapshots or indexes. Rollback and uninstall do not purge stored summaries or undo subsequent project writes.

## What changes for a legacy user

Both historical installers and Blood took three commands for a fresh plan, install and verify. Blood adds the dedicated service prerequisite and a one-time port setting. A safe migration takes the historical verification plus three Blood commands. Legacy checkout replacement called for uninstall before replacement. Neither historical installer supported `plan --status` (64). All tested flows required zero interactive answers. Approval still happens outside the CLI.
