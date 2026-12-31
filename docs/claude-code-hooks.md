# Claude Code native lane: guard hooks (test-guard and friends)

Claude runs natively in Claude Code, so the omp TTSR rules (`rules/ttsr/`) do not apply. The same intent is enforced
here with deterministic Claude Code hooks (no Jev, no LLM): `hooks/claude-code/`.

| File | Role |
|---|---|
| `conductor_guard.py pre\|post` | the hook entry point (stdin JSON in, JSON decision out) |
| `guard_rules.py` | pure rules: payload + env in, findings out (reuses `conductor_orca.report` assertion/skip heuristics) |
| `flag_writer.py` | JSONL flag ledger writer (path injectable) and PostToolUse de-duplication |
| `install_claude_hooks.py`, `bin/install-claude-hooks` | writes the hook entries into ONE worktree's project `.claude/settings.json` |

Python 3 standard library only. Hook contract checked against <https://code.claude.com/docs/en/hooks> (2026-12-07). Needs Claude Code >= 2.1.295 (the Pre handler sets `onFailure: "block"`); reviewed against 2.1.330.

## What is blocked or flagged

| Flag (ledger `flag`) | Source rule | PreToolUse blocks | PostToolUse flags |
|---|---|---|---|
| `test_weakening` | test-guard | Edit/Write/MultiEdit on a test file that removes or comments out assertions, adds `skip/only/xit/xdescribe/xfail/@Ignore/@Disabled/pytest.skip/t.Skip`, loosens an asserted bound or tolerance (`toBeLessThan(100→500)`, `toBeCloseTo` digits, `places=`, `delta=`); lowering `coverageThreshold`/`fail_under`/`statements:` etc. in config; hand-editing an existing snapshot file; Bash `rm`/`git rm`/`unlink`/`find -delete` of tests, `mv` out of the test tree, `sed -i`/`perl -i`/`>`/`tee` over an existing test file, `jest -u`/`vitest -u`/`--update`/`--snapshot-update`/`UPDATE_SNAPSHOTS=1` | worktree diff vs base: deleted test files, removed assertions, added skip markers, tests moved out (same detector as `bin/report-check`) |
| `file_out_of_scope` | scope-guard | any write (Edit/Write/MultiEdit/NotebookEdit, or Bash redirect/`tee`/`sed -i`/`cp`/`mv`/`touch`/`truncate`) outside the task's scope list or outside the worktree (temp dirs allowed). A configured but unreadable/empty scope source fails closed | any changed or untracked file outside the scope list |
| `guard_tamper` | scope-guard | writes to `.claude/settings*`, `.claude/hooks/`, `.git/config`, `.git/hooks/`, the scope file (needs no scope list) | |
| `forbidden_git_push` | danger-guard | Git aliases are expanded first. The guard rejects force, deletion, wildcard/matching, mirror and all-branch pushes, tags, and destinations on protected branches (`main master develop trunk`, `CONDUCTOR_DEFAULT_BRANCHES`, `origin/HEAD`). An explicit destination wins; without CLI refspecs the guard checks every configured `remote.<name>.push` value (including `git -c` additions), falling back to `push.default` only when no mapping is configured. A source-only argument can still pick up a Git destination mapping. `CONDUCTOR_PUSH_POLICY=none` blocks every push. | |
| `forbidden_git_merge` | danger-guard | `git merge` (not `--abort`), `gh pr merge`, `gh api .../merge` with a write method or fields (a plain GET of the merge status is read-only) | |
| `identity_tamper` | danger-guard | writing any `user.*`/`author.*`/`committer.*` git config, defining `alias.*` (also `git -c alias.x=...`), any `git config --local/--worktree/--file` write, `git -c user.*=`, `git commit --author`, `GIT_AUTHOR_*`/`GIT_COMMITTER_*` | |
| `ai_trailer` | danger-guard | `git commit` whose message (`-m`, heredoc that feeds the commit, `--trailer`, `-F file`) carries ANY `Co-Authored-By` trailer (playbook: no Co-Authored-By/AI trailer on worker commits, whoever it names; humans are not told apart by name). Trailer text in a lookup (`grep`, `cat`) next to a commit is not the message | HEAD message after a `git commit` |
| `unverifiable_command` | danger-guard | decision `ask` (denied in headless `-p` runs): a command word taken from a variable/substitution, or inline `python -c`/`node -e`/`perl -e`... code that spawns processes, runs git/gh or deletes files. The guard does not pretend to parse those | |

