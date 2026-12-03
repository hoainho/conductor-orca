# Native Codex implementation jobs

## Versioned policy

Set `implement_job_required` for a task profile whose implementation must use its named Orca item. Each profile needs its own active alias and profile record, declared repo, and permission to use `openai-codex` for implementation. A job selector pins one native Codex model. Ordinary profile selection is independent of job grants. Unbound legacy job records are refused.

Use `jobs.json` version 2 for each Orca item. An author slot lists the profiles with independent approval to use the named Git author. Every listed profile must belong to the declared company. Each item adds exactly one grant for an approved profile and reserves a separate worktree scope and Git directory. Multiple distinct items can reference the same slot. Keep the canonical email out of ordinary aliases, including any resolved `global` alias. The author slot supplies author and committer identity only.

Keep job authority in a canonical, coordinator-owned private directory outside shared temp. Set `coordinator_root` to its canonical absolute path and put the policy directory beneath it. Both directories must be mode `0700`. Keep the authority outside every job worktree and Git metadata directory. Stage a fresh copy for review and leave any existing deployment untouched. The offline containment profile explicitly denies the coordinator root.

Set `orca_runtime.executable` to the canonical path of the trusted Orca executable and `orca_runtime.sha256` to its verified SHA-256 digest. Keep the binary outside job-writable scope and shared temp. The item, worktree, and job capacity queries check the pin before executing it with a minimal environment. A missing or stale pin refuses job authority. Have the coordinator review the binary and its digest after upgrades.

Pin the Orca item UID, owner bot ID, and chat ID from `orca bot item show "$ITEM_UID" --environment local --json`. Pin the exact item number as the job key and the corresponding `orca_session_id:<chat-id>` as the grant's sender claim. Cross-check the declared repo with `orca worktree show --worktree "path:$WORKTREE" --environment local --json` and prefix its worktree ID with `id:`. Record canonical paths from `git -C "$WORKTREE" rev-parse --path-format=absolute --show-toplevel --absolute-git-dir --git-common-dir`.

For a remote-backed grant, record the exact configured `origin` from `git -C "$WORKTREE" remote get-url --all origin`. The existing profile remote checks continue to apply. For a local-only grant, declare `"local_only": true` and omit `origin`. Configured remotes and legacy Git remote descriptors refuse the job. The alias guard checks both author and committer in the job's history. Local-only scope covers all of HEAD's history and accepts an unborn repository with zero refs.

Push and deploy flags describe the grant, with no push or deployment permission for local-only jobs. The job-mode pre-push check refuses. The existing installed hook runs the ordinary alias gate and does not consume a job grant. Remote-backed job identity supplies no permission to push through that hook. Process-level prevention of Git network activity and deployments through any tool requires the actual runtime containment reviewed below. There is no model launch at this revision.

This example uses two invented items, one grant per item, and a shared Git author.

```json
{
  "schema_version": 2,
  "coordinator_root": "/coordinator/private",
  "orca_runtime": {
    "executable": "/coordinator/bin/orca",
    "sha256": "0000000000000000000000000000000000000000000000000000000000000000"
  },
  "author_slots": {
    "company-a-author": {
      "company": "company-a",
      "profiles": ["company-a-one", "company-a-two"],
      "git_author": {"name": "Invented Author", "email": "canonical@example.invalid"}
    }
  },
  "jobs": {
    "41": {
      "author_slot": "company-a-author",
      "selector": "openai-codex/gpt-6.1-sol",
      "item_ref": {
        "uid": "a0000000-0000-4000-8000-000000000041",
        "bot_id": "b0000000-0000-4000-8000-000000000041",
        "chat_id": "c0000000-0000-4000-8000-000000000041"
      },
      "grants": {
        "company-a-one": {
          "bot": "Invented Bot One",
          "sender": "orca_session_id:c0000000-0000-4000-8000-000000000041",
          "repo": "invented-one",
          "local_only": true,
          "worktree": "/absolute/synthetic-one",
          "orca_worktree": "id:repo-one::/absolute/synthetic-one",
          "git_dir": "/absolute/synthetic-one/.git",
          "git_common_dir": "/absolute/synthetic-one/.git"
        }
      }
    },
    "42": {
      "author_slot": "company-a-author",
      "selector": "openai-codex/gpt-6.1-sol",
      "item_ref": {
        "uid": "a0000000-0000-4000-8000-000000000042",
        "bot_id": "b0000000-0000-4000-8000-000000000042",
        "chat_id": "c0000000-0000-4000-8000-000000000042"
      },
      "grants": {
        "company-a-two": {
          "bot": "Invented Bot Two",
          "sender": "orca_session_id:c0000000-0000-4000-8000-000000000042",
          "repo": "invented-two",
          "origin": "git@invented-two:company-a/example.git",
          "worktree": "/absolute/synthetic-two",
          "orca_worktree": "id:repo-two::/absolute/synthetic-two",
          "git_dir": "/absolute/synthetic-two/.git",
          "git_common_dir": "/absolute/synthetic-two/.git"
        }
      }
    }
  }
}
```

