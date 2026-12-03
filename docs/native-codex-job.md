# Native Codex implementation jobs

## Versioned policy

Set `implement_job_required` for a task profile whose implementation must use its named Orca item. Each profile needs its own active alias and profile record, declared repo, and permission to use `openai-codex` for implementation. A job selector pins one native Codex model. Ordinary profile selection is independent of job grants. Unbound legacy job records are refused.

Use `jobs.json` version 2 for each Orca item. An author slot lists the profiles with independent approval to use the named Git author. Every listed profile must belong to the declared company. Each item adds exactly one grant for an approved profile and reserves a separate worktree scope and Git directory. Multiple distinct items can reference the same slot. Keep the canonical email out of ordinary aliases, including any resolved `global` alias. The author slot supplies author and committer identity only.

Keep job metadata in a canonical, coordinator-owned private directory outside shared temp. Set `coordinator_root` to its canonical absolute path and put the policy directory beneath it. Both directories must be mode `0700`. The policy and offline profile use the same filesystem-identity checks for the worktree and its existing `.job-tmp` directory. Shared and per-user temp, coordinator overlap, and unavailable identities refuse the scope even when paths have different spellings. Git metadata must also stay outside coordinator storage and protected temp.

Job checks accept only a synthetic metadata file under `coordinator_root`, referenced by `metadata_fixture.path` and its SHA-256 digest. The loader compares item and worktree records from the file and never executes a runtime or calls a provider for a job comparison. A policy with `orca_runtime` refuses live verification. On the examined macOS installation the Orca launcher selects a packaged helper or Electron to run packaged JavaScript. The launcher digest cannot establish the trusted identity of the selected executable and its loaded code.

The invented fixture stores `kind: "synthetic_metadata"`, `items` keyed by UID, `worktrees` keyed by the worktree selector, and `conductor`, `quota`, and `worker_pages` observations. Use an empty key for the first worker page and each returned `nextCursor` verbatim for subsequent pages. Every page includes `workers` and `nextCursor`. An explicit null cursor ends the chain. Missing, malformed or repeated continuations and truncated terminal responses refuse capacity.

For a remote-backed grant, record the exact configured `origin` from `git -C "$WORKTREE" remote get-url --all origin`. The existing profile remote checks continue to apply. For a local-only grant, declare `"local_only": true` and omit `origin`. Configured remotes and legacy Git remote descriptors refuse the job. The alias guard checks both author and committer in the job's history. Local-only scope covers all of HEAD's history and accepts an unborn repository with zero refs.

Push and deploy flags describe the grant, with no push or deployment permission for local-only jobs. The job-mode pre-push check refuses. The existing installed hook runs the ordinary alias gate and does not consume a job grant. Remote-backed job identity supplies no permission to push through that hook. Process-level prevention of Git network activity and deployments through any tool requires the actual runtime containment reviewed below. There is no model launch at this revision.

This example uses two invented items, one grant per item, and a shared Git author.

```json
{
  "schema_version": 2,
  "coordinator_root": "/coordinator/private",
  "metadata_fixture": {
    "path": "/coordinator/private/invented-metadata.json",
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

Point `POLICY` at the private synthetic staging directory. The bot and sender flags are claims for comparison with policy and invented metadata. A fixture match does not verify a live item, worktree or caller.

```sh
POLICY_DIR="$POLICY" "$TOOLKIT/bin/policy-check" --json
POLICY_DIR="$POLICY" "$TOOLKIT/bin/alias-guard" "$PROFILE" "$WORKTREE" \
  --job "$ITEM" --bot "$BOT" --sender "$SENDER"
POLICY_DIR="$POLICY" "$TOOLKIT/bin/pick" "$PROFILE" implement --json \
  --job "$ITEM" --bot "$BOT" --sender "$SENDER" --worktree "$WORKTREE"
```

The picker consumes the complete worker cursor chain before using capacity. A positive native quota fixture requires exactly one provider report with measured finite fractions. Unknown or ambiguous quota refuses selection. The picker rechecks policy, fixture integrity, and Git identity after its comparisons. The result carries the item, selector, target fingerprint, observation time, `authenticated: false` and `launch_ready: false`. The ordinary non-job route also requires complete capacity pagination.

## Coordinator dry run

```sh
"$TOOLKIT/bin/native-codex-job" "$PROFILE" --dry-run \
  --policy "$POLICY" --job "$ITEM" --bot "$BOT" --sender "$SENDER" --worktree "$WORKTREE"
```

When a synthetic comparison passes, the command reports `target_compared: true`, `target_verified: false`, `authenticated: false`, and exits 2. A live runtime reference reports `trusted_orca_runtime_unavailable` before an Orca query. The normal invocation refuses before settings, policy, credentials, stdin, subprocesses, or networking. This revision contains no app-server or credential launch path.

Platform ownership needs two supported interfaces before dispatch. The first must verify the complete Orca execution chain from a coordinator-controlled installation, including the selected executable, interpreter or helper, loaded code and runtime endpoint. The second must supply an invocation-bound current request identifying the authenticated coordinator, item UID and number, owner bot, current chat and turn, and the independently approved profile and exact worktree. The launcher needs to verify freshness and replay protection, join the request to live records and approved policy, and recheck the canonical target before reading stdin. Stored item ownership and a launcher digest do not supply these interfaces.

The native model-tool runtime must also enforce confinement on every tool path, including the authorized worktree and its job-owned scratch, coordinator storage, all external temp paths, symlinks, network, and Git metadata. It needs a supported Git execution path within those limits. A future transport needs pinned provider, model, service tier and effort, continuous included-usage and reroute handling, a post-turn target and identity recheck, and a receipt bound to toolkit revision, item, target, model, session and time.

## Tests

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.test_item_jobs_cli tests.test_jobs_cli
```

The tracked CLI tests use invented policy and metadata records. Pure path tests cover equivalence, missing identity, scratch containment, and shared temp. Pagination fixtures cover complete chains, later-page capacity, missing and repeated cursors, and ambiguous termination. The launch refusal test holds stdin open without sending bytes and audits a normal refusal for file reads, subprocesses and sockets.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m tests.native_job_smoke \
  --codex "$PINNED_CODEX" --coordinator-root "$PRIVATE_COORDINATOR_ROOT"
```

The optional offline macOS canary uses `codex sandbox` with a disposable configuration and invented files. Its named profile allows minimal system reads and writes in the worktree and denies temp roots, coordinator storage, and networking. The earlier `d42e2db` runner evidence applies to that revision. This corrective round uses pure profile-construction tests and launches no native sandbox. Full model-tool containment and confined Git remain release prerequisites.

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
| L2 | Live job verification is refused. Synthetic comparisons load only digest-checked data. Platform ownership must supply a verifiable execution chain and invocation-bound runtime authorization. |
| L3, L4 | The unreachable app-server transport was removed. Future launch must verify effective sandbox, provider, billing, reroute and post-turn state. |
| L5 | Current receipts are metadata-only. Coordinator evidence records the reviewed revision and tree separately. A real turn receipt requires a verified runtime session. |
| L6 | Historical turn receipts are kept separate from the offline probe. |
| L7, L9 | The smoke uses the local sandbox command with an empty isolated home. The credential symlink and login path were removed. |
| L8 | Git startup failed in the offline profile. Supported confined Git execution remains unverified. |
