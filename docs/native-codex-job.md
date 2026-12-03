# Native Codex implementation jobs

The coordinator runs these gates from the personal toolkit checkout. Use the trusted policy checkout and the bot, sender, item, and target from the authenticated request envelope. The CLI accepts these fields from the coordinator process. Values copied from a task description do not authenticate a sender.

## Versioned policy

1. Keep each company's ordinary aliases and permissions in its own profile. Register each task repo in the matching profile's `repos` and set `implement_job_required` to `true` for the two task profiles. Each needs its own `openai-codex` provider permission and the provider policy must permit `implement`. Keep the canonical job email out of ordinary aliases, including the resolved `global` alias.
2. Add `jobs.json` to the policy checkout using schema version 1. The keys under `grants` are profile filenames without `.json`. A record needs exactly two active profiles from the same company as declared in their policy files. Each grant binds its own bot, authenticated sender, declared repo, origin, canonical worktree, and Git metadata directories. The selector is one native Codex model.
3. Record canonical paths from `git -C "$WORKTREE" rev-parse --path-format=absolute --show-toplevel --absolute-git-dir --git-common-dir`. Get the exact origin using `git -C "$WORKTREE" remote get-url --all origin` and the local Orca worktree record using `orca worktree show --worktree "path:$WORKTREE" --environment local --json`. Use the returned worktree ID prefixed with `id:`. For linked worktrees, preserve the separate Git directory and common directory.
4. Verify the policy and both grants before recording an approved configuration revision. Keep ordinary SSH, remote, GitHub, connector, memory, file, and provider grants in their existing authority. The job author applies only to effective author and committer identity and the branch or pushed commit authors under an explicit grant.

An invented record looks like this.

```json
{
  "schema_version": 1,
  "jobs": {
    "synthetic-135": {
      "git_author": {"name": "Invented Author", "email": "canonical@example.invalid"},
      "selector": "openai-codex/gpt-6.1-sol",
      "grants": {
        "company-a-one": {
          "bot": "Invented Bot One",
          "sender": "orca_session_id:synthetic-coordinator",
          "repo": "invented-one",
          "origin": "git@invented-one:company-a/example.git",
          "worktree": "/absolute/synthetic-one",
          "orca_worktree": "id:repo-one::/absolute/synthetic-one",
          "git_dir": "/absolute/synthetic-one/.git",
          "git_common_dir": "/absolute/synthetic-one/.git"
        },
        "company-a-two": {
          "bot": "Invented Bot Two",
          "sender": "orca_session_id:synthetic-coordinator",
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

```sh
POLICY_DIR="$POLICY" "$TOOLKIT/bin/policy-check" --json
POLICY_DIR="$POLICY" "$TOOLKIT/bin/alias-guard" "$PROFILE" "$WORKTREE" \
  --job "$ITEM" --bot "$BOT" --sender "$SENDER"
POLICY_DIR="$POLICY" "$TOOLKIT/bin/pick" "$PROFILE" implement --json \
  --job "$ITEM" --bot "$BOT" --sender "$SENDER" --worktree "$WORKTREE"
```

Use coordinator-owned observation commands and an approved personal OMP config for `pick`. It requires the existing Conductor and Orca capacity observations and limits its quota lookup to `openai-codex`. Proceed only on a selected receipt with the matching item and `launch: "native-codex-stdio"`. The ordinary implement route remains available to profiles that do not require a job grant.

## Coordinator launch

Create a private local settings file outside the worktree. Its keys are `schema_version` (1), `codex_binary`, `orca_binary`, `auth_file`, `account_email_sha256`, `workspace_sha256`, and `plan` (`"pro"`). Use canonical absolute paths to the approved native binaries and the approved personal ChatGPT login store. Set file mode `0600`. Pin the SHA-256 of the approved Orca account email (strip whitespace, case-fold, then encode as UTF-8) and the SHA-256 of its workspace account ID (UTF-8, unchanged). Obtain both from the approved Orca account record independently of the launcher response. Keep the settings file, fingerprints, and login store local.

```sh
"$TOOLKIT/bin/native-codex-job" "$PROFILE" \
  --policy "$POLICY" --settings "$SETTINGS" \
  --job "$ITEM" --bot "$BOT" --sender "$SENDER" --worktree "$WORKTREE" \
  < "$COORDINATOR_PROMPT"
```

The launcher starts one owned `codex app-server --listen stdio:// --strict-config -c 'forced_login_method="chatgpt"' -c 'model_provider="openai"'`. It matches the account and workspace, confirms included subscription usage, checks the effective provider and login settings, and starts an ephemeral thread with the exact job model and filesystem permission profile. It validates the Orca and Git target again before reading stdin. Add `--preflight-only` to verify through thread start without reading stdin or dispatching a model turn.

The isolated Codex home exposes the approved credential store only to the native app-server reader. Model shell processes receive a minimal environment. The named macOS sandbox profile grants minimal system reads, writes within the exact canonical worktree, and disabled network access. Apps, plugins, browser, computer tools, and several other optional tool surfaces are disabled. Its standard output carries a redacted receipt. On refusal or ambiguous delivery, stop the coordinator dispatch and inspect the receipt before any retry.

## Synthetic verification

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.test_jobs_cli
PYTHONDONTWRITEBYTECODE=1 python3 -m tests.native_job_smoke --settings "$SETTINGS"
```

The first command runs the real alias, policy, and picker CLIs against invented policy and observation fixtures. The second uses the installed native macOS sandbox and the approved personal subscription for a synthetic model turn. It creates disposable Git worktrees and resolves their local Orca records through a fixture. See [the redacted smoke receipts](examples/native-codex-job-smoke.jsonl). A live coordinator dispatch, real job configuration, and independent promotion review are separate integration steps.
