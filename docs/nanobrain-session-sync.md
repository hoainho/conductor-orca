# NanoBrain: Conductor session records

The existing `dev.nanobrain.session-sync` pass can index Conductor checkpoints in the same Personal workspace as the other session sources. It reads the ledger once per pass. The last launch for a checkpoint represents the current dispatch; only a terminal ledger outcome for that exact dispatch can supply its result. `chưa rõ` means no such outcome exists. Checkpoint prose is filtered, labelled as unverified worker text, and capped together with the header at 2,500 UTF-8 bytes. Only `personal` and `pixelforge` launches are eligible.

## Preview (no HTTP or disk writes by the collector)

Use a separate config with the same loopback `base_url` and Personal workspace, a `state_path` inside a private temporary directory, and this source (replace `<HOME>` with the absolute home path, or use `~`):

```json
{"type":"conductor","path":"<HOME>/.conductor"}
```

Run with the same Python interpreter used by the LaunchAgent (3.11 or later):

```sh
python3 /absolute/path/to/conductor-orca/nanobrain/session_sync.py \
  --config /absolute/path/to/preview-config.json --dry-run --only conductor
```

The report contains document counts, skip reasons, and total and median UTF-8 sizes, not document bodies. `secret_filtered_documents` counts documents where the credential/PEM/URL filters removed at least one value (including URL parameters); ordinary code or attachment removal is not counted. `checkpoint_truncated` counts checkpoints over 256 KiB; their bodies are never read, and the record holds the ledger header plus one line pointing to the file on this machine. A missing or unsafe checkpoint leaves a ledger header only. A missing ledger does not remove records. A preview using the existing state also counts unchanged documents, without opening their checkpoint bodies.

Leave `--limit` unset for scheduled runs: a repeatedly changed or rejected early record can delay later records indefinitely under a positive limit.

## Switch the LaunchAgent (owner only)

1. Use a stable toolkit checkout, not a temporary worker worktree or a copied script: without `conductor_orca` beside it, the `conductor` source reports an error (exit 1) while the other sources still sync. Keep the previous script in place. Back up `~/Library/LaunchAgents/dev.nanobrain.session-sync.plist` and its current config (`~/.nano-brain/session-sync.json` by default) into an owner-only directory.
2. Add the source above to `sources` in the config. Keep the existing workspace hash, `state_path`, and other sources unchanged; the previous receipts prevent a bulk rewrite. Preserve the explicit interpreter, `--config` argument, environment, log paths, and 120-second interval in the plist. Replace only the script argument in `ProgramArguments` with the absolute path to `nanobrain/session_sync.py` in the stable checkout. Do not add `--only` to the LaunchAgent.
3. Validate the edited plist with `plutil -lint`. With nothing else invoking the collector, reload it in the owning login session: `launchctl bootout "gui/$(id -u)/dev.nanobrain.session-sync"`, then `launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/dev.nanobrain.session-sync.plist"`. If it is not scheduled to run on load, use `launchctl kickstart "gui/$(id -u)/dev.nanobrain.session-sync"`. Check the configured logs for a successful pass, then search Personal for a known item and confirm a `session://conductor/` result.

## Roll back

Unload the new job with the same `bootout` command. Restore the backed-up config **and** plist before bootstrapping: the old script does not recognize `conductor`. Keep the state file; restoring an older snapshot would discard receipts for sessions synced since the switch. Records already indexed under `session://conductor/` remain readable; rollback stops future Conductor updates and does not delete any NanoBrain documents. Check the restored job's logs after the next pass.
