# Proposal: omp config, providers.json and quota alert for the quota router (2026-12)

Status: **not applied**. The owner applies it. Nothing in this repo edits `~/.omp/agent/config.yml`, the policy
directory or Orca automations. Source: owner rules of 2026-12-07 (`~/.orca/bots/nho/memory/conductor-strategy.md`).

## What changes

| File | Change | Why |
|---|---|---|
| `~/.omp/agent/config.yml` `modelRoles` | latest models: Sol 6.2 for implement/debug/research/verify/default/task/web, Astra 6.2 for plan/review/security/slow/advisor, Terra 6.1 for mechanical/vision/commit/tiny/smol, MiniMax-M4 for chore. `judge`, `jev`, `memory` unchanged. | routing table in `config/routing-rules.json` |
| `retry.fallbackChains` | only chains that conflict with the managed ones (same model, or a glob such as `openai-codex/*` that matches one) are removed and listed; chains for other models and role keys are kept. Each native model falls back to **Devin running the same model** (`openai-codex/gpt-6.2-sol` → `devin/gpt-6-2-sol`, `anthropic/claude-sonnet-5-5` → `devin/claude-sonnet-5-5`, …). Chore in omp: `MiniMax-M4` → `devin/claude-haiku-5-5`, **never Codex**; MiniMax is never an omp fallback target (`bin/policy-check` rule `minimax_fallback`, because omp chains are not role-specific). The `M4 → M3.1 Flash` step lives in the role-aware gate instead: `bin/quota-gate --role chore --model-error` on M4 returns `minimax-code/MiniMax-M3.1-Flash` (same pool), a pool-level block (`--rate-limited`, quota) goes to Haiku. `devin/*` has no fallback (Devin is the last pool; no cross-family fallback). | today chore falls to Codex and implement falls from Devin to Codex |
| `update.auto` | `true` → `false` | owner: upgrade omp only on purpose (the binary auto-updated on 2026-12-07 11:38) |
| `~/.orca/bots/nho/policy/providers.json` | `jev.decides` gains `model_route` (`proposals/providers-json.patch`) | owner: Jev decides the model route; until applied, `bin/model-route` escalates every decision with `jev_not_authorized_by_policy` |
| Orca automation "Cảnh báo quota dưới 15%" | run `bin/quota-alert --send` (script only, no LLM call) instead of the LLM run gated by `ops/quota-precheck.py` | owner: hourly quota alert without an LLM |

Claude roles run natively in Claude Code, so omp `modelRoles` stays GPT/MiniMax; Claude reaches omp only through Devin
(fallback) or an explicit `--model` selector that `bin/model-route` returns. Quota-exhaustion mode does not edit the
config either: dispatches then add `--config proposals/omp-exhaustion-overlay.yml` (`retry.usageReservePct: 0`).

Merged config preview (computed from the live file, read-only): `python3 proposals/omp_config_merge.py ~/.omp/agent/config.yml`
prints the merged YAML on stdout and every change on stderr; it refuses (exit 1) if a chore chain reaches Codex,
MiniMax is a fallback target, a fallback changes model family or `update.auto` is not false. Checked on 2026-12-07
against a copy of the live config: `OMP_CONFIG=<candidate> bin/policy-check --json` → `pass`, exit 0.

`bin/pick` ranks by most remaining quota; after rollout, dispatchers that want the gate's order (native first, Devin
as fallback) call `bin/pick --chain-order` or follow `bin/quota-gate`.

## Apply (owner)

Run in one `zsh`/`bash` session, top to bottom. Every step stops on error (`set -eu`); nothing touches the live
config until the candidate passed the merge checks, `bin/policy-check` and `omp`'s own loader
(`proposals/apply-omp-config.sh`, tested with a failing and a passing `omp` in `tests/test_quota_review2.py`).

```sh
set -eu
umask 077
TK=/Users/hoainho/Document/Personal/conductor-orca      # this repo, at the merged commit
POL=$HOME/.orca/bots/nho/policy

# 1. omp config: every check runs BEFORE the swap (merge rules, bin/policy-check, then omp itself in a clean cwd with
#    HOME and PI_CODING_AGENT_DIR set to a throw-away dir holding only the candidate: `omp config path` must be that
#    dir and modelRoles / retry.fallbackChains / update.auto as loaded by omp must equal the candidate); the script
#    stops at the first failure and leaves the live config untouched.
"$TK/proposals/apply-omp-config.sh"                                 # prints the backup path and the rollback record
STAMP=$(ls -t "$HOME"/.conductor/quota-router-apply-*.env | head -1 | sed 's/.*apply-\(.*\)\.env/\1/')

# 2. providers.json (policy is a git repo): add model_route to jev.decides; remember the commit
git -C "$POL" apply --check "$TK/proposals/providers-json.patch"
git -C "$POL" apply "$TK/proposals/providers-json.patch"
git -C "$POL" commit -m "jev.decides: add model_route" providers.json
echo "POLICY_SHA=$(git -C "$POL" rev-parse HEAD)" >> "$HOME/.conductor/quota-router-apply-$STAMP.env"
"$TK/bin/policy-check" --json                                       # live policy + live config: pass

# 3. quota alert: in Orca, edit automation "Cảnh báo quota dưới 15%" so it runs only
#      "$TK/bin/quota-alert" --send      # 0 changed and delivered, 1 unchanged (silent), 5 not delivered (retries)
#    and disable the old LLM prompt that ran after ops/quota-precheck.py.

# 4. check (read-only)
"$TK/bin/quota-gate" --role implement --family gpt --current openai-codex/gpt-6.2-sol:high --task check --dry-run --verbose
"$TK/bin/quota-alert" --print
```

