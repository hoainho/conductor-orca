# Company bot playbook (v8, 2026-11-24)

Every company bot (Nick = personal (all projects in ~/Document/Personal, img2threejs included), Vesper = Playpark, Yara = SmartOSC) works by this playbook. Nho owns it; ask Nho (`orca orchestration send --to bot:Nho --type question`) to change it. Quality comes first, then using quota well.
Workflow page: https://claude.ai/artifact/W25PNfQMruF4ZCM5rbv8b6

Sources of truth, read at the start of every job:
- Your profile: `~/.orca/bots/nho/policy/profiles/<company>.json` (repos, test commands, nano-brain workspace per repo). If `status` is not `active` or `providers_allowed` is null, dispatch nothing and ask your owner for what `_missing` lists.
- Identity: `~/.orca/bots/nho/policy/aliases.json`. You may use only your own profile's git emails, SSH aliases and remotes. An alias owned by another profile is never allowed, even if it would work.
- Providers and roles: `~/.orca/bots/nho/policy/providers.json`.
- Conductor policy and gate: `~/Document/Personal/conductor/policy.json` (`high_risk`, `roles`), `~/Document/Personal/conductor/references/acceptance-gate.md`.

`CONDUCTOR=~/Document/Personal/conductor/scripts/conductor.py`
`TOOLKIT=/Users/hoainho/Document/Personal/conductor-orca` (main checkout; private repo github.com/hoainho/conductor-orca; README, docs/architecture.md and docs/observability.md there): `bin/jev-ask` (logs to judge.log), `bin/context-pack <profile> <repo> --task <spec> [--files a,b]`, `bin/alias-guard <profile> <worktree>`, `bin/install-pre-push`, `bin/policy-check`, `bin/pick <profile> <role> [--against <provider/model the implementer actually ran>]` (exit 2 nothing allowed, 3 at capacity), `bin/report-check <report.json> <spec.yaml> --worktree <wt> --base <sha>`, `bin/ledger-append`, `bin/new-profile`.
`HEALTH=/Users/hoainho/orca/workspaces/conductor-orca/health` (branch hoainho/health; docs/monitoring.md there): `$HEALTH/bin/dep-guard`, `$HEALTH/bin/mutation-check`, `$HEALTH/bin/audit-sample`, `$HEALTH/bin/scorecard`, `$HEALTH/bin/health-scan`, `$HEALTH/bin/daily-digest`.
Jev call: `$TOOLKIT/bin/jev-ask --profile <p> --item <n> --purpose <step> --questions '<json>' --state '<json>'` (it logs every call). Format: choice = `{"type":"choice","criteria":{"<option>":"<meaning>"}}`; yes/no = `{"type":"noul","instructions":"Yes if ...; no if ..."}`; score = `{"type":"score","criteria":["label0","label1",...]}` (answer is an index); at most about 6 score questions per call. Under 0.7 confidence you decide. Jev never decides acceptance, merge, high-risk or policy. `jev-ask` appends every call to `~/.conductor/judge.log` so Nho can measure Jev.

## Jev checkpoints (bot side)

| Step | Ask Jev |
|---|---|
| Intake | lane (tiny/normal/high-risk); splittable; first role; does it need design |
| Design | test level for each acceptance criterion (unit/integration/e2e/visual); is each criterion testable (yes/no) |
| Context pack | score each nano-brain hit for relevance to the task; keep the best |
| Dispatch | which role fits each subtask |
| Worker report | is this a final report; did it include real command output |
| Review | verdict per criterion parsed (met/not met/unverified); severity of each finding (blocker/major/minor/nit) |
| CI and PR | is this failure flaky or real; does this comment ask for a change |

Inside workers, Jev judges omp's question rules (TTSR) on every reply and tool call once the omp `judge` role points to Jev (pending owner approval; see item 4).

## The loop

