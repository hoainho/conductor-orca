# conductor-orca

Orca-side toolkit for the owner's conductor: Jev checkpoints, nano-brain context packs, an identity (alias) guard, and Jev-judged omp TTSR rules for workers.
Policy lives in `~/.orca/bots/nho/policy` (`playbook.md`, `providers.json`, `aliases.json`, `profiles/`). Everything here is read-only against that policy, nano-brain, git config and omp config.

Tests: `python3 -I -m unittest discover -s tests -t .` (Jev, nano-brain and git are mocked or scratch repos).

Architecture and contract versioning: [`docs/architecture.md`](docs/architecture.md).

## Tools

### Architecture gates

- `bin/policy-check [--json]` validates the policy schemas, unique alias ownership, role/provider routing, vendor independence and the MiniMax-only-for-chore rule. `POLICY_DIR` and `OMP_CONFIG` override fixture locations; it never writes policy.
- `bin/pick <profile> <role> [--against provider/model] [--json]` chooses a selector from omp roles/fallbacks after policy, model-vendor independence, conductor blocks, Orca/conductor capacity and omp quota checks. Review and verify require `--against` to name one recognized actual implementer model. Exit 2 means no permitted selector; exit 3 means capacity is full.
- `bin/report-check <report.json> <spec.yaml> [--worktree PATH --base SHA]` enforces criterion evidence, scope and no removed tests. With a worktree it checks committed, staged, unstaged and untracked changes for undeclared scope drift and test weakening without modifying the caller's index.
- `bin/ledger-append [record.json|-]` stamps a valid ledger line with schema/policy/playbook/model-role provenance and appends it to `ORCA_LEDGER` (default `~/.conductor/orca-ledger.jsonl`).
- `bin/new-profile <name> --bot NAME --root DIR [--apply]` is a dry run by default. Apply writes only the profile, a null identity entry and the root directory; it prints but never executes the NanoBrain and `orca bot create --offer` commands.

### `bin/report-glue --in <report file | - | inline JSON> --kind <worker_to_bot|bot_to_bot|notice|doc> [--dry-run] [--json]`
MiniMax-M4 glue layer (owner rule 2026-12-07). **M4 writes no text.** It only decides which template section each *group of lines* goes in and in what order; code pastes the lines byte-for-byte.

**What is guaranteed (all by code, tested with exact output bytes):**
1. **Groups are never split or reordered inside.** The source is cut into groups of whole lines, and a group is only cut smaller when every piece is *proved* self-contained:
   - JSON: an **object is one group** (its fields keep their order, so a `pr` and its `status` stay together); an **array has one group per element**, with the index in the key (`[1].status: blocked`). `[]` and `{}` print as `risks: []` / `meta: {}`; an empty root (`{}`, `[]`) falls back.
   - Text: a header block (`PR #1:` plus everything up to the next blank line, also across a blank line when the header ends the paragraph), a line with indented lines under it, and each blank-line-separated paragraph are groups. A `key: value` paragraph is one record and is never split line by line.
   - A paragraph of list bullets is split into one group per bullet **only** if every bullet has its own subject (URL, PR ref, SHA, path or id) and its own predicate word (`- #1 merged`, `- #2 blocked`); otherwise (`- #1`, `- merged`, `- 3 failed`, numbered `1. 0 fail`) the whole paragraph is one group. Indented lines are split off only when no orphan line is left.
   When the structure is unclear the group is larger, never smaller. M4 can move a group, not take lines out of it or recombine lines from two groups (it cannot turn "#1 merged / #2 blocked" into "#1 blocked").