## §2. Playbook snippet: resume escalation or apply an owner override

Bots start work with `dispatch`, never direct `worker-start`. Low confidence or a Jev deviation alone uses the table default; the ledger retains the reasons and Jev's original choice. No message to Nho. Quota fallback to the same model on Devin, virtual-day rotation, and wait/checkpoint do not need approval, including when the task carries `pools_low`.

Exit 10 means correct the profile, repo, or worktree. Exit 2 means correct the route inputs or policy. Exit 11 (`needs_split`) means no eligible model fits the context; split the task. Ask the owner on your bot's own item (`needs-you`) only when `escalate_to: owner` requests a grantable decision (high risk or one of the `tags` `new_permission`, `prod`, `waive_review`), or when the repair budget is spent and the owner must decide whether to stop or re-scope. Do not ask Nho for a route or use `--approver nho`. Only the owner can override exit 0. Use `id:<repo-id>` for `$REPO`. Pass `$WORKTREE` explicitly when recording: `id:<repo-id>::<path>`, `new-child`, or `new-top-level`. Keep both files unchanged when using a receipt.

For an implementation repair, reuse the original task `id` and advance `send_backs` once per send-back, to a maximum of three repair rounds. The table selects Opus in rounds 2 and 3. Do not reset the count or repeat a round: wait/checkpoint and quota handoff do not start a new round. A receipt cannot extend the repair budget.

```sh
# Bot: initial quota-gated dispatch
"$TK/bin/dispatch" --profile "$PROFILE" --item "$ITEM" --task-json "$TASK_JSON" --spec-file "$SPEC" \
  --repo "$REPO" --worktree "$WORKTREE"

# To audit Jev's route without starting a worker, use this instead:
"$TK/bin/model-route" --task "$TASK_JSON" --profile "$PROFILE" --item "$ITEM"

# After the owner comments on this item, verify the binding before claiming that event.
"$TK/bin/route-decision" record --task "$TASK_JSON" --profile "$PROFILE" --item "$ITEM" \
  --repo "$REPO" --worktree "$WORKTREE" --spec-file "$SPEC" --selector "$SELECTOR" \
  --approver owner --owner-ref "$OWNER_EVENT" --reason "$REASON" --dry-run

# Record the same binding, including for an approved exit-0 override. Set DECISION_ID from JSON .id.
"$TK/bin/route-decision" record --task "$TASK_JSON" --profile "$PROFILE" --item "$ITEM" \
  --repo "$REPO" --worktree "$WORKTREE" --spec-file "$SPEC" --selector "$SELECTOR" \
  --approver owner --owner-ref "$OWNER_EVENT" --reason "$REASON"

# Bot: resume using the returned decision ID and selector
"$TK/bin/dispatch" --profile "$PROFILE" --item "$ITEM" --task-json "$TASK_JSON" --spec-file "$SPEC" \
  --repo "$REPO" --worktree "$WORKTREE" --decision "$DECISION_ID" --selector "$SELECTOR"
```

Exit 5 means wait/checkpoint; exit 6 means exhausted. Do not request a routing receipt for either. Exit 9 means the receipt was refused: inspect the diagnostic and never bypass `dispatch`. Exit 7 means inspect Orca before retrying. Only a `review` task tagged `waive_review` with an owner receipt may launch a same-family reviewer in a new session. It cannot skip the review or override scope, preflight, provider permissions or quota. The ledger records `independence_waived_quota: true`. An already-recorded owner event cannot be reused, even if its legacy receipt lacks a worktree.

## Roll back (owner)

```sh
set -eu
. "$HOME/.conductor/quota-router-apply-<STAMP>.env"               # BACKUP and POLICY_SHA written by Apply
cp -p "$BACKUP" "$HOME/.omp/agent/config.yml"                     # 1. omp config, byte for byte, mode kept
POL=$HOME/.orca/bots/nho/policy                                    # 2. providers.json: revert exactly that commit
git -C "$POL" revert --no-edit "$POLICY_SHA"
#    3. automation: disable the quota-alert run, re-enable the previous LLM prompt with ops/quota-precheck.py
#    4. state (optional): only when no quota-gate/quota-alert is running, remove the state files but not the locks:
#       rm -f ~/.conductor/quota-pacing.json ~/.conductor/quota-alert-state.json
```

Rollback of the code itself: revert the PR. The state files under `~/.conductor` are only read by this toolkit.