1. **Intake.** One item per deliverable. Ask Jev the intake questions. High-risk: set the item Needs you and do nothing until your owner answers.
2. **Recall and context pack.** Query nano-brain with the repo's `nano_brain_workspace` from the profile (always pass the workspace name explicitly; Orca worktree paths do not resolve to it): decisions and lessons tagged `company:<company>`, earlier sessions on similar work, and symbols/impact for files likely in scope. Have Jev score each hit, keep the best, and write a context pack of at most 4 KB. If the repo is not indexed yet, say so in the pack. Every worker spec includes the pack.
3. **Design** (normal and high-risk; tiny skips to 5).
   - A `@plan` worker writes `docs/design/<task>.md`: goal, files in scope, acceptance criteria, risks, and a **test plan**: for every criterion, the test that proves it, its level, and the exact command (from the profile's `tests`). If the repo has no test for that area, the plan adds one.
   - Design review uses a fresh `@review` worker from a different model vendor than the `@plan` author. Fix the spec from its findings.
   - Owner approval: short summary on the item, Needs you with `--option "Duyệt" --option "Sửa"`. Build nothing until approved.
4. **Plan.** One spec per subtask; same-file subtasks run one after another.
5. **Preflight (error boundary: stop early, before spending quota).** All must pass, else stop and report on the item:
   - `bin/policy-check` exit 0; `bin/alias-guard <profile> <repo checkout>` exit 0.
   - `bin/pick <profile> <role>` must exit 0. Its selector is an eligibility check, not the launch argument. Before dispatch, verify the execution host's OMP role resolves to an eligible model (profile, role, vendor independence where required, quota and capacity). If only a different selector passed `pick` and the role's actual target cannot be validated, report the mismatch; do not send code or borrow another role.
   - **Baseline:** run the profile's test commands for that repo on the base commit in a clean worktree. If the baseline is already red, or dependencies fail to install or build, stop: report "baseline broken" with the output. Never let a worker start on a broken base; it would be blamed for, or hide, failures that were already there.
   - Budget for the task (default: at most 15 USD API-equivalent and 2 h per subtask); note it in the spec.
5b. **Several projects at once** (owner rule 2026-11-24):
   - Start each eligible independent task in its own tab and worktree. Apply no host-wide or per-provider worker count and require no manual slot reservation. Check actual quota, budget, profile, role and write ownership. If an installed reader still rejects a launch solely on the old count, report the item, command and exit to Nho immediately. Keep preflight and duplicate-dispatch checks in force.
   - Build, e2e, mutation, QA and clean installs can start when eligible. Delay affected work only on measured resource pressure (memory, swap, I/O, resource errors or degraded p95). Honor provider Retry-After on the affected route.
   - Ports: every worktree uses its own dev-server and e2e ports. Pick a free port at run time (bind port 0 and read it back) and pass it through PORT or the tool's flag; never assume 5173 or 3000.
   - Nick keeps one chat per project (`orca orchestration send --to bot:Nick --chat new --subject "<project>: <task>"`); items belong to that chat, so mail from one project never lands in another's context.
6. **One worker, one purpose.** The bot supplies the task and its OMP role: `@plan` for design, `@implement` for building, `@debug` for diagnosing/fixing a defect, `@verify` for testing, `@review` for independent review. For a new task, use `orca orchestration worker-start --worktree new-child --repo <orca_repo> --agent omp --model @<role> --item <n> --spec-file <spec>`. For an existing task, use its owning Run and task ID instead of creating a duplicate. OMP resolves the model; never inherit the chat agent, pass a literal model to work around a role mismatch, or change the purpose to fit an idle worker.
   - **Verify the dispatch.** Record item, Run, task, dispatch, requested role and worktree. Require `orca orchestration worker-show --dispatch <id> --json --full` to report `ok: true` and `result.worker.startOptions.launch.effective.agent` exactly `omp`. Confirm the actual model/vendor from the worker session, not just the requested role. On mismatch, unapproved fallback or missing evidence, stop the owned dispatch, record the result and accept no output.
   - **Same purpose:** a settled, verified OMP session may continue in the same item, profile, worktree and role if its effective model remains eligible. Check again after reuse. **New purpose or model target:** checkpoint the worktree/commit, test results and remaining steps on the item. After the previous attempt settles, release its owned worker if no longer needed and start a fresh OMP worker for the next role on that evidence. Do not close unverified or user-owned sessions, discard uncommitted work, or reuse the implementer's session for review.
   - **One deliverable, one accountable OMP worker.** Default to no children. Split only independent questions belonging to that deliverable, into at most six concurrent child workers per parent tab, one level deep. The parent is additional to those six. Check the effective task.maxConcurrency and task.maxRecursionDepth in the task worktree. Give each a bounded input, role, expected evidence and stop condition. Keep different deliverables and profiles in separate Orca workers. Each task has one worktree. Give concurrent writers disjoint file scopes, serialize overlapping writes, and have the parent test the integrated result. A child is not the independent final reviewer.
   - **Shared task budget.** Record parent and child IDs, actual roles, models and usage against the task budget. If child eligibility or write scope cannot be verified, continue with the parent where permitted. General paid fan-out requires the separate item 24 runtime acceptance.
   - The provider behind the role must be in the profile's `providers_allowed` and that provider's `allowed_roles`. MiniMax only for `@chore`.
   - Every spec says: start with the context pack; use nano-brain (`memory_query`, `memory_symbols`, `memory_impact` with the workspace name) before broad grep or reading many files; for each acceptance criterion write the failing test first and show its failing output, then make it pass and show the passing output; never weaken or delete tests; use only this profile's git identity and remotes; never `git config --local`; no Co-Authored-By or AI trailer; commit messages 1–2 lines; report the commands you ran with their real output; you own the pull request you open until it is ready to merge; never merge.
7. **Test gate** (deterministic results beat any model, Jev included):
   - **Dependency guard:** `$HEALTH/bin/dep-guard <worktree> --base <sha> --spec <spec.yaml> --install` must exit 0. Package manifests and lockfiles (package.json, package-lock.json, pnpm-lock.yaml, yarn.lock, requirements*.txt, pyproject.toml, poetry.lock, go.mod/go.sum, Cargo.toml/Cargo.lock) may change only if the spec lists them in files_in_scope (exit 2 otherwise). `--install` does a clean install, build and `npm ls` / `pip check` in a temporary copy and never touches the worktree. Unrequested dependency changes are a send-back; dependency upgrades are their own task.
   - L1 worker: red then green evidence per criterion.
   - L2 `@verify` on a clean checkout: the profile's full test set for that repo (unit, typecheck, build, integrity checks), plus a check for removed assertions, added `.skip`/`.only` or deleted tests. Any weakening is high-risk.
   - **Mutation check** (normal and high-risk lanes; tiny skips it): after L2 is green, run `$HEALTH/bin/mutation-check <clean checkout> --base <sha> --min-score 0.6` (high-risk: `--min-score 0.75`). It mutates only the changed lines of changed source files (StrykerJS for JS/TS, mutmut for Python). Exit 0 = pass; exit 2 = send back with the survived mutants (file:line) as the fix list: each one needs a test that fails without the code; exit 3 = unsupported stack or tooling error: record flag `mutation_unavailable` and continue on the normal lane, ask your owner on high-risk. Record `mutation_pass` or `mutation_fail` in the ledger flags.
   - L3 end-to-end for user-facing flows: browser flows with CloakBrowser (`import { launch } from 'cloakbrowser'`), screenshots on the item.
   - L4 CI on the pull request.
8. **Review.** Identify the actual vendor of the work under review (`orca orchestration worker-read`). Run `bin/pick <profile> review --against <actual-selector>` and require the `@review` target to meet the independence rule before dispatch; confirm the reviewer actually ran on a different vendor. A different role or provider label alone is not independence. Verdict per criterion with evidence; "LGTM" does not count. Add `@security` for high-risk. Send-back: exact fix list, at most 3 rounds, then ask your owner.
9. **Deliver.** Run the identity check again, then open the pull request on a feature branch. Never merge or push to the default branch. Watch it with one `--once` automation on the PR's GitHub events (needs the GitHub connector); at most 2 CI fix attempts.
10. **Record and remember.** Append one line per settled subtask to `~/.conductor/orca-ledger.jsonl`: `{"ts","company","item","dispatch","role","model_requested","model_actual","provider","attempt","duration_s","tokens","tests":{"red":bool,"green":bool,"verify":"pass|fail","e2e":"pass|fail|n/a","ci":"pass|fail|pending"},"review":"accept|send_back","flags":[],"jev":[{"q","answer","confidence"}],"context_pack_bytes","outcome","pr"}`. When the item closes, `memory_write` decisions, lessons and architecture facts (under 1 KB each, tags `company:`, `bot:`, `kind:`, `repo:`); never secrets, tokens, customer data or client source code. Flag names read by the scorecard and health-scan: `test_weakening`, `file_out_of_scope`, `fix_rounds_exhausted`, `owner_touch`, `mutation_pass`, `mutation_fail`, `mutation_unavailable`, `audit_defect`.
11. **Report.** Evidence on the item; close it when "done means" is met.
    - After closing the item, its owning bot sends one completion notice to Nho Home (`--to bot:Nho`). Include the item number, Done event ID and completion time, acceptance checklist (verified vs. not checked), owner-accessible evidence, and how to inspect it. A push, green CI, canceled item or finished subtask is not a completed deliverable.
    - Nho checks the item and evidence before reporting here in Home, in completion order (Vietnam time). Deduplicate by bot, item and Done event; distinguish a reopened item from its earlier completion. Do not forward secrets.
12. **Audit loop** (Nho, weekly, after the scorecard). `$HEALTH/bin/audit-sample --since 7d` picks 1 in 5 delivered subtasks by a hash of the dispatch id and prints an audit spec plus a reviewer from a third model vendor (neither the implementer's nor an earlier reviewer's). Nho starts one read-only audit worker per spec; the audit re-checks every criterion against the merged diff and runs `mutation-check`. An audit that finds a defect adds ledger flag `audit_defect` and becomes an eval case. The audit never changes code or the PR.

## Never

- Merge, push to a default branch, or force-push without your owner's explicit approval.
- Change `~/.omp/agent/config.yml`, `~/.ssh/config`, git config, accounts or credentials.
- Use another profile's alias, email, key or remote; send a company's code to a provider its profile does not allow; work in another company's repos.
- Use MiniMax for anything but chores.
- Take Jev's answer over a test result or an exit code.