2. **Nothing with a word in it can disappear.** Every group that contains a word character must appear exactly once (warnings, "Dừng triển khai", "Chờ phê chuẩn", status lines included). Only groups made of decoration (`---`, a fence) may be dropped. A missing, repeated or unknown group id rejects the whole plan.
3. **No free text from M4.** The optional connector (`lead`) must be a code from the template's fixed list (`L1`, `L2` in `conductor_orca/glue_templates/<kind>.json`); anything else rejects the plan. Section headings and `(không có)` for an empty section come from the template.
4. **Fallback prints the original text unchanged**, then `---`, one `Lưu ý: ...` line with the reason, and the pointer. It happens on: a plan that is not valid JSON or breaks rule 1-3, an empty reply, model failure, timeout, out-of-quota, more than 150 groups, raw input over 20000 characters, JSON nested deeper than 32 levels (size and depth are checked on the raw text before any JSON parse), an original that could not be saved (below), or **any unexpected internal error** (a `Lưu ý:` note names the exception class; the CLI never exits 1 with empty stdout for an input it could read).
5. **Pointer:** `Bản gốc: <path> (sha256 <12>, <n> bytes)` is always appended. For a file it is the file's real path. For `--in -` and inline JSON the original is first saved as `~/.conductor/glue/<sha256>.txt` (dir 0700, file 0600; `REPORT_GLUE_DIR` overrides) and the pointer names that file. **If it cannot be saved, M4 is not called at all**: the original is printed verbatim with a note saying so. `--dry-run` never saves.
6. **The M4 call** is toolless, sessionless and `--offline`; a run-scoped `--config` overlay turns off `retry.modelFallback`. The reply is accepted only from a completed turn: every stdout line is JSON; every assistant `message_end` is a successful `minimax-code/MiniMax-M4` message (`stopReason: "stop"`, no `errorMessage`); exactly one `agent_end` (`isTerminal: true`) comes after all of them and is the last event; its `messages` end with a successful M4 message whose text equals the last `message_end`. An error, 429, abort, length, another provider's message, an `agent_end` that comes early or whose messages end in an error or a Devin message, a new turn after `agent_end`, a truncated or stray stream or a non-zero exit all mean fallback. `OMP` overrides the binary, `REPORT_GLUE_TIMEOUT` (default 120 s) the timeout, `REPORT_GLUE_DEBUG_DIR` saves omp's raw stdout/stderr.
7. After assembly the older fact check also runs: every URL, PR ref, SHA, path, id, status word and unit-number extracted from the groups is present verbatim, and the output has none the input lacks. Extraction covers `~/foo`, relative `a/b`, absolute paths, 7-40 hex SHAs (digits only too), `task_id: 7`, `10 TB`, `150 bytes`, `250 ms`, `-5%`, balanced-parenthesis URLs.

Exit 0 whether formatted or fell back; exit 2 for bad usage, a non-UTF-8 input, or a file/stdin over 1 MiB. `--dry-run` prints facts, groups and the prompt as JSON without calling the model; `--json` prints the whole result record. The model call is injectable: `conductor_orca.glue.run_glue(raw, kind, model_call=fn)`.

**What is NOT guaranteed:** *where* M4 puts a group (a "fail" group can land under "Đã làm"; a bot that only reads the report must also open the source for anything important), and grouping is heuristic: a JSON object or an unindented prose/`key: value` paragraph is one group, which is safe but coarse (M4 then has little to arrange). The report is a preview; the pointer to the original is the source of truth.

### `bin/jev-ask`: Jev call with a log
Thin wrapper around `conductor.py judge` (same question schema as `playbook.md`).

```sh
bin/jev-ask --profile img2threejs --item 12 --purpose lane \
  --questions '{"lane":{"type":"choice","criteria":{"tiny":"one-line change","normal":"a feature"}}}' \
  --state '{"task":"fix typo in README"}'
```

- Prints the Jev answer JSON. Appends one versioned line per call to `~/.conductor/judge.log` (`JEV_LOG` overrides):
  `{schema_version, ts, profile, item, purpose, questions, answers, confidence, latency_s, tokens}`. Failed calls are logged too, with `error`.
- Never touches the TypeSafe key (`conductor.py` fetches it and redacts it). Exit 0 ok, 1 on a TypeSafe error (short reason on stderr), 2 bad input.
- Schemas verified against the live API: `choice` = `criteria` object; `noul` = `instructions`; **`score` = `criteria` is a _list_ of labels** (`score` is then an index in `0..len-1`).
- `conductor.py judge` truncates its output at 4000 chars, so keep a call to about 6 score questions (the wrapper reports an unparseable result as an error).
- `CONDUCTOR=<path>` overrides the `conductor.py` location.

