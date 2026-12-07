# Proposal: omp config, providers.json and quota alert for the quota router (2026-12)

Status: **not applied**. The owner applies it. Nothing in this repo edits `~/.omp/agent/config.yml`, the policy
directory or Orca automations. Source: owner rules of 2026-12-07 (`~/.orca/bots/nho/memory/conductor-strategy.md`).

## What changes

| File | Change | Why |
|---|---|---|
| `~/.omp/agent/config.yml` `modelRoles` | latest models: Sol 6.2 for implement/debug/research/verify/default/task/web, Astra 6.2 for plan/review/security/slow/advisor, Terra 6.1 for mechanical/vision/commit/tiny/smol, MiniMax-M4 for chore. `judge`, `jev`, `memory` unchanged. | routing table in `config/routing-rules.json` |
| `retry.fallbackChains` | chains keyed on `openai-codex`, `anthropic`, `minimax-code`, `devin` are replaced (each removal is listed by the merge); chains for other providers are kept. Each native model falls back to **Devin running the same model** (`openai-codex/gpt-6.2-sol` → `devin/gpt-6-2-sol`, `anthropic/claude-sonnet-5-5` → `devin/claude-sonnet-5-5`, …). Chore: `MiniMax-M4` → `devin/claude-haiku-5-5`, **never Codex**, and MiniMax is never a fallback target (`bin/policy-check` rule `minimax_fallback`). `devin/*` has no fallback (Devin is the last pool; no cross-family fallback). | today chore falls to Codex and implement falls from Devin to Codex |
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
config until the candidate passed the merge checks, `bin/policy-check` and `omp`'s own loader.

```sh
set -eu
umask 077
TK=/Users/hoainho/Document/Personal/conductor-orca      # this repo, at the merged commit
CFG=$HOME/.omp/agent/config.yml
POL=$HOME/.orca/bots/nho/policy
STAMP=$(date +%Y%m%d-%H%M%S)
BACKUP=$CFG.bak-$STAMP
echo "BACKUP=$BACKUP" > "$HOME/.conductor/quota-router-apply-$STAMP.env"   # keep for rollback

# 1. omp config: back up, build the candidate NEXT TO the live file (same filesystem, mode 0600), check, then swap
cp -p "$CFG" "$BACKUP"
CANDIDATE=$(mktemp "$CFG.candidate.XXXXXX")                         # created 0600 by mktemp, never in /tmp
python3 "$TK/proposals/omp_config_merge.py" "$CFG" > "$CANDIDATE"   # exit 1 on any rule violation: stop
OMP_CONFIG="$CANDIDATE" "$TK/bin/policy-check" --json              # must print "verdict": "pass" and exit 0
diff -u "$CFG" "$CANDIDATE" || true                                 # review the change
chmod --reference="$CFG" "$CANDIDATE" 2>/dev/null || chmod 600 "$CANDIDATE"
mv -f "$CANDIDATE" "$CFG"                                           # atomic rename on the same filesystem
omp config get modelRoles >/dev/null && omp config get retry.fallbackChains >/dev/null \
  && test "$(omp config get update.auto)" = false                   # omp loads it; else roll back (below)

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
