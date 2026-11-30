# conductor-orca

A small set of command-line gates that sit around AI coding workers run by Orca (the multi-agent workspace) and omp (the agent runtime). A person or a bot (the *conductor*) runs these commands before handing a task to a worker and again when the worker says it is done. Each command answers "may this proceed?" with an exit code you can script against. Models propose work and evidence; exit codes decide.

## What this repo does, and does not do

| This repo does | This repo does not |
|---|---|
| Validate your policy files (providers, roles, profiles, identity ownership) | Create worktrees, start workers or run models. Orca starts workers; omp runs the model inside them |
| Pick a model selector for a role, using policy, vendor independence, blocked providers, worker capacity and quota | Merge, push or open pull requests for you |
| Check that a worktree uses only its profile's Git identity (email, remotes, commit authors) | Store, read or print API keys or logins |
| Check a worker's report against the task spec: evidence per criterion, files in scope, no removed tests | Decide acceptance on its own. A person or bot reads the exit codes and decides |
| Optionally append a provenance-stamped ledger line and export metadata-only spans to a local collector | Run anything on a schedule. Nothing here starts itself, except a Git `pre-push` hook and omp TTSR rules, and only if you install them |

Side effects, complete list: `bin/ledger-append` appends to a ledger file; `bin/jev-ask` appends to a call log and makes a best-effort metadata span to a loopback collector; `bin/new-profile --apply` writes a profile; `bin/install-pre-push` writes one hook file; `bin/ledger-span` posts spans to a loopback collector. Every other command only reads.

**Who it is for:** operators (or their bots) who run several AI workers across separate profiles, for example personal and company work, and need hard boundaries between them.

**Where to start:**

