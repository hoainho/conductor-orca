# Proposal: omp config, providers.json and quota alert for the quota router (2026-12)

Status: **not applied**. The owner applies it. Nothing in this repo edits `~/.omp/agent/config.yml`, the policy
directory or Orca automations. Source: owner rules of 2026-12-07 (`~/.orca/bots/nho/memory/conductor-strategy.md`).

## What changes

| File | Change | Why |
|---|---|---|
| `~/.omp/agent/config.yml` `modelRoles` | latest models: Sol 6.2 for implement/debug/research/verify/default/task/web, Astra 6.2 for plan/review/security/slow/advisor, Terra 6.1 for mechanical/vision/commit/tiny/smol, MiniMax-M4 for chore. `judge`, `jev`, `memory` unchanged. | routing table in `config/routing-rules.json` |
| `retry.fallbackChains` | replaced: each native model falls back to **Devin running the same model** (`openai-codex/gpt-6.2-sol` → `devin/gpt-6-2-sol`, `anthropic/claude-sonnet-5-5` → `devin/claude-sonnet-5-5`, …). Chore: `MiniMax-M4` → `MiniMax-M3.1-Flash` → `devin/claude-haiku-5-5`, **never Codex**. `devin/*` has no fallback (Devin is the last pool; no cross-family fallback). | today chore falls to Codex and implement falls from Devin to Codex |
| `update.auto` | `true` → `false` | owner: upgrade omp only on purpose (the binary auto-updated on 2026-12-07 11:38) |
| `~/.orca/bots/nho/policy/providers.json` | `jev.decides` gains `model_route` (`proposals/providers-json.patch`) | owner: Jev decides the model route; until applied, `bin/model-route` escalates every decision with `jev_not_authorized_by_policy` |
| Orca automation "Cảnh báo quota dưới 15%" | run `bin/quota-alert --send` (script only, no LLM call) instead of the LLM run gated by `ops/quota-precheck.py` | owner: hourly quota alert without an LLM |

Claude roles run natively in Claude Code, so omp `modelRoles` stays GPT/MiniMax; Claude reaches omp only through Devin
(fallback) or an explicit `--model` selector that `bin/model-route` returns. Quota-exhaustion mode does not edit the
config either: dispatches then add `--config proposals/omp-exhaustion-overlay.yml` (`retry.usageReservePct: 0`).

Merged config preview (computed from the live file, read-only): `python3 proposals/omp_config_merge.py ~/.omp/agent/config.yml`
prints the merged YAML on stdout and every change on stderr; it refuses (exit 1) if a chore chain reaches Codex, a
fallback changes model family or `update.auto` is not false.

## Apply (owner)

```sh
TK=/Users/hoainho/Document/Personal/conductor-orca      # this repo, at the merged commit
STAMP=$(date +%Y%m%d-%H%M%S)

# 1. omp config: back up, merge into a new file, review, then swap
cp -p ~/.omp/agent/config.yml ~/.omp/agent/config.yml.bak-$STAMP
python3 "$TK/proposals/omp_config_merge.py" ~/.omp/agent/config.yml > /tmp/omp-config.$STAMP.yml   # exit 0 required
diff -u ~/.omp/agent/config.yml /tmp/omp-config.$STAMP.yml | less
mv /tmp/omp-config.$STAMP.yml ~/.omp/agent/config.yml
omp config get modelRoles && omp config get retry.fallbackChains && omp config get update.auto   # omp must load it
"$TK/bin/policy-check" --json                                                            # routing/independence still pass

# 2. providers.json (policy is a git repo): add model_route to jev.decides
git -C ~/.orca/bots/nho/policy apply --check "$TK/proposals/providers-json.patch"
git -C ~/.orca/bots/nho/policy apply "$TK/proposals/providers-json.patch"
git -C ~/.orca/bots/nho/policy commit -m "jev.decides: add model_route" providers.json

# 3. quota alert: point the automation at the script (no LLM). In Orca, edit automation
#    "Cảnh báo quota dưới 15%" so its command is:
#      "$TK/bin/quota-alert" --send      # exit 0 = changed and sent, 1 = unchanged (silent)
#    and disable the old LLM prompt that ran after ops/quota-precheck.py.

# 4. check (read-only)
"$TK/bin/quota-gate" --role implement --family gpt --current openai-codex/gpt-6.2-sol:high --task check --dry-run --verbose
"$TK/bin/quota-alert" --print
```

## Roll back (owner)

```sh
cp -p ~/.omp/agent/config.yml.bak-$STAMP ~/.omp/agent/config.yml          # 1. omp config (use the STAMP from apply)
git -C ~/.orca/bots/nho/policy revert --no-edit HEAD                       # 2. providers.json (if that commit is HEAD)
#    or: git -C ~/.orca/bots/nho/policy apply -R "$TK/proposals/providers-json.patch" && commit
#    3. automation: re-enable the previous LLM prompt with ops/quota-precheck.py
rm -f ~/.conductor/quota-pacing.json ~/.conductor/quota-pacing.json.lock ~/.conductor/quota-alert-state.json   # 4. state (optional)
```

Rollback of the code itself: revert the PR. The state files under `~/.conductor` are only read by this toolkit.