Reading is never blocked. `sed -i` on a test file is allowed only for a plain `s/old/new/` that mentions no assertion/skip/comment wording; everything else must go through the Edit tool so the change can be checked. Shell parsing handles `&&`, `;`, pipes, subshells, `cd`, `bash -c`, `eval`, `$(...)`, heredocs and
quoting, so `echo "git push --force"` and `grep 'git merge' docs` pass.

### Decisions the agent sees
* PreToolUse deny: JSON on stdout, exit 0: `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"BLOCKED (test_weakening): ..."}}`. The reason says what is wrong and what to do instead.
* PostToolUse (the tool already ran, so it cannot undo): `{"decision":"block","reason":"FLAGGED (...): ..."}`. The same finding is reported once per session.
* Fail closed: unparseable input or an internal error in `pre` exits 2 with the reason on stderr. `CONDUCTOR_GUARD_FAIL_OPEN=1` flips that.

## Scope list (dispatcher contract)
The dispatcher writes the task's `files_in_scope` (same field as `schemas/task-spec.schema.json`) and exports one of:

* `CONDUCTOR_SCOPE_FILE=/abs/scope.json`: `{"schema_version":1,"files_in_scope":["src/a.ts","tests/a.test.ts"]}` (also a bare JSON list, or text with one path per line)
* `CONDUCTOR_FILES_IN_SCOPE="src/a.ts,tests/a.test.ts"` (newline or comma separated)