## Staging checks

Point `POLICY` at the private staging directory. The bot and sender flags are claims for comparison with policy and live metadata. The checks verify the item owner and chat and the exact registered repository and worktree. Review the redacted results before any promotion.

```sh
POLICY_DIR="$POLICY" "$TOOLKIT/bin/policy-check" --json
POLICY_DIR="$POLICY" "$TOOLKIT/bin/alias-guard" "$PROFILE" "$WORKTREE" \
  --job "$ITEM" --bot "$BOT" --sender "$SENDER"
POLICY_DIR="$POLICY" "$TOOLKIT/bin/pick" "$PROFILE" implement --json \
  --job "$ITEM" --bot "$BOT" --sender "$SENDER" --worktree "$WORKTREE"
```

The picker applies Conductor and pinned Orca capacity observations. A positive native quota observation requires exactly one provider report with measured finite fractions. Unknown or ambiguous quota refuses selection. The picker rechecks policy, Orca target, and Git identity after its observations. A selected job is a metadata receipt with the item, selector, target fingerprint, observation time, and `launch_ready: false`. Quota observation gives no session-specific subscription or billing assurance.

## Coordinator dry run

```sh
"$TOOLKIT/bin/native-codex-job" "$PROFILE" --dry-run \
  --policy "$POLICY" --job "$ITEM" --bot "$BOT" --sender "$SENDER" --worktree "$WORKTREE"
```

When policy and target checks pass, the command reports `target_verified: true`, `launch_gate: "authenticated_orca_request_unavailable"`, and exits 2. The normal invocation refuses before settings, policy, credentials, stdin, subprocesses, or networking. This revision contains no app-server or credential launch path.

To enable dispatch, Orca must supply a verifiable, invocation-bound current request through a trusted runtime channel. It must identify the authenticated coordinator, item UID and number, owner bot, current chat and turn, and the independently approved profile and exact local worktree. The launcher needs to verify freshness and replay protection, join the request to live Orca records and approved policy, and recheck the canonical target before reading stdin. Host sign-in and stored item ownership can be checked today. The available metadata commands do not supply the invocation-bound request.

The native model-tool runtime must also enforce confinement on every tool path, including the authorized worktree and its job-owned scratch, coordinator storage, all external temp paths, symlinks, network, and Git metadata. It needs a supported Git execution path within those limits. A future transport needs pinned provider, model, service tier and effort, continuous included-usage and reroute handling, a post-turn target and identity recheck, and a receipt bound to toolkit revision, item, target, model, session and time.

## Tests

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.test_item_jobs_cli tests.test_jobs_cli
```

The tracked CLI tests use invented policy and runtime records. The launch refusal test holds stdin open without sending bytes and audits a normal refusal for file reads, subprocesses and sockets.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m tests.native_job_smoke \
  --codex "$PINNED_CODEX" --coordinator-root "$PRIVATE_COORDINATOR_ROOT"
```

The offline macOS canary uses `codex sandbox` with a disposable configuration. It exercises read and write permissions using only invented files. Its named profile allows minimal system reads and writes in the worktree, places scratch there, and explicitly denies shared and per-user temp, coordinator storage, and network access. The canary starts no app-server and uses no login. Its evidence covers the local command runner. Full model-tool containment remains unverified, and Git startup failed under the tested profile.

The [historical synthetic receipts](examples/native-codex-job-smoke.jsonl) apply to commit `7d1797186`. Use current offline and metadata-only receipts for this revision.

## Independent review disposition

| Finding | Disposition |
| --- | --- |
| G1 | Job history checks both author and committer for local, remote-backed and job-mode push observations. |
| G2 | Distinct item UIDs, non-overlapping worktrees and unique per-worktree Git directories are required. |
| G3 | Local-only grants refuse legacy descriptors in both the Git directory and common directory. |
| G4 | Legacy unbound jobs are refused. Version 2 jobs require an Orca item and explicit author slot. |
| G5 | The job check and receipt deny local-only push/deploy authority. Existing ordinary hooks are untouched. Actual enforcement on all model tool paths remains a release prerequisite. |
| G6 | Missing or ambiguous native quota evidence refuses job selection. |
| L1 | New authority staging is private and outside shared temp. Explicit denies passed an offline native probe. Full model-tool containment remains a blocker. |
| L2 | Every job Orca query checks the coordinator executable pin, including worker counts. |
| L3, L4 | The unreachable app-server transport was removed. Future launch must verify effective sandbox, provider, billing, reroute and post-turn state. |
| L5 | Current receipts are metadata-only. Coordinator evidence records the reviewed revision and tree separately. A real turn receipt requires a verified runtime session. |
| L6 | Historical turn receipts are kept separate from the offline probe. |
| L7, L9 | The smoke uses the local sandbox command with an empty isolated home. The credential symlink and login path were removed. |
| L8 | Git startup failed in the offline profile. Supported confined Git execution remains unverified. |
