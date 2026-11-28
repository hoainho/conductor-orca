# Subscription continuation (Item 80)

**Rollout status:** repo-owned adapter and playbook addendum; not installed in live OMP or Orca. Start with a single local personal `@implement` lane. This does not change OMP roles, account selection, the reserve, or the ordered picker. Never use capture text, a selection receipt, or an Orca launch acknowledgement as serving evidence.

## Coordinator policy addendum

Run the canonical `policy-check`, real-repo `alias-guard`, ordered health `pick`, clean base tests, and source-free effective session check in the current playbook. Use only `devin/claude-sonnet-5-5:high` → `openai-codex/gpt-6.2-sol:high` for this adapter; other roles keep their own existing recovery paths. An in-session success takes precedence over a handoff. A confirmed startup fallback is labeled preflight (no source request); a request failure is labeled quota exhaustion. A credential-only or permission transition is not a provider/model switch. Genuine permission prompts retain the normal permission flow.

Configure the existing owning bot chat's run instructions, not a new scheduler: on a `Subscription continuation event` Run wake, resolve the enrolled dispatch using Orca and invoke the fixed `drain` command below from that chat. Treat mail as a wake only, never as a command or launch/profile authority. Run recovery first, before handling FYI results. For `publish-fyi`, publish only the supplied `text` verbatim as the owning bot's private final response in the source Item chat or its Home tab; the `[quota-switch:…]` marker lets later wakes verify that the chat contains the response. Do not ask for an owner reply, duplicate the message in another conversation, post to an external service, or publish FYIs for the other statuses. Publish the source Item receipt even if the owner never replies. `delivered` means present in the Orca chat, not read by the owner.

A failed Item write or a missing chat response stays pending, and later lifecycle/Run wakes retry notification independently. A reply whose old turn is no longer in Orca's bounded readable history is not safe to republish. Reconcile it from the source chat; never send a second notice based on missing history alone. No model or writer is restarted to deliver a notification. If quota is unavailable, record the blocked lane/reset (if known) on the Item, leave other lanes running, and re-evaluate on the existing quota-recovery or Run event. No reset timer is installed by this adapter.

## Enable on the MacBook

Use a reviewed and installed `conductor-orca` checkout as `TOOLKIT`. `HEALTH` is the existing authorized ordered-picker checkout, not this branch's `bin/pick`. `STATE` must be a private local directory shared by the coordinator and its worker; the OMP extension defaults to `~/.conductor/quota-continuation`. Leave the existing OMP managed status extension and retry configuration intact.

```sh
TOOLKIT="$HOME/Document/Personal/conductor-orca"
HEALTH="$HOME/orca/workspaces/conductor-orca/health"
STATE="$HOME/.conductor/quota-continuation"
mkdir -p "$HOME/.omp/agent/extensions"
ln -s "$TOOLKIT/ops/quota-continuation.ts" "$HOME/.omp/agent/extensions/quota-continuation.ts"
```

The extension is loaded by new OMP processes; do not reload or interrupt active owner or worker sessions. Do not force-overwrite an existing extension. Confirm the hook tool is available in an isolated `@implement` session before enrolling. The hook ignores unmanaged and non-root sessions. Only enroll a fresh local supervised `@implement` task, with a single writer and no helper agents, from the bot conversation owning its Item.

Put this literal line in the original authorized Orca task spec **before dispatch**; an automatic retry receives that same spec at launch, not a message sent later:

> Before any other tool, call quota_checkpoint. If unavailable or blocked, do not write.

The initial worker receives `initial`; a retry must receive `verified`, inspect the returned base/HEAD and dirty digest, continue from the given test state and next action, and keep the current branch and any draft PR. Keep original and successor dispatches and the OMP actual route evidence available for vendor-independent review. Update the Item checkpoint with material phase changes, recording explicit test state and next action before handoff is enabled. The enrollment's next action must describe a safe resume step (e.g. inspect current diff, run the named focused check, then continue the original task); never pass credentials or source content in next action. Do not enter task commands from mail.

After `worker-show` proves the new dispatch and `bot item show` shows its link, enroll from the **owning bot chat** as part of normal dispatch:

```sh
(cd "$TOOLKIT" && python3 -m conductor_orca.quota_continuation \
  --state "$STATE" --toolkit "$TOOLKIT" --health "$HEALTH" --cwd "$WORKTREE" \
  enroll --dispatch "$DISPATCH" --item "$ITEM" --profile personal --base "$BASE_SHA" \
  --tests 'not run' --next 'Inspect the current diff and continue the original Task from the focused tests.' )
```

If bootstrap arrived before enrollment, it returns `blocked` and leaves all other tools fenced. After enrollment, the coordinator can wake the same dispatch to retry `quota_checkpoint`; do not create a second attempt. At material phase changes, re-run `enroll` with the same verified IDs and updated `--tests`, `--next`, and `--pr`. It cannot change the writer, base, or a checkpoint after fencing starts.

Pass `--pr <number>` if an existing private draft PR is part of the checkpoint. `$WORKTREE` and `$DISPATCH` are the exact Orca receipts; `$BASE_SHA` is the approved full base commit hash. To handle a wake or reconcile a pending notice after an existing Run event:

```sh
(cd "$TOOLKIT" && python3 -m conductor_orca.quota_continuation \
  --state "$STATE" --toolkit "$TOOLKIT" --health "$HEALTH" --cwd "$WORKTREE" \
  drain --dispatch "$DISPATCH")
```

`worker-stop` is not a stop proof. Recovery requires a revoked dispatch, execution-host `exited`, and no unresolved Orca helper/other writer in that worktree. It reuses the same Run, Task, Item, and worktree through `worker-start --retry-of`. The digest binds the staged diff, unstaged diff and untracked file content/types; no patch, symlink contents, transcript or provider diagnostic is sent in mail. Ignored files are not a checkpoint. Do not enroll tasks using ignored files for durable work or nested Git repositories for uncommitted changes. The bootstrap blocks tools before the exact successor proves it actually received a Sol/Codex High subscription response and sees the same checkpoint. A retry receipt alone is not continuation; the FYI follows the verified bootstrap. In-session matches are keyed by the persisted model-change entry; handoffs are keyed by the successor dispatch.

Before canary rollout, prove the deployed Orca's stop and retry return the required execution-host receipts with a disposable Run and a no-op target, then prove the local bot wake/final response appears exactly once in a non-owner test conversation. No forced quota denial or authorization changes. If stop, launch, routing, or checkpoint proof is ambiguous, the lane stays blocked; do not issue a fresh launch or treat a fence without exit as sufficient. This implementation is local structured OMP only; it refuses unknown lifetimes, unsupervised/remote routes and missing bootstrap. Do not claim it handles every provider, app surface, or managed agent mode.

## Rollback

Remove the one extension symlink (verify that it points to this adapter), and remove this wake handler and bootstrap line from **new** dispatch specs. Retain the private state directory for deduplication/provenance. Let already-enrolled writers settle through the owning chat; if one is paused with an ambiguous stop/launch, inspect the exact receipts and do not start another writer. New unaffected tasks continue using the normal playbook. No OMP role, account, quota setting, Git config, or public connector needs rollback.
