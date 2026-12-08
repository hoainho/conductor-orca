# Playbook v9 — quota and routing (IN FORCE for every bot from 2026-12-07)

Applies on top of v8 to Nick, Vesper, Yara, PixelForge and Studio. Where v8 step 5 ("Subscription fallback", "Implementation models", vendor pinning) or step 6 conflicts, this section wins. Source of the rules: `~/.orca/bots/nho/memory/conductor-strategy.md`. Picture: https://claude.ai/artifact/VmUeFXUpPBtyU4y2k7oGvh

`ROUTER=/Users/hoainho/orca/workspaces/conductor-orca/conductor-v9` (branch hoainho/conductor-v9 @8549a9d incl. route decisions, router hardening and Claude lane hooks, PR hoainho/conductor-orca#10: quota-router + dispatch gate + observer + report-glue, every part cross-vendor reviewed). From 2026-12-07 every new worker MUST be started with `$ROUTER/bin/dispatch --profile <p> --item <n> --task-json <task.json> --spec-file <spec> --repo <orca repo> [--worktree <selector>] [--dry-run]`: it runs model-route and quota-gate, adds the checkpoint block, starts the worker and writes the ledger. Handoff: `$ROUTER/bin/dispatch handoff --dispatch <old> --task <task> --worktree <selector> --checkpoint <file>`. Exit 4 = send to Nho; distinct exits for wait/exhausted print the reset time.

## 1. Pools and harness
- Claude models run natively in Claude Code (`--agent claude --model <claude id>`). GPT, Devin and MiniMax run through OMP (`--agent omp --model <provider/model:level>`).
- Native pools first: GPT → Codex (account hoainho.work, then hoangtam.le); Claude → Anthropic Max 5x; chores and report glue → MiniMax-M4.
- Devin (2 Max accounts) is the fallback and runs the SAME model. Never use paid API, xAI, or saved quota resets (owner only).

## 2. Pick the model: Jev decides, no routine approval (owner, 2026-12-07)
`bin/dispatch` runs `model-route` for you (task.json: `role, tier, tags, context_tokens, send_backs, writer_model, high_risk, budget_exceeded, pools_low, native_pool_available, summary`; tags may include `new_permission`, `prod`, `waive_review`).
- Clean Jev route: dispatch runs it.
- Only low confidence (< 0.7) or a choice that deviates from the rule table: the gate picks the role default from `config/routing-rules.json` (after send-backs: the next escalation step, at most 3 fix rounds), runs every check (profile, providers, family, quota, preflight) and logs `auto_default` with the reason. Nobody is asked; Nho reads the log later.
- Wrong profile/repo/worktree: refused (exit 10). Fix the scope; a receipt never overrides scope.
- Quota: fallback, wait or `needs_split` by the gate rules; nobody is asked.
- Needs a grant only the OWNER can give (high_risk, `new_permission`, `prod`, `waive_review`, or fix rounds exhausted): exit 4. Ask the owner directly on YOUR item (Needs you, with the exact task, repo, worktree and selector). After the owner answers, record `bin/route-decision record --task <task.json> --profile <p> --item <n> --repo <repo> --worktree <explicit worktree> --spec-file <spec> --selector <selector> --approver owner --owner-ref <owner event id> --dry-run`, check the printed binding, then run it without `--dry-run` and dispatch with `--decision <id>`. One owner event = one decision. A waiver allows only a same-family reviewer in a fresh session (flag `independence_waived_quota`); review is never skipped. Never ask Nho to approve routine dispatches; `--approver nho` is retired.
- Defaults (`config/routing-rules.json`): plan = Claude Fable 5.2 for architecture/new design/ambiguous/multi-service/L or context > 272K, GPT-6.2 Astra for scoped S/M changes and to review Fable plans at L; implement = GPT-6.2 Sol (clear spec, tests as oracle, backend/algorithm/bugfix, M/L, big context), Claude Sonnet 5.5 (routine S/M, UI, docs), Claude Opus 5.5 (hard/ambiguous L, cross-module refactor, after 2 send-backs); debug/research/verify = GPT-6.2 Sol; mechanical = GPT-6.1 Terra; chore/report glue = MiniMax-M4.
- Review and verify always use the other model family from the writer (Claude writer → GPT reviewer, GPT writer → Claude reviewer).

## 3. Check quota before and during the task
`$ROUTER/bin/quota-gate --role <role> --family <claude|gpt|minimax> --current <selector> --task <task id> [--boundary] [--rate-limited] [--context-tokens N]` (exit 0 decision, 2 bad input, 3 no usage) prints `{action, target, reason, virtual_day, pools…}`.
- `continue`: run on `current`.
- `handoff`: move to `target` (Devin, same model). Triggers: 5h window ≥ 85%, daily threshold reached ((left − 15%) ÷ days to reset), weekly left < 15%, or a 429. Return to the native pool only at a task boundary.
- `rotate_day`: every pool, Devin included, hit its daily threshold, so the gate opened the next virtual day and re-ran the rules; Nho is notified by the gate. Keep going.
- `wait`: the task needs more context than Devin's 272K (or a hard 5h limit); keep it at its checkpoint and retry after the reset time shown.
- `exhausted`: weekly quota is gone everywhere. Park at the checkpoint and tell Nho once with the reset times.
- In the last 36 h before Devin's weekly reset, if Devin has > 30% left, the gate makes Devin primary.

## 4. Checkpoint and handoff
- Every worker spec says: after every commit or test run, update the checkpoint (task, criteria, branch, SHA, local WIP commit, steps done, exact next step, decisions with reasons, approaches that failed, last test command and result, which model wrote which files). Store it outside the repo.
- On `handoff`: (0) tell the worker to finish the current step, write the checkpoint and stop; (1) inside OMP, an in-session switch to the same model on Devin is fine while history ≤ 272K; (2) otherwise run `$ROUTER/bin/dispatch handoff --dispatch <old> --task <task> --worktree <selector> --checkpoint <file>`: it fences the old writer (`worker-stop`), proves it stopped, then starts `worker-start --retry-of <old> --task <task>` on the same worktree with the gate's target. Orca refuses `--task` together with `--spec-file`, so the brief is not a new spec: the retried worker first reads the checkpoint (resume.md, outside the repo) before touching code. Claude Code → Devin Claude is always (2).
- The new worker first re-runs the checkpoint's test command and compares, then continues from the next step. Exactly one writer per worktree. Record a `handoff` ledger event (from, to, reason, SHA).

## 5. Observability
Wrap runs with `observer-run` where your launcher allows it; check coverage with `observer-check`. Ledger rows are written automatically by the wrapper; for runs not wrapped yet, keep appending the v8 ledger line.

## 6. Quota-exhaustion mode (owner, 2026-12-07; replaces the 2026-11-26 waiver)
When Codex, Devin and Anthropic are all under 15% weekly, the writer's route may use reserve 0. Cross-vendor review is NEVER waived automatically: when no other-family reviewer is available, `pick` exits 4 (`escalate_to_nho`) with each candidate, reason and quota left; send it to Nho, who decides (same-provider fresh-session review with ledger flag `independence_waived_quota`, or wait). Tests, CI and regression checks stay mandatory.

## 7. PixelForge specifics (owner, 2026-12-07)
- Workers already running keep running; never switch route mid-task. New tasks follow this addendum.
- MiniMax-M4 is chores and report glue only. Check `quota-gate --family minimax` before each chore batch; stay within its `daily_budget` (about 4% of the weekly pool per day right now). Repo truc-vot's M4 lock stays until the owner decides.
- Report compliance on your items: requested vs actual model, the gate decision, and any escalation to Nho.

## 8. Repository ownership and delegation (owner, 2026-12-07)
- Vesper owns local work on all files and repositories under `~/Document/playpark`. Yara owns work on all repositories under `~/Document/smartosc`. Other execution bots may work on repositories only under `~/Document/Personal`; this does not remove Studio's approved non-repository workspace.
- Nho acts for the owner: Nho may access and assign work in any repository. A delegate receives only the scope of its own bot, task and repository. Before reading content or dispatching, use the canonical project root and verify that any external worktree belongs to that repository in Orca. Missing or conflicting attribution means stop before sending content.
- Folder ownership does not grant access to new model providers, company accounts, Git identities or remote operations. Keep the existing provider restrictions, credentials, quota and review requirements. Do not use another bot's profile to pass the gate.

## 9. Claude lane hooks (2026-12-08)
For `--agent claude` dispatches, `bin/dispatch` creates the worktree, installs the test-guard hooks (project `.claude/settings.json` only), writes the scope file, then starts the worker. task.json MUST carry `scope`: the list of paths the worker may change (globs allowed). Missing scope = refused (exit 2). For read-only roles (review, verify) list the paths under review; an empty list is refused for now. The hooks block test weakening, out-of-scope edits, push/merge, git identity changes and AI trailers, and log flags to the ledger at handoff.


## 10. Follow-ups must go through the gate (2026-12-08)
`orca orchestration send` to a finished worker (or mail it reads only after its worker_done) starts a NEW task outside the gate. Never send new work that way. Questions and clarifications to a running worker are fine; any new or changed work after worker_done goes through `bin/dispatch` again (same `lineage`, `--worktree` = that worker's worktree). Output produced outside the gate is kept but marked `gate_not_run` on the item; no retroactive receipts.

## 11. When GPT is out (owner, 2026-12-08, live at conductor-v9 8549a9d)
- Family flip (e5028): when Codex is out for the week on every account AND Devin is below the writer reserve, implement/plan/debug/research/mechanical go to the Claude lane automatically (ledger `auto_family_flip`); owner-only flags still stop with exit 4. Back to GPT only at a task boundary.
- Review reserve (e4962): review/verify/security may use Devin's 15% reserve while Codex is out (entry in ~/.conductor/reserve-overrides.json, expires when Codex resets). Reviews stay other-family.
- Scope globs and the run checkpoint path (~/.conductor/checkpoints/<run>.md) work again in the Claude lane.