Both sources must be valid when set: an empty/blank inline list, an empty or whitespace-only entry in a JSON list (`report-check` refuses it too), a missing or oversized file, a symlink or non-regular file (FIFO, directory), a file writable by group/others or owned by someone else, or a file **inside the task worktree** fails closed (every write is denied with the reason). The file is opened once with `O_NOFOLLOW` and read from that verified descriptor (size-capped). A task that carries any `CONDUCTOR_DISPATCH_*` variable (what `conductor_orca/dispatch.py` puts in the launch environment) is a dispatched task: with no scope source it fails closed ("dispatched ... no scope list") instead of running unscoped. `CONDUCTOR_SCOPE_REQUIRED=1` demands the same for any other launch. Shared `/tmp` is not writable under a scope; only `CONDUCTOR_SCRATCH_DIR` (this task's scratch), `CONDUCTOR_SCOPE_EXTRA_ROOTS` and the run's checkpoint are. Deleting an out-of-scope file is checked like writing it (vendored/build dirs excepted).

**Run paths.** Two places outside the worktree are always writable, also when the list is empty (read-only tasks) or unreadable, so a worker can record its state: anything inside `CONDUCTOR_SCRATCH_DIR`, and this run's checkpoint. The checkpoint path is read from the run file `CONDUCTOR_RUN_FILE` that the dispatcher writes (`{"schema_version":1,"dispatch_id":"<id>","checkpoint":"/abs/<id>.md"}`), so it follows `ORCA_LEDGER`; it is never guessed. The run file is read like the scope file and workers cannot edit it; if it is missing, untrusted, for another `CONDUCTOR_DISPATCH_ID` or names a file other than `<id>.md`, no checkpoint is writable. A symlink at either path, or inside the scratch directory, is judged by where it points. The exception does not cover creating a link (`ln`, `link`, `cp -l`/`-s`) or writing or moving a file that has more than one hard link; removing such a name is allowed. A recursive `cp` (`-r`, `-R`, `-a`) writes files the command never names, so under a scope the whole existing destination tree is checked, in scratch and in the worktree: a file with several hard links, or a symlink that resolves outside that tree, blocks the command. Into scratch, the sources must also exist when the hook runs and hold no symlink; a directory moved into scratch must hold no hard link or outward symlink. A tree over 20000 entries or one that cannot be read is refused. So is a relative tree when the hook cannot tell the working directory: after a `cd` that is not a plain `cd <existing literal directory>` in the current shell (a variable, glob, `-` or option, `pushd`/`popd`, `source`, a subshell, `{ }`, pipeline, `||`, `bash -c`, a `cd` skipped or undone by the operators around it) and under `env -C`/`sudo -D`; name the destination (and, into scratch, the sources) with an absolute path. Commands written after a shell keyword (`then`, `do`, `{`) are not read at all. Other copy tools (`rsync`, `ditto`, archive extraction) are not read. This reads the command text: a link made by another program (inline code, an archive) is caught at the next write the guard sees, not when it is made.

For deletion only, use an absolute path inside your own scratch, with a glob or comma-separated brace alternatives only in the final component (for example, `rm -f /path/to/own/scratch/film/plate_*.png`). The parent must exist when the hook runs, resolve inside that scratch, and not contain the worktree. Relative patterns, alternatives starting with `.`, and variable, command, or tilde expansion are not covered. If you create the parent in one command, run the deletion separately.

Path contract: one matcher, `conductor_orca/scope.py`, answers for the hooks and for `bin/report-check`. An entry is a repo-relative path compared **verbatim**, or a pattern when it holds `*` or `?`: `*` and `?` stay within one path segment, `**/` is any number of directories, `**` is anything. So `proposals/infistar/**` covers new files in directories that do not exist yet, and a literal entry never covers what is under it. A non-canonical path such as `a/../b` is never covered. One entry that is not canonical (`./a`, `a//b`, `a/../b`, `/abs`, trailing `/`) voids the whole list at both gates: the hook denies writes and `report-check` fails with `invalid_scope` (use `dir/**` for a directory). `CONDUCTOR_SCOPE_MODE` no longer changes matching.

Optional: `CONDUCTOR_WORKTREE` (defaults to `CLAUDE_PROJECT_DIR`, then the git top level), `CONDUCTOR_BASE_SHA` (PostToolUse diffs against this instead of `HEAD`; a repository with no commit yet is compared with the empty tree).

## Flag ledger
Every block/flag appends one JSON line to `~/.conductor/hook-flags.jsonl` (`CONDUCTOR_HOOK_FLAGS` overrides):

```json
{"schema_version":1,"ts":"2026-12-07T10:00:00Z","flag":"test_weakening","rule":"test-guard","decision":"deny","hook_event":"PreToolUse",
 "tool":"Edit","session_id":"...","cwd":"...","path":"tests/cart.test.ts","reason":"BLOCKED (test_weakening): ...","task":"task_..","dispatch":"ctx_.."}
```
`task`/`dispatch`/`company`/`item` come from `CONDUCTOR_TASK_ID`, `CONDUCTOR_DISPATCH_ID`, `CONDUCTOR_COMPANY`, `CONDUCTOR_ITEM`.
The raw Bash command is NOT stored: only `command_sha256`, `command_len` and `command_name`; other strings are redacted for token-like values. A failed ledger write prints a warning but never lets a blocked call through, and a PostToolUse finding is only marked "already reported" after its flag line was written.

Confinement: from the environment the flag path must stay under `<HOME>/.conductor` (`CONDUCTOR_HOOK_FLAGS` outside it is refused; the installer's `--flags-path` too). The root is verified before anything is created: starting from the home directory, every component is opened one at a time relative to the previous directory descriptor with `O_NOFOLLOW`, created `0700` if missing, and must be owned by the current user and not group/other-writable (a symlinked or group-writable `~/.conductor`, or a symlinked sub-directory, is refused). Files (flag file, lock, state, temp) are opened relative to that descriptor with `O_NOFOLLOW`, must be single-link regular files owned by the current user, and are tightened to `0600` if they were wider. Trust anchor: `$HOME` itself; a hostile `$HOME` is out of scope. Tests inject a path through the `path=` argument or a fake `HOME`.

Post checks pair each isolated tool call with its own `PreToolUse` snapshot (session ID and tool use ID), so previously dirty files and already-weakened tests are not blamed on a later call. Changes between calls, during overlapping calls, or without a matching Pre snapshot are written only as `unattributed_change` notes (`decision: note`): the shared worktree diff does not establish who made them. `PostToolBatch` retires calls listed in the batch. `Stop` and `UserPromptSubmit` close the current agent's remaining calls, such as permission denials or interruptions with no Post event, and note any outstanding drift once. If those hooks do not run, the next Pre retires entries at least 15 minutes old before testing for overlap. An isolated failed call is checked through `PostToolUseFailure`. If the worktree cannot be inspected, the hook reports `check_unavailable` once per session.

A change that restores a file to its pre-call Git base contents and mode is not a violation. Removing a file absent from the base is not test weakening; for an out-of-scope path, the first removal is still flagged unless the session already received a scope warning for that path. A protected file that was deleted and then recreated is checked against its base text. Committing a weakening in the same call does not hide it.

When a merge, rebase, pull or checkout moves `HEAD` during a call, files it takes from commits on a remote (`refs/remotes`) are not charged to the worker, with or without `CONDUCTOR_BASE_SHA`. Files that still differ from `HEAD`, files in commits that exist only locally, files in commits that this session made in the worktree, in this call or an earlier one (even if they were also pushed), files recreated on disk after upstream deleted them and files that a merge commit resolves differently from every parent are still checked. If Git cannot answer, the `HEAD` reflog has lost the entry that was newest when the session started, or a merge stops on a conflict before `HEAD` moves, everything that changed is charged.

### Snapshot read limits
* `snapshot_metadata_only` is a ledger note (`decision: note`), not a block or a scope violation. It is written once per session when an ordinary file cannot be hashed within the snapshot read limits: 5 MiB per file, up to 64 MiB and 2,048 ordinary file opens per snapshot. The hook compares those files by size, modification/change times, device, inode and mode instead. Metadata-only comparisons can report a `chmod` or replace-and-restore as a change even when bytes are the same.
* Tests, test config and snapshots are hashed in full outside that budget. The hook caches at most 100 protected texts of up to 256 KiB each and can read up to 2 MiB of the current text for a comparison when needed. For symlinks already in Git's changed-path set, the snapshot observes regular targets even if they are ignored or outside the worktree. A clean tracked symlink is not in that set. Special files and directories are not read as file content.
* If a background process still holds an open `mmap` when Post runs, the bytes can change before the file metadata does. The hook may miss the change at Post and only record unattributed drift on a later hook.

### Downgrade the guard during a session
Start a new Claude session, or wait for all active tool calls to finish and move **only that session's** `hook-flags.jsonl.calls-<token>.json` aside before running the older hook. If `CONDUCTOR_HOOK_FLAGS` is set, use that path as the prefix instead. `<token>` is the first 16 lowercase hex characters of the SHA-256 of the exact Claude session ID. Do not move the ledger, the de-duplication file, another session's snapshot or any lock file. This resets only the saved snapshot for that session; the next Pre starts a fresh baseline.

Older hooks expect a `digests` field in the saved snapshot. The newer snapshot format has `files` instead, so the older hook fails closed with `KeyError: 'digests'` on Pre (and can fail on a pending Post with `KeyError: 'before'`). Removing and reinstalling the hook settings does not migrate the snapshot.

## Install into a worktree (never global)
```sh
bin/install-claude-hooks /path/to/worktree --scope-file /path/to/scope.json            # dry run: prints the settings that would be written
bin/install-claude-hooks /path/to/worktree --scope-file /path/to/scope.json --apply    # writes /path/to/worktree/.claude/settings.json
bin/install-claude-hooks /path/to/worktree --remove --apply                              # rollback: removes exactly our entries
```
* Writes only inside `<worktree>/.claude/` (`settings.json`, or `settings.local.json` with `--local`, plus `conductor-guard.<settings|settings.local>.state.json`, one state file per target; a state file that names another target is refused). The target must be the git top level; `.claude` and the settings file must be real entries inside it (a symlink that leaves the worktree is refused); writes use an exclusive temp file and a rename. It merges with existing keys, is idempotent, and refuses `~`, `~/.claude`, anything resolving to the user's global settings, non-worktrees and unparseable JSON. `~/.claude/settings.json` is never read or written.
* Our handlers are recognised by their exact command (this checkout's, or one recorded in the state when a previous install came from another checkout, which is then replaced); a user hook that merely mentions the file name or sits at another path is left alone. Env values (`CONDUCTOR_SCOPE_FILE`, `CONDUCTOR_HOOK_FLAGS`) that already existed are remembered.
* `--remove` restores the original file byte for byte (content only; the file keeps the mode it has at that moment, so a mode the user tightened after install is never widened; a file that did not exist is deleted, an existing `{}` stays) only while the file is exactly what we wrote; once anything else edited it (also before a later `--apply`), the exact restore is dropped and `--remove` strips only our entries, restores replaced env values and keeps every other edit. With no install state it does nothing. Re-running `--apply` keeps the first original, so rollback always returns to the pre-install bytes.
* Events: `PreToolUse` (with `onFailure: "block"`), `PostToolUse`, `PostToolUseFailure`; `PostToolBatch`, `UserPromptSubmit` and `Stop` have no matcher.
* `.claude/settings.json` and `.claude/conductor-guard.*.state.json` show up as untracked files in the worktree. Use `--local` (`settings.local.json` is the per-user file that is not meant to be committed) or keep it
  out of the commit; `bin/report-check` would otherwise count it as scope drift.
* The hook command is `python3 -I <repo>/hooks/claude-code/conductor_guard.py pre|post` with an absolute path to this checkout.

### Install with `bin/dispatch`

`bin/dispatch` does this for native Claude only. Set `task.json`'s `scope` to the spec's exact `files_in_scope` list, for example `{"id":"T-17","role":"implement","scope":["src/a.ts","tests/a.test.ts"]}`. Native Claude writers (`implement`, `debug`, `mechanical`, `chore`) with no nonempty list are refused with exit 2; no scope on other Claude roles denies writes. OMP ignores this field.

For a new worktree, dispatch calls `orca worktree create` without an agent. It applies the project installer to `.claude/settings.json`, writes the private scope and scratch directory, then passes the resolved worktree ID to `orca orchestration worker-start`. For an existing worktree, use one with no open Claude session. The project settings apply to the whole worktree; do not independently open another Claude session there during the assignment. Installer failure stops the launch and leaves a newly created worktree for inspection. `--dry-run` prints the plan; values dependent on the create receipt are placeholders. User and global Claude settings are never changed.

Claude loads this environment from project settings, not from the process that invokes the Orca CLI:

| Environment variable | Value |
|---|---|
| `CONDUCTOR_SCOPE_FILE` | Absolute path outside the worker worktree to a mode `0600` file holding canonical `files_in_scope`. |
| `CONDUCTOR_SCRATCH_DIR` | Absolute path to the launch's private scratch directory, mode `0700`. |
| `CONDUCTOR_RUN_FILE` | Absolute path to the launch's mode `0600` run file, which names this run's checkpoint. A checkpoint that would fall inside the worker worktree stops the launch. |
| `CONDUCTOR_TASK_ID` | Local task key (`task.json`'s `id`, or a generated key). |
| `CONDUCTOR_DISPATCH_ID` | The checkpoint UUID, reused on handoff. Only launches that install Claude hooks record it as `hook_context_id`; Orca `task` and `dispatch` IDs are separate. |
| `CONDUCTOR_HOOK_FLAGS` | Absolute path to the dispatcher's default `~/.conductor/hook-flags.jsonl`. |

Orca provides its IDs in the worker-start receipt, after the agent may already have run a hook. If no mapping can be recorded, dispatch exits 7, reports the UUID as `unmapped`, and leaves the scope and scratch in place; inspect Orca before retrying. On `dispatch handoff`, once a predecessor with Claude hooks is proven exited, only the flag kinds from that attempt are deduplicated into `flags` on the handoff row. Dispatch matches `hook_context_id` and `quota_task` from the predecessor, starting at the hook log position captured before worker start, so flags written before the launch row are included. Flags are omitted if the log was replaced or the attempt cannot be isolated. No prompt, path, or raw command is copied. Direct Orca workers are not wrapped by `observer-run`; there is no normal-settle callback to append flags to an observer run row.

Every provider uses `~/.conductor/claude-dispatch/<checkpoint_id>/scratch` for a checkpoint and its handoffs. If `~/.conductor/claude-dispatch` is a symlink, dispatch refuses all providers. Scratch is not a second checkpoint: commit work, attach evidence to the item, or record it in the checkpoint if it must survive cleanup.

`bin/disk-gc sweep` defaults to reporting; deletion requires `--apply` and owner-approved retention settings. Whole-slot expiry applies only to Personal and PixelForge checkpoints first launched at or after `slots_expire_from` (empty disables expiry), once all of scratch has been quiet for `slot_quiet_days` (at least seven). Otherwise the whole directory needs explicit approval by path and fingerprint. `keep.tsv`, worker/process activity, and open-item links to the checkpoint, its scratch directory or contents protect the whole unit. References to `~/.conductor/claude-dispatch` alone do not protect a slot. Recoverable Git history absent from durable refs is verified in standalone bundles beside `scope.json`. `drop-git` is an explicit, audited approval to remove the unit even if its own Git data cannot be recovered; it does not override the other rules. Sweep removes scratch itself, not `scope.json` or `run.json`; dispatch can recreate it at handoff.

Keep the generated settings and rollback state out of the task commit. After Claude has exited, `bin/install-claude-hooks <worktree> --remove --apply` removes the installation before checking the worktree for scope drift. The guard is not an alternative to Claude workspace trust or managed hook settings.

The Git guard checks local refs and configuration without contacting the remote. Use `refs/heads/<branch>` for an explicit destination when the remote may have ambiguous short ref names.

## Tests
`python3 -I -m unittest discover -s tests -t . -p 'test_claude_hooks*.py'` (fixtures + `test_claude_hooks_review1.py`). The suite is stable with `GIT_ALLOW_PROTOCOL=none` exported: `tests/test_alias.py` allows exactly the `file` transport for its bare-remote fixture (the earlier 1-in-46 failure was that variable blocking git before the pre-push hook ran, not a hook race). Payload fixtures live in
`tests/fixtures/claude-code-hooks/*.json` (one file per case: payload, env, files/repo to create, expected decision, flag and
reason substrings). They follow the documented hook JSON contract; they were written by hand from the docs (PostToolUse carries `tool_response`; the failure event carries `error`/`is_interrupt` as documented), **not captured from a live
session: runtime evidence is still missing.** Owner-approved smoke (no paid API; uses your Claude subscription): in a scratch worktree add `python3 -I <repo>/hooks/claude-code/capture_hook.py` as the command of PreToolUse/PostToolUse/PostToolUseFailure hooks in `.claude/settings.local.json`, run a short session (one successful Bash call, one failing one, one `git push --force` attempt after installing the guard), then read the redacted copies in `~/.conductor/captures/` and the denial text Claude printed, and turn them into fixtures.

## Trusted boundary (recommended next to the hooks)
A hook is not a sandbox, and **none of the following is installed by this PR**. For the irreversible actions (push, merge) add boundaries the agent cannot talk its way around: `bin/install-pre-push` (alias-guard, runs inside git) and Claude `permissions.deny` rules such as `Bash(git push --force*)` / `Bash(gh pr merge*)` in the owner-controlled settings. Those are not installed by this tool.

## Known limits
* `CONDUCTOR_PUSH_POLICY=none` is the strict mode: besides blocking every `git push`, it answers `ask` (denied in headless runs) for anything that runs a program the guard cannot read: interpreters running a file or stdin (not `-m unittest|pytest|pip|...`), shell scripts, executables by path, `make`/`just`/`rake`/`mvn`/`gradle`, `npm|yarn|pnpm|bun run|exec|start|dlx`, `npx` of an unknown binary, `go|cargo|dotnet run`. Recognised test runners (`python -m unittest|pytest`, `npm test`, `pytest`, `go test`, `jest`/`vitest`) pass: a test can still run arbitrary code, which is the residual risk. With the default policy (feature pushes allowed) such programs are NOT asked about, so a script can still push; only an external boundary (below) can stop that.
* Honest scope of the Bash check: it understands direct commands, `&&`/`;`/pipes/subshells, `cd`, `bash -c`, `eval`, `$(...)`, shells fed by a heredoc, git aliases and `git -c` overrides. It does not understand programs run from files (`python tools/x.py`, `bash run.sh`, `npm run x`), `git apply`, or heredoc interpreters whose code avoids the risk patterns; those get at most an `ask` when they match, and otherwise nothing before they run. PostToolUse sees only what changed **inside the worktree**; it cannot take back a push, merge or any effect outside it. For those, only the boundaries above count.
* Bash is analysed statically: scripts that write files, `git apply` or heredoc-fed interpreters are not understood by the PreToolUse check; inline interpreter code that spawns processes or runs git/gh and variable command words are escalated with `ask` instead of guessed at. The PostToolUse diff check catches their side effects
  (scope drift, deleted/weakened tests) after the fact, once per session.
* "Loosened a value just to make the test pass" is only detected for numeric bounds and thresholds, not for an arbitrary changed expected value.
* Rewriting a test heavily in one edit (fewer assertions after a refactor) is blocked on purpose; the agent must ask the coordinator.
* A merge from a branch that exists only on this machine is still charged to the worker.
* A commit that this session made in another worktree, pushed and then pulled into this one counts as coming from the remote.
* If only the reflog entry of a commit this session made is deleted (`git reflog delete`), pulling that commit back after a push counts as coming from the remote.
* If the session was already warned about an untracked file, deleting that file later is not reported again, and Git cannot restore it.
* Changes to a file marked `git update-index --assume-unchanged` or `--skip-worktree` are not seen, because Git leaves it out of the diff.
* Does not replace review: MCP tools that write files are not inspected.
