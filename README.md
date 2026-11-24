# conductor-orca

Orca-side toolkit for the owner's conductor: Jev checkpoints, nano-brain context packs, an identity (alias) guard, and Jev-judged omp TTSR rules for workers.
Policy lives in `~/.orca/bots/nho/policy` (`playbook.md`, `providers.json`, `aliases.json`, `profiles/`). Everything here is read-only against that policy, nano-brain, git config and omp config.

Tests: `python3 -I -m unittest discover -s tests -t .` (Jev, nano-brain and git are mocked or scratch repos).

Architecture and contract versioning: [`docs/architecture.md`](docs/architecture.md).

## Tools

### Architecture gates

- `bin/policy-check [--json]` validates the policy schemas, unique alias ownership, role/provider routing, vendor independence and the MiniMax-only-for-chore rule. `POLICY_DIR` and `OMP_CONFIG` override fixture locations; it never writes policy.
- `bin/pick <profile> <role> [--against provider/model] [--json]` chooses a selector from omp roles/fallbacks after policy, model-vendor independence, conductor blocks, Orca/conductor capacity and omp quota checks. Review and verify require `--against` to name one recognized actual implementer model. Exit 2 means no permitted selector; exit 3 means capacity is full.
- `bin/dispatch <profile> <role> --spec-file <spec.md|yaml> [--budget-usd N --budget-time 35m] [--against SEL] [--worktree ...]` is the governed launch for the parent-only lane: one admission lock, full all-Run inventory, eligibility, typed budget bound to the exact spec text, then `orca orchestration worker-start --agent omp --model @<role> --spec-file -`. Exit 0 launched, 2 refused, 3 capacity/duplicate scope, 4 coverage unproven, 5 ambiguous start, 75 admission lock busy. `bin/admit inventory|ack-uncertain|reconcile|omp-scope` settles its shared state; the OMP role source is read from OMP at the launch worktree (`OMP_CONFIG` is not runtime evidence). Covered and uncovered paths: [`docs/governed-entry.md`](docs/governed-entry.md).
- `bin/preflight budget <spec.md|yaml> [--max-cost-usd 15] [--max-time 2h]` checks the typed declaration (exit 2 with structured JSON on any refusal; ceilings can only tighten); it is `declared-only`, because `orca orchestration worker-start` takes no spend or time bound. `bin/preflight heavy --owner <who> [--task <id>] [--wait <s>] -- <cmd>` runs one foreground heavy command immediately (no slot, no count), owns and cleans up its process tree including helpers in other process groups (exit 70 `termination_unverified` if it cannot prove them gone), and delays only on measured host or `--route` pressure (exit 75 `resource_pressure` with the measurements); `scripts/compare_protocol.py` is the repeatable baseline/candidate comparison: both arms must complete the identical non-empty job set to a successful terminal `worker-show` record (parsed receipts, one dispatch per job and arm, ordered evidence-bound timestamps; failed/unsettled/ambiguous/duplicate/0-of-0 are invalid; native mode is coordinator-only, fixture mode needs `CONDUCTOR_COMPARE_FIXTURE=disposable-endpoints`); `bin/preflight gate|note` expose and feed the measured route/host gate. Read the last `CONDUCTOR_HEAVY` stderr line: `resource_pressure` vs `payload_exit` (the command's own status).
- `bin/report-check <report.json> <spec.yaml> [--worktree PATH --base SHA]` enforces criterion evidence, scope and no removed tests. With a worktree it checks committed, staged, unstaged and untracked changes for undeclared scope drift and test weakening without modifying the caller's index.
- `bin/ledger-append [record.json|-]` stamps a valid ledger line with schema/policy/playbook/model-role provenance and appends it to `ORCA_LEDGER` (default `~/.conductor/orca-ledger.jsonl`).
- `bin/new-profile <name> --bot NAME --root DIR [--apply]` is a dry run by default. Apply writes only the profile, a null identity entry and the root directory; it prints but never executes the NanoBrain and `orca bot create --offer` commands.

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
