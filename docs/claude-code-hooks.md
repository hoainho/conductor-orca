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
| `forbidden_git_push` | danger-guard | git aliases are expanded first (`git config alias.x`, `!shell` aliases), then `git push` with `--force`/`-f`/`--force-with-lease`/`+refspec`, `--delete`/`:ref`, `--all`/`--mirror`, any push whose destination is a default branch (`main master develop trunk`, `CONDUCTOR_DEFAULT_BRANCHES`, `origin/HEAD`), a bare push while a default branch is checked out, or whose effective target is one: every ref git would use is checked (`remote.<name>.push` is multi-valued and `git -c remote.<name>.push=...` adds to the repository's values; the remote comes from the argument, `branch.<n>.pushRemote`, `remote.pushDefault`, `branch.<n>.remote`, else `origin`; `push.default=upstream` tracking main; `push.default=matching` and wildcard refspecs are refused because they cannot be proven harmless); `CONDUCTOR_PUSH_POLICY=none` blocks every push | |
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

Both sources must be valid when set: an empty/blank inline list, a missing or oversized file, a symlink or non-regular file (FIFO, directory), a file writable by group/others or owned by someone else, or a file **inside the task worktree** fails closed (every write is denied with the reason). The file is opened once with `O_NOFOLLOW` and read from that verified descriptor (size-capped). A task that carries any `CONDUCTOR_DISPATCH_*` variable (what `conductor_orca/dispatch.py` puts in the launch environment) is a dispatched task: with no scope source it fails closed ("dispatched ... no scope list") instead of running unscoped. `CONDUCTOR_SCOPE_REQUIRED=1` demands the same for any other launch. Shared `/tmp` is not writable under a scope; only `CONDUCTOR_SCRATCH_DIR` (this task's scratch) and `CONDUCTOR_SCOPE_EXTRA_ROOTS` are. Deleting an out-of-scope file is checked like writing it (vendored/build dirs excepted).

Path contract: entries are the same strings as `files_in_scope` in the task spec and are compared **verbatim** with the repo-relative path (exactly what `bin/report-check` does: a string-set membership test). Entries that are not canonical (`./a`, `a//b`, `a/../b`, `/abs`, trailing `/`) are refused by the hook with an explicit error, because `report-check` would reject the very same entry; so one spec gives one answer at both gates (tests `OneScopeDefinitionTest`). Patterns (`*`, `**`, `dir/`) are an opt-in of the hook alone, `CONDUCTOR_SCOPE_MODE=glob`; without it a pattern entry matches nothing (loud denial, not silent acceptance). Use glob mode only if the report gate is given the same expanded list.

Optional: `CONDUCTOR_WORKTREE` (defaults to `CLAUDE_PROJECT_DIR`, then the git top level), `CONDUCTOR_BASE_SHA` (PostToolUse diffs against this instead of `HEAD`; a repository with no commit yet is compared with the empty tree).

**Deployment precondition (coordinator, not done by this PR):** the launcher (`conductor_orca/dispatch.py`, another PR) currently exports only `CONDUCTOR_DISPATCH_{BOT,ITEM,TASK,ROLE,MODEL_*}`; the Orca task/dispatch ids exist only after the worker starts. Until that launcher also writes the scope file outside the worktree and exports `CONDUCTOR_SCOPE_FILE`, `CONDUCTOR_SCRATCH_DIR` and (optionally) `CONDUCTOR_TASK_ID`/`CONDUCTOR_DISPATCH_ID`/`CONDUCTOR_BASE_SHA`, a dispatched Claude task is denied every write by design. The hook records `CONDUCTOR_DISPATCH_*` in each flag line (`dispatch_task`, `dispatch_bot`, ...).

## Flag ledger
Every block/flag appends one JSON line to `~/.conductor/hook-flags.jsonl` (`CONDUCTOR_HOOK_FLAGS` overrides):

```json
{"schema_version":1,"ts":"2026-12-07T10:00:00Z","flag":"test_weakening","rule":"test-guard","decision":"deny","hook_event":"PreToolUse",
 "tool":"Edit","session_id":"...","cwd":"...","path":"tests/cart.test.ts","reason":"BLOCKED (test_weakening): ...","task":"task_..","dispatch":"ctx_.."}
```
`task`/`dispatch`/`company`/`item` come from `CONDUCTOR_TASK_ID`, `CONDUCTOR_DISPATCH_ID`, `CONDUCTOR_COMPANY`, `CONDUCTOR_ITEM`.
The raw Bash command is NOT stored: only `command_sha256`, `command_len` and `command_name`; other strings are redacted for token-like values. This is a flag stream, not the Orca ledger: the
ledger line schema (`schemas/ledger-line.schema.json`) is per dispatch, so the handoff/ledger step folds these flags into
`flags` by task/dispatch id. A failed ledger write prints a warning but never lets a blocked call through, and a PostToolUse finding is only marked "already reported" after its flag line was written.

Confinement: from the environment the flag path must stay under `<HOME>/.conductor` (`CONDUCTOR_HOOK_FLAGS` outside it is refused; the installer's `--flags-path` too). The root is verified before anything is created: starting from the home directory, every component is opened one at a time relative to the previous directory descriptor with `O_NOFOLLOW`, created `0700` if missing, and must be owned by the current user and not group/other-writable (a symlinked or group-writable `~/.conductor`, or a symlinked sub-directory, is refused). Files (flag file, lock, state, temp) are opened relative to that descriptor with `O_NOFOLLOW`, must be single-link regular files owned by the current user, and are tightened to `0600` if they were wider. Trust anchor: `$HOME` itself; a hostile `$HOME` is out of scope. Tests inject a path through the `path=` argument or a fake `HOME`.

PostToolUse and the rolling baseline: before the session's first tool call the PreToolUse hook snapshots the already-modified files (digests, plus the text of tests/config/snapshot files; `<flags>.baseline-<session>.json`), and every PostToolUse compares with, then replaces, that snapshot. So a call is charged only with what it changed, and tests are compared with their content just before the call, not with `HEAD`: a test that was already weak on arrival is not charged again for a comment added to it. Before every tool call the PreToolUse hook takes a fresh snapshot; what differs from the previous call's PostToolUse snapshot happened between calls, so it is written as an `unattributed_change` note (ledger only, decision `note`) and charged to no call. Parallel tool calls in one turn share the worktree, so their changes cannot be told apart. Messages say "undo it if you made it, otherwise say so", never an automatic revert/delete. When the worktree cannot be inspected (not a git worktree, `git diff` fails) PostToolUse reports `check_unavailable` once per session instead of staying silent. It also runs after failed calls (`PostToolUseFailure`), and uses the same analyzer as PreToolUse (assertions, skips, bounds, thresholds, snapshots), with rename detection by content so an unstaged rename inside the test tree is not a deletion.

## Install into a worktree (never global)
```sh
bin/install-claude-hooks /path/to/worktree --scope-file /path/to/scope.json            # dry run: prints the settings that would be written
bin/install-claude-hooks /path/to/worktree --scope-file /path/to/scope.json --apply    # writes /path/to/worktree/.claude/settings.json
bin/install-claude-hooks /path/to/worktree --remove --apply                              # rollback: removes exactly our entries
```
* Writes only inside `<worktree>/.claude/` (`settings.json`, or `settings.local.json` with `--local`, plus `conductor-guard.<settings|settings.local>.state.json`, one state file per target; a state file that names another target is refused). The target must be the git top level; `.claude` and the settings file must be real entries inside it (a symlink that leaves the worktree is refused); writes use an exclusive temp file and a rename. It merges with existing keys, is idempotent, and refuses `~`, `~/.claude`, anything resolving to the user's global settings, non-worktrees and unparseable JSON. `~/.claude/settings.json` is never read or written.
* Our handlers are recognised by their exact command (this checkout's, or one recorded in the state when a previous install came from another checkout, which is then replaced); a user hook that merely mentions the file name or sits at another path is left alone. Env values (`CONDUCTOR_SCOPE_FILE`, `CONDUCTOR_HOOK_FLAGS`) that already existed are remembered.
* `--remove` restores the original file byte for byte (content only; the file keeps the mode it has at that moment, so a mode the user tightened after install is never widened; a file that did not exist is deleted, an existing `{}` stays) only while the file is exactly what we wrote; once anything else edited it (also before a later `--apply`), the exact restore is dropped and `--remove` strips only our entries, restores replaced env values and keeps every other edit. With no install state it does nothing. Re-running `--apply` keeps the first original, so rollback always returns to the pre-install bytes.
* Events: `PreToolUse` (with `onFailure: "block"`), `PostToolUse` and `PostToolUseFailure`.
* `.claude/settings.json` and `.claude/conductor-guard.*.state.json` show up as untracked files in the worktree. Use `--local` (`settings.local.json` is the per-user file that is not meant to be committed) or keep it
  out of the commit; `bin/report-check` would otherwise count it as scope drift.
* The hook command is `python3 -I <repo>/hooks/claude-code/conductor_guard.py pre|post` with an absolute path to this checkout.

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
* Does not replace review: MCP tools that write files are not inspected.
