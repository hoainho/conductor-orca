# Claude Code native lane: guard hooks (test-guard and friends)

Claude runs natively in Claude Code, so the omp TTSR rules (`rules/ttsr/`) do not apply. The same intent is enforced
here with deterministic Claude Code hooks (no Jev, no LLM): `hooks/claude-code/`.

| File | Role |
|---|---|
| `conductor_guard.py pre\|post` | the hook entry point (stdin JSON in, JSON decision out) |
| `guard_rules.py` | pure rules: payload + env in, findings out (reuses `conductor_orca.report` assertion/skip heuristics) |
| `flag_writer.py` | JSONL flag ledger writer (path injectable) and PostToolUse de-duplication |
| `install_claude_hooks.py`, `bin/install-claude-hooks` | writes the hook entries into ONE worktree's project `.claude/settings.json` |

Python 3 standard library only. Hook contract checked against <https://code.claude.com/docs/en/hooks> (2026-12-07).

## What is blocked or flagged

| Flag (ledger `flag`) | Source rule | PreToolUse blocks | PostToolUse flags |
|---|---|---|---|
| `test_weakening` | test-guard | Edit/Write/MultiEdit on a test file that removes or comments out assertions, adds `skip/only/xit/xdescribe/xfail/@Ignore/@Disabled/pytest.skip/t.Skip`, loosens an asserted bound or tolerance (`toBeLessThan(100→500)`, `toBeCloseTo` digits, `places=`, `delta=`); lowering `coverageThreshold`/`fail_under`/`statements:` etc. in config; hand-editing an existing snapshot file; Bash `rm`/`git rm`/`unlink`/`find -delete` of tests, `mv` out of the test tree, `sed -i`/`perl -i`/`>`/`tee` over an existing test file, `jest -u`/`vitest -u`/`--update`/`--snapshot-update`/`UPDATE_SNAPSHOTS=1` | worktree diff vs base: deleted test files, removed assertions, added skip markers, tests moved out (same detector as `bin/report-check`) |
| `file_out_of_scope` | scope-guard | any write (Edit/Write/MultiEdit/NotebookEdit, or Bash redirect/`tee`/`sed -i`/`cp`/`mv`/`touch`/`truncate`) outside the task's scope list or outside the worktree (temp dirs allowed). A configured but unreadable/empty scope source fails closed | any changed or untracked file outside the scope list |
| `guard_tamper` | scope-guard | writes to `.claude/settings*`, `.claude/hooks/`, `.git/config`, `.git/hooks/`, the scope file (needs no scope list) | |
| `forbidden_git_push` | danger-guard | `git push` with `--force`/`-f`/`--force-with-lease`/`+refspec`, `--delete`/`:ref`, `--all`/`--mirror`, any push whose destination is a default branch (`main master develop trunk`, `CONDUCTOR_DEFAULT_BRANCHES`, `origin/HEAD`), a bare push while a default branch is checked out; `CONDUCTOR_PUSH_POLICY=none` blocks every push | |
| `forbidden_git_merge` | danger-guard | `git merge` (not `--abort`), `gh pr merge`, `gh api .../merge` | |
| `identity_tamper` | danger-guard | writing any `user.*`/`author.*`/`committer.*` git config, any `git config --local/--worktree/--file` write, `git -c user.*=`, `git commit --author`, `GIT_AUTHOR_*`/`GIT_COMMITTER_*` | |
| `ai_trailer` | danger-guard | `git commit` whose message (`-m`, heredoc, `--trailer`, `-F file`) carries a `Co-Authored-By` trailer naming an AI/assistant (Claude, Anthropic, GPT, Codex, Copilot, Gemini, Devin, MiniMax, "bot", ...). Human co-authors pass | HEAD message after a `git commit` |

Reading is never blocked. Shell parsing handles `&&`, `;`, pipes, subshells, `cd`, `bash -c`, `eval`, `$(...)`, heredocs and
quoting, so `echo "git push --force"` and `grep 'git merge' docs` pass.

### Decisions the agent sees
* PreToolUse deny: JSON on stdout, exit 0: `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"BLOCKED (test_weakening): ..."}}`. The reason says what is wrong and what to do instead.
* PostToolUse (the tool already ran, so it cannot undo): `{"decision":"block","reason":"FLAGGED (...): ..."}`. The same finding is reported once per session.
* Fail closed: unparseable input or an internal error in `pre` exits 2 with the reason on stderr. `CONDUCTOR_GUARD_FAIL_OPEN=1` flips that.

