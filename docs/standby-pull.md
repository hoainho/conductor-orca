# Standby pull

On the standby Mac, keep a JSON config outside the checkout. Use a dedicated backup directory. On the source Mac, `git` and `python3` must be on the non-interactive SSH PATH. `gitleaks` on the source screens each candidate before transfer; without it, changed and untracked contents that need scanning are omitted. No tool is installed on the source.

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

Dry-run checks and screens the source without writing a backup or fetching Git objects. `status` exits 1 for stale, failed, or missing copies. Pull and JSON status report worktree names and skipped paths with reasons; they do not print file contents. An unchanged pull refreshes the last-good time without creating another snapshot. The latest good snapshot remains restorable after a failed pull. Restore defaults to the first non-bare worktree; pass `--worktree` with the name from the report for another. `--to` must not exist and its parent must be a real directory, without symlinks in its path. If restore fails after creating the directory, use a different new path for the next attempt.

## What is not copied

Only configure repositories whose **entire Git history** is approved for standby storage. Branches, tags, and worktree HEADs are mirrored unchanged; screening does not rewrite or sanitize committed Git history. The size limit is for uncommitted content, not Git objects.

No machine or application state is collected outside the configured repositories and their Git worktrees. Git-ignored files, secret-like paths, scanner findings, oversized changes, recognized bot and chat directories, databases, session files, Keychain data, and credentials are excluded from uncommitted snapshots. Gitleaks cannot guarantee that every secret is identifiable; keep sensitive files out of code repositories. Source Git config, remotes, hooks, ignored build outputs, and files inside nested repositories or submodules are not restored. Git index flags and in-progress operation metadata (rebase, merge, cherry-pick) are not copied.
