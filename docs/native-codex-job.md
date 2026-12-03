# Native Codex implementation jobs

## Versioned policy

Set `implement_job_required` for a task profile whose implementation must use its named Orca item. Each profile needs its own active alias and profile record, declared repo, and permission to use `openai-codex` for implementation. A job selector pins one native Codex model. The normal policy checks still apply to version 1 records and profiles without the job requirement.

Use `jobs.json` version 2 for each new Orca item. An author slot lists the profiles with independent approval to use the named Git author. Every listed profile must belong to the declared company. Each item adds exactly one grant for an approved profile. Multiple distinct items can reference the same slot. Keep the canonical email out of ordinary aliases, including any resolved `global` alias. The author slot supplies author and committer identity only.

Pin the Orca item UID, owner bot ID, and chat ID from `orca bot item show "$ITEM_UID" --environment local --json`. Pin the exact item number as the job key and the corresponding `orca_session_id:<chat-id>` as the grant's sender claim. Cross-check the declared repo with `orca worktree show --worktree "path:$WORKTREE" --environment local --json` and prefix its worktree ID with `id:`. Record canonical paths from `git -C "$WORKTREE" rev-parse --path-format=absolute --show-toplevel --absolute-git-dir --git-common-dir`.

For a remote-backed grant, record the exact configured `origin` from `git -C "$WORKTREE" remote get-url --all origin`. The existing profile remote checks continue to apply. For a local-only grant, declare `"local_only": true` and omit `origin`. Any configured remote refuses the job. The grant carries no push or deployment permission. In a local-only repository the alias guard checks every commit reachable from HEAD, or zero commits for an unborn repository with no refs.

This example uses two invented items, one grant per item, and a shared Git author.

```json
{
  "schema_version": 2,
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

The picker still applies Conductor and Orca capacity observations and its native Codex quota check. In a rehearsal use synthetic observations and retain the real item and target metadata checks. A selected job reports `launch_ready: false` until the authenticated launch interface is available.

## Coordinator dry run

```sh
"$TOOLKIT/bin/native-codex-job" "$PROFILE" --dry-run \
  --policy "$POLICY" --job "$ITEM" --bot "$BOT" --sender "$SENDER" --worktree "$WORKTREE"
```

When policy and target checks pass, the command reports `target_verified: true`, `launch_gate: "authenticated_orca_request_unavailable"`, and exits 2. It uses no credential settings, app-server, or prompt input. The normal launch command refuses at the same gate before loading settings or reading stdin.

To enable dispatch, Orca must supply a verifiable, invocation-bound current request through a trusted runtime channel. It must identify the authenticated coordinator, item UID and number, owner bot, current chat and turn, and the independently approved profile and exact local worktree. The launcher needs to verify freshness and replay protection, join the request to live Orca item and worktree records and the coordinator-owned policy, and recheck the canonical Git target before consuming the prompt. Host sign-in and stored item ownership can be checked today. The available metadata commands do not supply the invocation-bound request.

## Tests

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.test_item_jobs_cli tests.test_jobs_cli
```

The tests exercise the actual CLI entry points with invented policy and runtime records. The launch refusal test holds stdin open without sending bytes. The optional macOS component smoke in `tests.native_job_smoke` checks a native sandbox and the CLI refusal without requesting a model turn. The [historical synthetic receipts](examples/native-codex-job-smoke.jsonl) record the transport exercise on `7d1797186` before the authenticated launch gate was added.