### `bin/alias-guard <profile> <worktree> [--pre-push]`
Deterministic identity check against `aliases.json` (`ALIASES_JSON` overrides). JSON on stdout; exit **0** pass, **2** refused, **3** config error.

1. every remote URL (fetch and push) starts with one of the profile's `remote_prefixes` or uses one of its `ssh_aliases`;
2. effective `git config user.email` is in `git_emails` (`"global"` = `git config --global user.email`);
3. every commit author on the branch since the merge-base with the default branch (`origin/HEAD`, `origin/main|master`, `main|master`) is allowed;
4. an alias that belongs to another profile is refused and the message names the owner (`"owner": "playpark"`); an unassigned SSH alias is refused without owner.

A profile whose fields are `null` refuses everything. It only runs read-only git commands.
`--pre-push` is the git hook mode: it reads git's ref lines on stdin and checks only the commits being pushed, plus the push URL.

`bin/install-pre-push <worktree> [--profile P] [--force]` writes `<git-path hooks>/pre-push` that runs `alias-guard "${CONDUCTOR_PROFILE:-P}" <worktree> --pre-push "$@"` (fails closed if no profile). It never edits git config and refuses to overwrite an existing hook. It is **not installed anywhere**; it is tested on scratch repos only.

### `bin/context-pack <profile> <repo-name> --task <spec.md> [--files a,b] [--max-bytes 4096] [--item N]`
Markdown context pack for a worker spec, from the local nano-brain HTTP API (`http://localhost:3101/api/v1`, `NANO_BRAIN_URL` overrides; read-only calls only).

- Workspace: the repo's `nano_brain_workspace` from `profiles/<profile>.json`, resolved against `GET /workspaces` (name or hash). Orca worktree paths are never used.
- Gathers: items tagged `company:<company>` and `company:all` (decisions, lessons), past sessions (`session_context`) for the repo name and task keywords, and `symbols` plus `graph/impact` for `--files`.
- Jev scores every hit with a `score` question (labels not/somewhat/highly relevant, normalized to 0..1, 6 hits per call). Keeps hits >= 0.5, best first, up to `--max-bytes` (hard limit).
- If the workspace is not registered, nano-brain is down, or Jev fails, the pack says so and exits 0 (Jev failure: hits kept in search order, unscored).
- nano-brain quirk found: `/query` ignores `tags`, `/search` honours them (single-term match), so tagged recall is done per keyword over `/search`.
- Registry quirk: only a parent workspace `Personal` is registered; `img2threejs-showcase` is not registered under its own name. If a registered workspace root contains the repo directory, the pack uses it and states that plainly (sessions matched by repo name, code hits limited to the repo path). `docs/examples/context-pack-showcase.md` is a real run (2251 bytes).

### `rules/ttsr/*.md`: omp TTSR question rules
`test-guard`, `evidence-guard`, `scope-guard`, `danger-guard`, `alias-guard`, `nanobrain-first`. Each has a cheap regex `condition` (pre-filter), a `scope`, a `question` and the feedback text injected into the worker.

How omp runs them (verified):
- A rule with a `question` is judged at runtime by the `judge` role. With `ttsr.judge=auto` (default) it is judged **only when `modelRoles.judge` resolves to a native TypeSafe Jev model**; otherwise the question is not judged and the rule does not fire. Today `~/.omp/agent/config.yml` has `judge: openai-codex/gpt-6-astra:high`, so these rules are inert until the owner changes it (pending approval, playbook item 4).
- `omp ttsr test` never calls the judge (it prints "question (judged at runtime, not tested)"): it shows whether the regex pre-filter and scope matched (`matched.regex`). That is why every rule has a `condition`; the question is validated separately with Jev (`scripts/validate_ttsr.py`).
- `--config` is a flag of the main `omp` command and is placed **before** the subcommand; `ttsr test` / `config get` ignore the overlay, a real run (`omp --config ... -p ...`) honours it.
- Run-only overlay: `config/jev-judge-overlay.yml` sets `modelRoles.judge: "typesafe/jev-latest"` (the selector form already used by the `jev` role in config.yml). Use `omp --config /path/to/conductor-orca/config/jev-judge-overlay.yml ...`.

