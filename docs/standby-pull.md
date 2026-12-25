# Standby pull

On the standby Mac, keep a JSON config outside the checkout. Use a dedicated backup directory and put `gitleaks` on the standby PATH. A pull fails if it is missing. On the source Mac, only `git` and `python3` must be on the non-interactive SSH PATH. Candidate changes travel over SSH and are screened in memory on the standby before anything is saved. No tool is installed on the source.

```json
{
  "ssh_host": "backup-reader@source.example",
  "destination_root": "/path/to/private/standby",
  "max_age_minutes": 120,
  "keep_snapshots": 5,
  "keep_backup_refs": 10,
  "min_free_gb": 10,
  "max_file_mb": 20,
  "repos": [{"name": "sample", "path": "/path/to/ source checkout"}]
}
```

The host is a direct SSH destination, not an SSH config alias. Prepare noninteractive authentication and a verified known-host entry first. Paths in JSON are absolute; spaces are literal. `min_free_gb` and `max_file_mb` use binary units. Retention counts are per worktree and per changed or deleted ref, respectively.

```sh
bin/standby-pull pull --config /path/to/config.json --dry-run
bin/standby-pull pull --config /path/to/config.json
bin/standby-pull status --config /path/to/config.json --json
bin/standby-pull restore --config /path/to/config.json --repo sample --to /path/to/recovered
```

Dry-run checks and screens the source without writing a backup or fetching Git objects. It does not verify the mirror. Pull and status exit 0 only for `good`; skipped files matching exclusion rules or gitleaks findings are reported as `good with N skipped`. `incomplete` means another omission was found (for example, a Git warning, stash, oversized file, or worktree without a fresh copy). `failed` includes missing, stale, and damaged copies. Text status shows counts and reasons; JSON includes worktree names and skipped paths. Missing linked worktree directories are reported as prunable; no source pruning is performed.

An unchanged pull refreshes the last-good capture time without creating another snapshot. The previously published copy remains available during a pull. If an overlay has been screened but its Git objects cannot be downloaded, it is retained for a later pull; it is not advertised as restorable. Retention prunes unreachable Git objects after old recovery refs expire. SSH reuses a private control socket under the backup root; the path must fit the host's Unix socket path limit. An interrupted Git pack is not resumable, but a successful fetch is kept if another worktree's history fails.

Restore defaults to the first available non-bare worktree; pass `--worktree` with the name from the report for another. If the snapshot and its branch's mirrored tip differ, restore keeps the mirrored branch unchanged and warns that it restored the snapshot on a detached HEAD (or an unborn branch for a pre-commit snapshot). Files that collide on a case-insensitive macOS filesystem are reported and omitted; the other files are restored. Branch and tag spellings are preserved in packed refs. `--to` must not exist and its parent must be a real directory, without symlinks in its path. If restore fails after creating the directory, use a different new path for the next attempt.

## What is not copied

Only configure repositories whose **entire Git history** is approved for standby storage. Branches, tags, and worktree HEADs are mirrored unchanged; screening does not rewrite or sanitize committed Git history. The size limit is for uncommitted content, not Git objects. Shallow source repositories are rejected. Git's read operations can refresh the modification time of `sharedindex.*` in a source with a split index; disable split-index mode on the source in advance if even this Git timestamp update is unacceptable.

No machine or application state is collected outside the configured repositories and their Git worktrees. Untracked names matching secret or machine-state rules (including bot and chat data, databases, session files, and credentials) are excluded. Tracked changes are screened by content, not their names. Scanner findings, oversized changes, Git-ignored files, and files inside nested repositories or submodules are not restored. Gitleaks cannot guarantee that every secret is identifiable; keep sensitive files out of code repositories. Stashes are counted, not copied. Source Git config, remotes, hooks, Git index flags, and in-progress operation metadata (rebase, merge, cherry-pick) are not copied.