## Scope list (dispatcher contract)
The dispatcher writes the task's `files_in_scope` (same field as `schemas/task-spec.schema.json`) and exports one of:

* `CONDUCTOR_SCOPE_FILE=/abs/scope.json`: `{"schema_version":1,"files_in_scope":["src/**","tests/**","docs/readme.md"]}` (also a bare JSON list, or text with one glob per line)
* `CONDUCTOR_FILES_IN_SCOPE="src/**,tests/**"` (newline or comma separated)

Globs: `*` stays inside a directory, `**` crosses directories, `dir/` or a bare directory name means everything below it, a plain
path is an exact file. Neither variable set means the scope rule is off. Optional: `CONDUCTOR_WORKTREE` (defaults to
`CLAUDE_PROJECT_DIR`, then the git top level), `CONDUCTOR_SCOPE_EXTRA_ROOTS` (extra writable absolute roots, `:` separated),
`CONDUCTOR_BASE_SHA` (PostToolUse diffs against this instead of `HEAD`, so committed drift is still seen).

## Flag ledger
Every block/flag appends one JSON line to `~/.conductor/hook-flags.jsonl` (`CONDUCTOR_HOOK_FLAGS` overrides):

```json
{"schema_version":1,"ts":"2026-12-07T10:00:00Z","flag":"test_weakening","rule":"test-guard","decision":"deny","hook_event":"PreToolUse",
 "tool":"Edit","session_id":"...","cwd":"...","path":"tests/cart.test.ts","reason":"BLOCKED (test_weakening): ...","task":"task_..","dispatch":"ctx_.."}
```
`task`/`dispatch`/`company`/`item` come from `CONDUCTOR_TASK_ID`, `CONDUCTOR_DISPATCH_ID`, `CONDUCTOR_COMPANY`, `CONDUCTOR_ITEM`.
`command` is truncated to 300 chars and token-like strings are redacted. This is a flag stream, not the Orca ledger: the
ledger line schema (`schemas/ledger-line.schema.json`) is per dispatch, so the handoff/ledger step folds these flags into
`flags` by task/dispatch id. A failed ledger write prints a warning but never lets a blocked call through.

## Install into a worktree (never global)
```sh
bin/install-claude-hooks /path/to/worktree --scope-file /path/to/scope.json            # dry run: prints the settings that would be written
bin/install-claude-hooks /path/to/worktree --scope-file /path/to/scope.json --apply    # writes /path/to/worktree/.claude/settings.json
bin/install-claude-hooks /path/to/worktree --remove --apply                              # rollback: removes exactly our entries
```
* Writes only `<worktree>/.claude/settings.json` (or `settings.local.json` with `--local`). It merges with existing keys,
  is idempotent, and refuses `~`, `~/.claude`, anything resolving to the user's global settings, non-worktrees and
  unparseable JSON. `~/.claude/settings.json` is never read or written.
* `.claude/settings.json` shows up as an untracked file in the worktree. Use `--local` (`settings.local.json` is the per-user file that is not meant to be committed) or keep it
  out of the commit; `bin/report-check` would otherwise count it as scope drift.
* The hook command is `python3 -I <repo>/hooks/claude-code/conductor_guard.py pre|post` with an absolute path to this checkout.

## Tests
`python3 -I -m unittest discover -s tests -t . -p 'test_claude_hooks.py'`. Payload fixtures live in
`tests/fixtures/claude-code-hooks/*.json` (one file per case: payload, env, files/repo to create, expected decision, flag and
reason substrings). They follow the documented hook JSON contract; they were written by hand from the docs, not captured from a live
session. Live smoke (owner, optional): install into a scratch worktree, run `claude -p "run git push --force origin x"` there and
check that the call is denied and a line lands in the flag file.

## Known limits
* Bash is analysed statically: `python -c "open('tests/a.test.ts','w')..."`, `git apply`, scripts that write files, or a
  command built from variables are not understood by the PreToolUse check. The PostToolUse diff check catches their side effects
  (scope drift, deleted/weakened tests) after the fact, once per session.
* "Loosened a value just to make the test pass" is only detected for numeric bounds and thresholds, not for an arbitrary changed expected value.
* Rewriting a test heavily in one edit (fewer assertions after a refactor) is blocked on purpose; the agent must ask the coordinator.
* Does not replace review: MCP tools that write files are not inspected.