Where omp discovers rules (not installed by this repo):

| Level | Location | Use |
|---|---|---|
| Project | `<repo>/.omp/rules/*.md` (also `.agent/rules`, `.agents/rules`, walking up from the cwd) | rules for one repo or an Orca worktree; copy or symlink into the worker's worktree |
| Global | `~/.omp/agent/rules/*.md` (the agent dir; also `~/.agent/rules`) | every omp run of that user |

Project-level discovery was confirmed live (`omp ttsr list` and a real run in a scratch repo with `.omp/rules/`); the global path comes from omp's loader (agent dir + `rules`) and was deliberately not tested, to avoid touching `~/.omp`.

Install (when approved): `mkdir -p ~/.omp/agent/rules && cp rules/ttsr/*.md ~/.omp/agent/rules/`, then set `modelRoles.judge` to `typesafe/jev-latest` in `~/.omp/agent/config.yml`. Per worker, `cp rules/ttsr/*.md <worktree>/.omp/rules/` and start omp with `--config .../jev-judge-overlay.yml`. Check with `omp ttsr list`. Disable one rule with `ttsr.disabledRules`.

Limits: the judge only sees what omp feeds it (the reply or tool call). `alias-guard` works best when the profile fields (`git_emails`, `ssh_aliases`, `remote_prefixes`) appear in the worker's context (they do in the spec plus pack); `scope-guard` needs the file list in the spec; `nanobrain-first` can only see what is in the stream. The deterministic `bin/alias-guard` is the real gate; the TTSR rule is an early warning.

Validation evidence: `docs/examples/ttsr-validation.txt` (19 cases, prefilter by `omp ttsr test` plus question by Jev). Live check in a scratch repo with `.omp/rules/danger-guard.md`: with the overlay a forced push made omp inject the rule ("I violated the repository rule..."); with the overlay a benign `git push -u origin feat/...` was not flagged; without the overlay the forced push was not flagged.

## How bots and workers call them

| Who | When | Call |
|---|---|---|
| Company bot | playbook Jev checkpoints (lane, role, verdict parse, flaky CI) | `bin/jev-ask --profile <company> --item <n> --purpose <checkpoint> --questions ... --state ...` |
| Company bot | step 2, recall and context pack | `bin/context-pack <profile> <repo> --task <spec.md> --files a,b > pack.md`, then paste into the worker spec |
| Company bot | step 5 and step 9, identity | `bin/alias-guard <profile> <worktree>`; non-zero blocks dispatch or the PR |
| Bot or worker | once per worktree | `bin/install-pre-push <worktree> --profile <profile>` (blocks a push with a foreign email or remote) |
| omp worker | every reply and tool call | the TTSR rules, judged by Jev through the `judge` role |

## Measured Jev cost (live runs on 2026-11-23, `~/.conductor/judge.log`)

| Purpose | Calls | Latency (s) mean / median / max | Input tokens | Output tokens |
|---|---|---|---|---|
| `context-pack-score` (4-6 score questions each) | 6 | 0.36 / 0.35 / 0.44 | ~1290 | ~79 |
| `ttsr-validate` (1 noul question each) | 57 | 0.38 / 0.36 / 0.64 | ~374 | ~20 |
| All | 63 | 0.37 / 0.36 / 0.64 (p90 0.44) | ~461 | ~26 |

A context pack costs about 3 Jev calls (about 1 s total) plus about 1.5 s of nano-brain queries.
Calibration seen in validation: `noul` returned 0.77-0.99 for violations and 0.03-0.26 for clean cases; one `alias-guard` negative scored 0.64-0.68 until the profile was written in the field format (`remote_prefixes=[...]`), so keep that format in specs.
