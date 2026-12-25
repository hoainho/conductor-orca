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

Dry-run checks and screens the source without writing a backup or fetching Git objects. It does not verify the mirror. Pull and status exit 0 only for `good`; skipped files matching exclusion rules or gitleaks findings are reported as `good with N skipped`. `incomplete` means another omission was found, for example a Git warning, stash, oversized file, submodule, or worktree without a fresh copy. `failed` includes missing, stale, and damaged copies. Text status shows counts and reasons; JSON includes worktree names and skipped paths.

A linked worktree whose directory was deleted or moved is reported as prunable. Its files are gone from Git's point of view, but the commit its HEAD records is still mirrored, and the copy is `incomplete` if that fails. A locked worktree on a missing disk is `incomplete`. No source pruning is performed.

An unchanged pull refreshes the last-good capture time without creating another snapshot. The previously published copy remains available during a pull. If an overlay has been screened but its Git objects cannot be downloaded, it is retained for a later pull; it is not advertised as restorable. Retention prunes unreachable Git objects after old recovery refs expire; status and restore keep working meanwhile. SSH reuses a private control socket under the backup root; the path must fit the host's Unix socket path limit. The connection is closed at the end, also after an error or SIGINT, SIGTERM or SIGHUP; the next pull closes one left behind by a killed pull. A source that sends nothing for 30 minutes is given up. An interrupted Git pack is not resumable.

Each pull checks the stored bytes of the mirror and that every object below every ref exists. A damaged mirror is replaced by a new copy from the source, together with the recovery refs that are still readable; this needs room for both. If an old recovery ref cannot be read, the old mirror stays beside the new one as `damaged-*.git` and status counts it until you delete it. Status itself only checks the ref tips and the files of each worktree's snapshot, so damage elsewhere shows after the next pull.

Git's strict format check can reject old commits that Git still reads, such as one with a malformed author line. Such history is copied without that check and status keeps a note. If the source has lost objects, only the branches that need them are left out and the copy is `incomplete`.

Restore prints `captured_at`, `warnings` and `notes`. Read the warnings: they list every known error, omission or staleness of the worktree and its repository, with the capture time. An empty list means the last pull was complete and recent. If the worktree HEAD on the source had moved on from the restored snapshot, that commit is kept at `refs/standby/latest-worktree-head`. Branches damaged in the mirror are left out and named; if the history of the snapshot's HEAD is damaged, only its latest commit is restored. When no files were ever captured, only committed history is restored.

Restore defaults to the first available non-bare worktree; pass `--worktree` with the name from the report for another. If the snapshot and its branch's mirrored tip differ, restore keeps the mirrored branch unchanged and warns that it restored the snapshot on a detached HEAD (or an unborn branch for a pre-commit snapshot). Files that collide on a case-insensitive macOS filesystem are reported and omitted; the other files are restored. Branch and tag spellings are preserved in packed refs. `--to` must not exist and its parent must be a real directory, without symlinks in its path. If restore fails after creating the directory, use a different new path for the next attempt.

## What is not copied

Only configure repositories whose **entire Git history** is approved for standby storage. Branches, tags, and worktree HEADs are mirrored unchanged; screening does not rewrite or sanitize committed Git history. The size limit is for uncommitted content, not Git objects. Shallow source repositories are rejected. Git's read operations can refresh the modification time of `sharedindex.*` in a source with a split index; disable split-index mode on the source in advance if even this Git timestamp update is unacceptable.

No machine or application state is collected outside the configured repositories and their Git worktrees. Untracked names matching secret or machine-state rules (including bot and chat data, databases, session files, and credentials) are excluded. Tracked changes are screened by content, not their names. Name rules apply to every file Git lists as untracked, also after `git rm --cached`; restore then returns the committed version. Gitleaks cannot guarantee that every secret is identifiable; keep sensitive files out of code repositories.

| Not copied | Shown as |
|---|---|
| Stashes; submodules and nested repositories; oversized changes; Git LFS objects; state of a merge, rebase or similar in progress; anything Git warned about | `incomplete`, with a count |
| Files excluded by name or by gitleaks | `good with N skipped` |
| Git-ignored paths; empty directories; hooks; refs outside branches and tags; commits only reachable from reflogs, stashes or such refs; submodule repositories stored without a checkout; files and index of a prunable worktree | counted in the status text and in restore `notes` or `warnings` |
| Source Git config, remotes, `info/` files, reflog entries and index flags; sockets, pipes and devices; owners, times, extended attributes and directory modes | not shown, this table only |

A configured repository with an initialized submodule is therefore always `incomplete`; configure the submodule's own repository separately if you need it. A sparse checkout is restored as a full one.