1. Run the [offline quickstart](#offline-quickstart). It takes a few seconds and needs no account.
2. Read [the architecture picture](#architecture) and then the [worked example](#worked-example-from-request-to-accepted-change).
3. Before real use, read [Real use: credentials stay in your login system](#real-use-credentials-stay-in-your-login-system) and [Best practices](#best-practices).
4. For the data contracts, see [`docs/architecture.md`](docs/architecture.md) and [`schemas/`](schemas/).

## Offline quickstart

**Run from:** the root of your clone of this repository.

**Prerequisites:** Python 3 (tested with 3.12), Git, PyYAML (`pip install pyyaml`), and bash, zsh or dash. No account, key, network, Orca, omp or Docker is needed.

**Input:** only the files under [`tests/fixtures/`](tests/fixtures/). The "tools" it talks to are the stand-ins `tests/fixtures/bin/fake-conductor`, `fake-orca` and `fake-omp`, which print fixed JSON. No model is called and no worker is dispatched.

**Safety:** the block runs in a subshell, so pasting it into an open terminal leaves no variables behind and a failure does not close your terminal. It uses a temporary Git config and temporary directory (deleted on exit); it does not touch your real policy, Git config or home directory.

`expect_exit N "label" command...` runs a command and requires exactly exit code `N`. Successes must exit 0. Deliberate refusals must exit exactly 2, so a refusal that unexpectedly succeeds is also a failure. Any mismatch prints the command output and ends the whole block with exit 1.

```sh
(
set -eu
S="$(mktemp -d)"
trap 'rm -rf "$S"' EXIT
expect_exit() {
  want=$1; label=$2; shift 2; rc=0
  "$@" >"$S/out" 2>&1 || rc=$?
  if [ "$rc" -ne "$want" ]; then
    echo "FAIL: $label: exit $rc, expected $want" >&2
    sed 's/^/    /' "$S/out" >&2
    exit 1
  fi
  echo "ok   exit $rc  $label"
}

F="$PWD/tests/fixtures"
export POLICY_DIR="$F/policy" OMP_CONFIG="$F/omp.yml" ALIASES_JSON="$F/policy/aliases.json"
export CONDUCTOR="$F/bin/fake-conductor" ORCA="$F/bin/fake-orca" OMP="$F/bin/fake-omp"

expect_exit 0 "policy is valid" bin/policy-check --json
expect_exit 0 "implementer selected" bin/pick personal implement
expect_exit 0 "reviewer selected, different vendor" bin/pick personal review --against anthropic/claude-sonnet-5-5
expect_exit 2 "review refused without --against" bin/pick personal review
expect_exit 0 "worker report accepted" bin/report-check "$F/worker-report.json" "$F/task-spec.yaml"

printf '[user]\n\tname = demo\n\temail = demo@example.invalid\n' > "$S/gitconfig"
export GIT_CONFIG_GLOBAL="$S/gitconfig" GIT_CONFIG_NOSYSTEM=1
R="$S/repo"
git init -q -b main "$R"
git -C "$R" remote add origin https://github.com/acme/demo.git
git -C "$R" commit -q --allow-empty -m init
expect_exit 0 "identity matches profile" bin/alias-guard personal "$R"
git -C "$R" remote set-url origin https://github.com/other/demo.git
expect_exit 2 "foreign remote refused" bin/alias-guard personal "$R"

export ORCA_LEDGER="$S/ledger.jsonl"
expect_exit 0 "ledger line appended (temp file)" bin/ledger-append "$F/ledger-record.json"
echo "PASS: every check behaved as expected"
)
```

**Expected result:** eight `ok` lines, then `PASS: every check behaved as expected`, and exit code 0 for the whole block (check with `echo $?` right after pasting). The two refusals print nothing themselves; they are counted as successes because they exited 2. A broken step prints `FAIL: <label>: exit X, expected Y` plus the command output on stderr and the block exits 1.

```text
ok   exit 0  policy is valid
ok   exit 0  implementer selected
ok   exit 0  reviewer selected, different vendor
ok   exit 2  review refused without --against
ok   exit 0  worker report accepted
ok   exit 0  identity matches profile
ok   exit 2  foreign remote refused
ok   exit 0  ledger line appended (temp file)
PASS: every check behaved as expected
```

The full unit-test suite (about 10 seconds; Git is real but runs in scratch repositories, everything else is faked):

```sh
python3 -I -m unittest discover -s tests -t .
```

### When something is missing

| Symptom | Cause | What to do |
|---|---|---|
| `policy-check` prints `"verdict": "error"` and exits 3 (`cannot load policy directory`); `pick` exits 2 with the same message | `POLICY_DIR` points nowhere or lacks `providers.json` / `aliases.json` | Point `POLICY_DIR` at a complete policy directory. To try things out, use `tests/fixtures/policy` |
| `pick`: `omp modelRoles has no selector for role X` (exit 2); `policy-check`: `role_unmapped` | The omp config has no route for that role | Add `modelRoles.<role>` to the omp config (`OMP_CONFIG`) and re-run `policy-check` |
| `pick`: `omp usage failed` or `conductor status failed` (exit 2) | No quota or identity data: omp or `conductor.py` is not installed, not signed in, or failing | Sign in inside that tool itself (never paste a key here). To stay offline, point `OMP`, `CONDUCTOR`, `ORCA` at the `fake-*` stand-ins as above |
| `pick`: `unknown profile` (exit 2) | No `profiles/<name>.json` | `bin/new-profile <name> --bot NAME --root DIR` (dry run by default), then have the policy owner assign providers and identity |
| `pick` exits 3 | Total or per-provider worker capacity (`limits`) is full | Wait for a worker to finish, or raise `limits` in policy |
| `pick`: `no allowed selector` (exit 2) | Every candidate is outside the profile, blocked, quota-exhausted or the same vendor as `--against` | Read the per-candidate reasons in the message and fix the cause in policy or conductor state |
| `alias-guard`: `cannot determine default branch` (exit 3) | The scratch repo has no `main` branch or commit | Create the first commit on `main`, as the block does |
| `alias-guard` exits 2 | Remote or email does not belong to the profile | Fix the remote or email named in the message (it also names the profile that owns a foreign alias). Do not change Git config to get around it |
| Python reports PyYAML is required | PyYAML is not installed | `pip install pyyaml` |

## Architecture

```mermaid
flowchart TB
  who(["Operator or bot<br/>types each command"])
  pol[("Policy + omp config<br/>files, read-only")]
  rt[("Runtime, queried live:<br/>conductor.py, orca, omp usage")]
  A["1 alias-guard"]
  B["2 policy-check"]
  C["3 pick"]
  W["4 Worker<br/>started by Orca,<br/>run by omp,<br/>outside this repo"]
  D["5 report-check"]
  E["6 pick review<br/>--against"]
  L["Optional: ledger-append,<br/>ledger-span by hand,<br/>Collector + Phoenix"]

  who --> A --> B --> C -.-> W -.-> D --> E
  pol --> A
  pol --> B
  pol --> C
  rt --> C
  who -.-> L
```

How to read it: one narrow column so it fits small screens. Numbers 1-6 are the **recommended order**, not an order the code enforces. Solid arrows mean "reads data" or "next command"; dotted arrows mean a manual or optional step. If your viewer cannot render Mermaid, here is the same picture in words:

- **A person or bot types every `bin/*` command.** Nothing runs them in the background. The only exceptions are a Git `pre-push` hook (written by `bin/install-pre-push`) and omp TTSR rules, and only if you installed them.
- **Policy is files; runtime is live state.** `policy-check` and `pick` read the policy directory and the omp config (`modelRoles`, fallbacks). `alias-guard` reads `aliases.json` and Git. `pick` additionally asks three live sources: `conductor.py status --json` (a separate conductor repository), `orca orchestration worker-list` and `omp usage --json`.
- **Starting the worker is outside this repo.** No command here creates a worker. The operator reads the `pick` result and starts the worker through Orca/omp. The worker returns a report JSON plus Git changes, which `report-check` checks.
- **Review:** `pick <profile> review --against <model that implemented>` selects a model from a different vendor.
- **Optional parts:** `ledger-append` appends one JSON line to a local ledger file. `ledger-span` (manual, no schedule) reads the ledger and sends metadata-only spans to a loopback Collector; the Collector and Phoenix run in Docker on your machine ([`docs/observability.md`](docs/observability.md)). Everything else works without them.
- **Advisory, not in the picture:** `jev-ask` and `context-pack` call Jev through `conductor.py judge` and (for `context-pack`) a local nano-brain. Their output is a hint. The deciding gates are the exit codes of `policy-check`, `alias-guard` and `report-check`.

### Local setup versus this repository

| | Local setup (your machine) | This repository (your clone) |
|---|---|---|
| What | your real policy, omp config, `conductor.py`, Orca, ledger, Docker | `bin/`, `conductor_orca/`, `schemas/`, `tests/`, docs |
| In the clone? | No | Yes |
| Use it for | real runs ([Real use](#real-use-credentials-stay-in-your-login-system)) | offline trials with fixtures ([Offline quickstart](#offline-quickstart)) |

### Status of related changes (as recorded when this README was written)

| Topic | Status |
|---|---|
| The tools described in this README | In this repository's `main` branch |
| `limits.*` equal to `0` | Two layers behave differently. The **picker** on `main` already reads `0` as "unlimited" for each comparison, so `bin/pick` still runs with a 0/0 policy. The **providers schema** on `main` requires `limits.*` of at least 1, so `bin/policy-check` (the preflight) rejects a 0/0 policy with exit 2. A `main` clone therefore does **not** accept 0/0 at preflight. Stricter integer handling for `0` (the picker refuses non-integer or negative limits and the schema permits 0) exists only on a local branch or checkout and is **not** in `main` |
| Automatic quota hand-off and a health digest | Draft work on separate branches. **Not** merged and **not** ready for release; this README does not document how to use them |
| `conductor.py` | Belongs to a separate conductor repository; its own limit defaults may differ from this toolkit's. See that repository's README |

## Worked example: from request to accepted change

An illustrative request, matching the task spec in the fixtures: *"Add a new gate module to `conductor-orca` with a unit test that is shown failing first and then passing."* Every output below was produced from the fixtures in [`tests/fixtures/`](tests/fixtures/), so the repo-runnable steps can be replayed offline. Step 4 needs Orca and omp installed and signed in; it is marked **external**. Steps marked *repo-runnable* use only this clone.

For each step: **Who acts**, **Input**, **You see**.

### 0. Write the task brief and acceptance criteria

- **Who acts:** operator or bot.
- **Input:** the request, plus the files that may change.
- **You see:** a task spec ([`tests/fixtures/task-spec.yaml`](tests/fixtures/task-spec.yaml), contract in [`schemas/task-spec.schema.json`](schemas/task-spec.schema.json)):

  ```yaml
  task: add the fixture gate
  profile: personal
  repo: conductor-orca
  role: implement
  files_in_scope: [conductor_orca/example.py, tests/test_example.py]
  criteria:
    - id: C1
      text: unit behavior is proved red then green
      level: unit
      test: python3 -m unittest tests.test_example
  ```

  The criteria are what the worker must prove and what `report-check` will check later. `files_in_scope` is the fence.

### 1. Profile and Git identity (repo-runnable)

- **Who acts:** operator or bot, running `bin/alias-guard personal <worktree>`.
- **Input:** the profile name, the worktree to be used, and `aliases.json` in the policy directory. The profile owns its email(s), SSH aliases and remote prefixes; a new profile starts with null identity and refuses everything until the owner fills it in (`bin/new-profile` is a dry run unless you pass `--apply`).
- **You see:** exit 0 and `"verdict": "pass"` when remotes, effective email and branch authors all belong to the profile. A refusal is exit 2 with the reason:

  ```text
  "verdict": "refused"
  "reason": "remote origin is not under any remote_prefixes or ssh_aliases of personal"
  ```

  A refusal is a stop, not a warning: fix the remote or email, never the Git config.

### 2. Validate policy (repo-runnable)

- **Who acts:** operator or bot, running `bin/policy-check`.
- **Input:** the policy directory (`POLICY_DIR`) and the omp config (`OMP_CONFIG`).
- **You see:** exit 0 and `"verdict": "pass"`. Failures are exit 2 with stable codes such as `role_unmapped` (omp has no route for a role the profile needs). An unreadable policy directory is exit 3. Do not dispatch while this fails.

### 3. Select the implementer (repo-runnable with fixtures)

- **Who acts:** operator or bot, running `bin/pick personal implement`.
- **Input:** the profile, the role, policy, the omp `modelRoles` and fallbacks, and three live reads: conductor status, Orca workers and omp quota.
- **You see:** a selector and the reasons:

  ```text
  anthropic/claude-sonnet-5-5:high
  - role implement resolved from omp modelRoles and fallbacks
  - selected anthropic with remaining=0.800 reset=2000.0; running=0/4, provider=0/2
  ```

  The primary route in the fixture is another provider, but `pick` also weighs fallbacks and quota and chose the candidate with the most quota left. Refusals: exit 2 when no candidate is allowed (for example every provider is blocked), exit 3 when worker capacity is full (`pick: worker capacity reached: 4/4 total`). Neither is a selector, so do not dispatch.

### 4. Start the worker (**external**: Orca and omp)

- **Who acts:** operator or bot calls Orca. **Orca** creates or reuses the worktree and terminal and records the dispatch; **omp** runs the agent loop with the chosen model inside that terminal. This repo does neither.
- **Input:** the task spec and the selector from step 3, for example `orca orchestration worker-start --spec-file task-spec.yaml --worktree <selector> --agent <agent> --model <model id>`. Exact flags depend on your Orca version: see `orca orchestration worker-start --help`.
- **You see:** a dispatch the worker reports back on. Keep one writer per worktree. Optional omp TTSR rules in `rules/ttsr/` give the worker early warnings; they are advisory.

### 5. Hand-off: tests, report, review (repo-runnable)

- **What changes hands:** the worker returns a report JSON ([`tests/fixtures/worker-report.json`](tests/fixtures/worker-report.json)) and commits in its worktree. The conductor runs `bin/report-check report.json task-spec.yaml --worktree <path> --base <SHA>` against that exact commit.
- **You see:** exit 0 and `"verdict": "pass"` when each criterion has failing-then-passing evidence, changes stay in scope and no test was weakened. Otherwise exit 2 with codes, for example:

  ```text
  "code": "file_out_of_scope"   changed file README.md is outside files_in_scope
  "code": "red_not_failing"     unit criterion C1 lacks non-zero red evidence
  ```

### 6. Fix and review, versus acceptance

- **Fix loop:** a failing `report-check` goes back to the **same** worker in the **same** worktree with the exact error codes. The worker adds a new commit and a new report; you re-run `report-check` on the new exact SHA. Do not hand the fix to a second writer on that worktree.
- **Independent review (repo-runnable):** `bin/pick personal review --against anthropic/claude-sonnet-5-5` (the model that actually implemented) returns a model of a different vendor:

  ```text
  openai-codex/gpt-6-astra:high
  - model vendor openai is independent from anthropic
  ```

  Without `--against`, or with an unrecognised model, `pick` refuses with exit 2. The reviewer gets the exact SHA that passed `report-check` and judges the diff against the criteria.
- **Acceptance is a person's or bot's decision**, not a tool's: `report-check` passing means "evidence is present and in scope", and the reviewer's verdict means "the change is sound". Merging happens outside this repo.

### 7. Record the evidence (optional, repo-runnable)

- **Who acts:** operator or bot, running `bin/ledger-append record.json`.
- **Input:** one record ([`tests/fixtures/ledger-record.json`](tests/fixtures/ledger-record.json)) with `outcome` (`accepted`, `send_back`, `failed`, ...), the requested and actual model, and the review result.
- **You see:** the same record stamped with the schema version, the policy commit, the playbook version and a hash of the omp `modelRoles`, appended to the ledger file (`ORCA_LEDGER`, default under `~/.conductor/`). Record the send-back rounds as well as the final acceptance so you can later measure them. Exporting these records to a local Phoenix is a separate, manual, optional step ([`docs/observability.md`](docs/observability.md)).

## Real use: credentials stay in your login system

A real run needs components that live **on your machine, not in this clone**: your policy directory, your omp config, `conductor.py` (a separate repository), the Orca CLI and omp. This repo cannot promise to work on a clone that lacks those CLIs.

```sh
export POLICY_DIR=<your-policy-directory>    # providers.json, aliases.json, profiles/, playbook.md
export CONDUCTOR=<path-to>/conductor.py      # only if it differs from the default in conductor_orca/common.py
bin/policy-check
bin/pick <profile> implement
```

- **Credentials never pass through this repo.** The toolkit does not read, accept or print keys. Quota and sign-in belong to omp, Orca and `conductor.py`, each using its own login system. `bin/jev-ask` only calls `conductor.py judge`; `conductor.py` fetches and masks the TypeSafe key itself. Do not paste keys into a task spec, report, ledger line, issue or commit.
- **Defaults and overrides.** Default locations of the policy, omp config, `conductor.py` and ledger are in `conductor_orca/common.py`; each has an environment override (`POLICY_DIR`, `OMP_CONFIG`, `CONDUCTOR`, `ORCA_LEDGER`, `ALIASES_JSON`, `JEV_LOG`, `NANO_BRAIN_URL`).
- **Do not paste real ledgers, logs or quota into docs or issues.** Use the fixtures or a redacted copy.

## Best practices

Each rule comes from a way this workflow actually goes wrong.

- **One writer per worktree.** Two writers on one worktree produce commits that mix unrelated edits, and tools that attribute changes to a session can no longer say whose lines are whose. Give each writer its own worktree; send fixes back to the same writer.
- **Pin an exact SHA for tests and for independent review.** A branch name moves, and amending a commit changes its SHA. Run `report-check --base` and hand the reviewer the full SHA; if you amend, say so and re-run both.
- **Make roles, quota and blocked routes explicit.** `pick` can only choose among routes your omp config and policy define; a missing `modelRoles` entry is a refusal, and a provider blocked by the conductor is skipped, not retried. Review and verify must name the actual implementer with `--against`.
- **A refusal is not success.** Exit 2 and exit 3 mean "do not proceed". In scripts, assert the exact exit code you expect: a command that should refuse but returns 0 is as wrong as one that fails unexpectedly, and `cmd || true` or a trailing `echo` can hide both.
- **Keep fixture evidence and real evidence apart.** Fixtures prove the tools behave; they say nothing about your live quota, policy or workers. Label which one an output came from, and never present a fixture run as a real one.
- **Credentials never appear in examples or outgoing commits.** Use placeholders, a temporary home directory and a temporary Git identity for trials. Scan the diff and every commit you intend to send before sharing it, and share only counts and locations of any hit, never the value.
- **Treat advisory output as advice.** Jev answers and TTSR warnings can inform a decision; only `alias-guard`, `policy-check` and `report-check` gate one.

## Observability (optional)

Ledger records and Jev calls can send metadata (never content) to a Collector running in Docker on loopback, viewable in a local Phoenix. This is **optional**: without it all gates still work. Conceptually, the ledger is a local JSONL file and Phoenix keeps its data in SQLite on a Docker volume on your machine. Which sources are ingested (omp, Jev, ledger) and which are not (`judge.log`, `events.log`), the filtering policy and the run instructions are in [`docs/observability.md`](docs/observability.md) (see also [Run it](docs/observability.md#run-it) and [Ledger export](docs/observability.md#ledger-export-binledger-span)). `bin/ledger-span` must be run by hand; nothing schedules it.

## Tool reference

### Architecture gates

- `bin/policy-check [--json]` validates the policy schemas, unique alias ownership, role/provider routing, model-vendor independence and the rule that MiniMax serves only `chore`. `POLICY_DIR` and `OMP_CONFIG` override where it reads; it never writes policy. Exit 0 pass, 2 policy errors, 3 policy unreadable.
- `bin/pick <profile> <role> [--against provider/model] [--json]` chooses a selector from the omp role and fallback chain after applying policy, model-vendor independence, conductor blocks, Orca/conductor capacity and omp quota. `review` and `verify` require `--against` to name exactly one recognised model that actually implemented. Exit 2: no permitted selector; exit 3: capacity full. Unknown quota is usable but ranks below candidates with positive quota.
- `bin/report-check <report.json> <spec.yaml> [--worktree PATH --base SHA]` enforces per-criterion evidence, scope and no removed tests. With `--worktree` it also inspects committed, staged, unstaged and untracked changes for scope drift and test weakening without modifying your index. Exit 0 pass, 2 fail, 3 unreadable input.
- `bin/ledger-append [record.json|-]` validates, stamps (schema, policy commit, playbook version, model-role hash) and appends one line to `ORCA_LEDGER` (default `~/.conductor/orca-ledger.jsonl`). `POLICY_DIR` must be a Git repository so the commit can be read.
- `bin/new-profile <name> --bot NAME --root DIR [--apply]` is a dry run by default. `--apply` writes only the profile, a null identity entry and the root directory; it prints, but never runs, the NanoBrain and `orca bot create --offer` commands.

### `bin/alias-guard <profile> <worktree> [--pre-push]`

Deterministic identity check against `aliases.json` (`ALIASES_JSON` overrides). JSON on stdout; exit **0** pass, **2** refused, **3** config error.

1. every remote URL (fetch and push) starts with one of the profile's `remote_prefixes` or uses one of its `ssh_aliases`;
2. the effective `git config user.email` is in `git_emails` (`"global"` means `git config --global user.email`);
3. every commit author on the branch since the merge-base with the default branch (`origin/HEAD`, `origin/main|master`, `main|master`) is allowed;
4. an alias that belongs to another profile is refused and the message names the owner; an unassigned SSH alias is refused without an owner.

A profile whose fields are `null` refuses everything. It runs read-only Git commands only. `--pre-push` is the Git hook mode: it reads Git's ref lines on stdin and checks only the commits being pushed plus the push URL.

`bin/install-pre-push <worktree> [--profile P] [--force]` writes `<hooks>/pre-push`, which runs `alias-guard "${CONDUCTOR_PROFILE:-P}" <worktree> --pre-push "$@"` (and fails closed if there is no profile). It never edits Git config and refuses to overwrite an existing hook. This repo does **not** install the hook anywhere; it is tested on scratch repositories only.

### `bin/jev-ask`: a Jev call with a log

A thin wrapper around `conductor.py judge` (same question schema as `playbook.md`). It needs a real, signed-in `conductor.py`, so it is **not** part of the offline quickstart.

```sh
bin/jev-ask --profile <profile> --item 12 --purpose lane \
  --questions '{"lane":{"type":"choice","criteria":{"tiny":"one-line change","normal":"a feature"}}}' \
  --state '{"task":"fix typo in README"}'
```

- Prints the Jev answer JSON. Appends one versioned line per call to `~/.conductor/judge.log` (`JEV_LOG` overrides): `{schema_version, ts, profile, item, purpose, questions, answers, confidence, latency_s, tokens}`. Failed calls are logged too, with `error`.
- It never touches the TypeSafe key (`conductor.py` fetches and masks it). Exit 0 ok, 1 TypeSafe error (short reason on stderr), 2 bad input.
- Schemas verified against the live API: `choice` = `criteria` object; `noul` = `instructions`; **`score` = `criteria` is a _list_ of labels** (`score` is then an index in `0..len-1`).
- `conductor.py judge` truncates its output at 4000 characters, so keep a call to about 6 score questions or fewer.
- `CONDUCTOR=<path>` overrides the `conductor.py` location.

### `bin/context-pack <profile> <repo-name> --task <spec.md> [--files a,b] [--max-bytes 4096] [--item N]`

Builds a Markdown context pack for a worker spec from the local nano-brain HTTP API (`http://localhost:3101/api/v1`, `NANO_BRAIN_URL` overrides; read-only calls).

- The workspace is the repo's `nano_brain_workspace` from `profiles/<profile>.json`, resolved against `GET /workspaces` (name or hash). Orca worktree paths are never used.
- It gathers items tagged `company:<company>` and `company:all` (decisions, lessons), past sessions (`session_context`) for the repo name and task keywords, and `symbols` plus `graph/impact` for `--files`.
- Jev scores every hit with a `score` question (not / somewhat / highly relevant, normalised to 0..1, 6 hits per call). It keeps hits >= 0.5, best first, up to `--max-bytes` (a hard limit).
- If the workspace is not registered, nano-brain is down or Jev fails, the pack says so and exits 0 (on Jev failure, hits stay in search order, unscored).
- nano-brain quirk: `/query` ignores `tags` while `/search` honours them, so tagged recall is done per keyword over `/search`.
- If the registered workspace is a parent directory containing the repo, the pack uses it and says so plainly. A real run is in [`docs/examples/context-pack-showcase.md`](docs/examples/context-pack-showcase.md).

### `rules/ttsr/*.md`: omp TTSR question rules

`test-guard`, `evidence-guard`, `scope-guard`, `danger-guard`, `alias-guard`, `nanobrain-first`. Each has a cheap regex `condition` (pre-filter), a `scope`, a `question` and the feedback text injected into the worker. They are **early warnings**; the real gates are `bin/alias-guard`, `bin/policy-check` and `bin/report-check`.

How omp runs them (verified):

- A rule with a `question` is judged at runtime by the `judge` role. With `ttsr.judge=auto` (the default) it is judged **only when `modelRoles.judge` resolves to a native TypeSafe Jev model**; otherwise the question is not judged and the rule does not fire. Check `modelRoles.judge` in your omp config.
- `omp ttsr test` never calls the judge: it only shows whether the regex pre-filter and scope matched (`matched.regex`). That is why every rule has a `condition`; the question is validated separately with Jev ([`scripts/validate_ttsr.py`](scripts/validate_ttsr.py)).
- `--config` is a flag of the main `omp` command and goes **before** the subcommand; `ttsr test` and `config get` ignore the overlay, while a real run (`omp --config ... -p ...`) honours it.
- Run-only overlay: [`config/jev-judge-overlay.yml`](config/jev-judge-overlay.yml) sets `modelRoles.judge: "typesafe/jev-latest"`. Use `omp --config <path-to-repo>/config/jev-judge-overlay.yml ...`.

Where omp discovers rules (not installed by this repo):

| Level | Location | Use |
|---|---|---|
| Project | `<repo>/.omp/rules/*.md` (also `.agent/rules`, `.agents/rules`, walking up from the cwd) | rules for one repo or Orca worktree; copy or symlink into the worker's worktree |
| Global | `~/.omp/agent/rules/*.md` (the agent dir; also `~/.agent/rules`) | every omp run of that user |

Project-level discovery was confirmed live (`omp ttsr list` and a real run in a scratch repo with `.omp/rules/`); the global path comes from omp's loader and was deliberately not tested, to avoid touching `~/.omp`.

Install (when approved): `mkdir -p ~/.omp/agent/rules && cp rules/ttsr/*.md ~/.omp/agent/rules/`, then set `modelRoles.judge` to `typesafe/jev-latest`. Per worker: `cp rules/ttsr/*.md <worktree>/.omp/rules/` and start omp with `--config <path>/config/jev-judge-overlay.yml`. Check with `omp ttsr list`. Disable one rule with `ttsr.disabledRules`.

Limits: the judge only sees what omp feeds it (the reply or tool call). `alias-guard` works best when the profile fields (`git_emails`, `ssh_aliases`, `remote_prefixes`) appear in the worker's context; `scope-guard` needs the file list in the spec; `nanobrain-first` can only see what is in the stream.

Validation evidence: [`docs/examples/ttsr-validation.txt`](docs/examples/ttsr-validation.txt) (19 cases: prefilter by `omp ttsr test` plus the question by Jev).

## Who calls what

| Who | When | Call |
|---|---|---|
| Company bot | playbook Jev checkpoints (lane, role, verdict parse, flaky CI) | `bin/jev-ask --profile <company> --item <n> --purpose <checkpoint> --questions ... --state ...` |
| Company bot | step 2, recall and context pack | `bin/context-pack <profile> <repo> --task <spec.md> --files a,b > pack.md`, then paste into the worker spec |
| Company bot | step 5 and step 9, identity | `bin/alias-guard <profile> <worktree>`; non-zero blocks dispatch or the PR |
| Bot or worker | once per worktree | `bin/install-pre-push <worktree> --profile <profile>` (blocks a push with a foreign email or remote) |
| omp worker | every reply and tool call | the TTSR rules, judged by Jev through the `judge` role (**runs by itself** once you install the rules; this toolkit does not call it) |

## Measured Jev cost (live runs on 2026-11-23; reference only)

| Purpose | Calls | Latency (s) mean / median / max | Input tokens | Output tokens |
|---|---|---|---|---|
| `context-pack-score` (4-6 score questions each) | 6 | 0.36 / 0.35 / 0.44 | ~1290 | ~79 |
| `ttsr-validate` (1 noul question each) | 57 | 0.38 / 0.36 / 0.64 | ~374 | ~20 |
| All | 63 | 0.37 / 0.36 / 0.64 (p90 0.44) | ~461 | ~26 |

A context pack costs about 3 Jev calls (about 1 s total) plus about 1.5 s of nano-brain queries. Calibration seen in validation: `noul` returned 0.77-0.99 for violations and 0.03-0.26 for clean cases; one `alias-guard` negative scored 0.64-0.68 until the profile was written in the field format (`remote_prefixes=[...]`), so keep that format in specs.

## Related documents

- [`docs/architecture.md`](docs/architecture.md): layers, versioned contracts, model selection, extension points, change process.
- [`docs/observability.md`](docs/observability.md): Collector, Phoenix, metadata filtering policy, ledger export.
- [`schemas/`](schemas/): the seven JSON Schemas of contract version 1.
- [`tests/fixtures/`](tests/fixtures/): the sample policy, omp config, task spec, report and ledger record used above.
