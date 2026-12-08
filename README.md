# conductor-orca

Orca-side toolkit for the owner's conductor: Jev checkpoints, nano-brain context packs, an identity (alias) guard, and Jev-judged omp TTSR rules for workers.
Policy lives in `~/.orca/bots/nho/policy` (`playbook.md`, `providers.json`, `aliases.json`, `profiles/`). Everything here is read-only against that policy, nano-brain, git config and omp config.

Tests: `python3 -I -m unittest discover -s tests -t .` (Jev, nano-brain and git are mocked or scratch repos).

Architecture and contract versioning: [`docs/architecture.md`](docs/architecture.md).

## Tools

### Architecture gates

- `bin/policy-check [--json]` validates the policy schemas, unique alias ownership, role/provider routing, vendor independence and the MiniMax-only-for-chore rule. `POLICY_DIR` and `OMP_CONFIG` override fixture locations; it never writes policy.
- `bin/pick <profile> <role> [--against provider/model] [--json]` chooses a selector from omp roles/fallbacks after policy, model-vendor independence, conductor blocks, Orca/conductor capacity and omp quota checks. Review and verify require `--against` to name one recognized actual implementer model. Exit 2 means no permitted selector; exit 3 means worker slots are the blocker; exit 4 lists the candidates when freeing a slot still would not provide an independent reviewer/verifier.
- `bin/report-check <report.json> <spec.yaml> [--worktree PATH --base SHA]` enforces criterion evidence, scope (the same `files_in_scope` matcher as the Claude hooks: exact paths and `*`/`**`/`?` patterns) and no removed tests. With a worktree it checks committed, staged, unstaged and untracked changes for undeclared scope drift and test weakening without modifying the caller's index.
- `bin/ledger-append [record.json|-]` stamps a valid ledger line with schema/policy/playbook/model-role provenance and appends it to `ORCA_LEDGER` (default `~/.conductor/orca-ledger.jsonl`).
- `bin/new-profile <name> --bot NAME --root DIR [--apply]` is a dry run by default. Apply writes only the profile, a null identity entry and the root directory; it prints but never executes the NanoBrain and `orca bot create --offer` commands.

### Quota router: `bin/quota-gate`, `bin/quota-alert`, `bin/model-route`
Owner rules of 2026-12-07 (`~/.orca/bots/nho/memory/conductor-strategy.md`); data in `config/routing-rules.json` (`ROUTING_RULES` overrides). No LLM call except `model-route` (one Jev call).

- `bin/quota-gate --role R --family claude|gpt|minimax --current SELECTOR --task ID [--boundary] [--rate-limited] [--context-tokens N] [--usage-file F] [--dry-run] [--no-notify] [--verbose]` prints the shared quota decision JSON (schema 1: `action` continue|handoff|wait|rotate_day|exhausted, `target`, `reason`, `virtual_day`, `pools`, `notify_nho`). It reads `omp usage --json` like `pick`, per pool and per account (Anthropic 5h + 7d + the separate Fable 7d bucket as pool `anthropic-fable`; Codex and Devin 7d per account; MiniMax 5h + 7d). Codex accounts are labelled from their identity (A=hoainho.work, B=hoangtam.le), never from row order; A then B serve before Devin. Several credentials of one provider without a stable id (account id, email, credential id) are never told apart by row order: the pool quota is their mean, and the pool is usable only if ONE row is free on both the weekly and the 5h window; when the set of anonymous rows changes, `used_today` is unknown (`null`) for the rest of the day instead of a difference of two means. MiniMax selectors and `--family minimax` are refused for any role but `chore` before any decision or state change (exit 2).
  - Daily threshold per account = (left − 0.15) ÷ days to that account's reset (minus the virtual days opened in its current period); unknown reset → no threshold. `used_today` sums each account's drops since the (virtual) day started; a missing reading keeps the baseline, a reset starts only that account's new period. State: `~/.conductor/quota-pacing.json` (`QUOTA_STATE`, schema 2), atomic write (exclusive temp, fsync, 0600, rename) under `quota-pacing.json.lock`.
  - Native → Devin same model when an account's 5h window is ≥ 85%, the daily threshold is reached, weekly left is strictly < 15%, or `--rate-limited` (429, honoured even without telemetry). Fable checks both its own bucket and the shared Anthropic limits. A task never returns to native mid-task: on Devin trouble it waits (checkpoint); native again only at a task boundary. Candidates come from one builder shared with the routing table and `model-route` (`routing.candidates`: native, same-pool alternates, Devin; each must hold the context within `min(pool, model)`; Devin 272K, Haiku 100K): too big → stay native (flagged), wait, or `needs_split`. Fable needs one Anthropic account free on both its shared and its Fable bucket. Devin over its own daily threshold mid-task → `wait` (checkpoint), unless the sweep is on. Selectors outside the table are refused (exit 2). Chore: MiniMax-M4 → M3.1 Flash (same pool, only with `--model-error`, an M4-specific failure) → devin Claude Haiku 5.5 (pool blocked), never Codex.
  - Devin sweep: one Devin account with `0 < reset − now ≤ 36 h` and > 30% left latches the sweep for that account and that reset (it stays through 30%); when that account starts a new period or cannot serve, the other accounts are considered again. New Claude/GPT tasks start on Devin.
  - Virtual day (owner rule 07/12, after the PR #5 review): rotate when every pool that can serve the waiting request is spent for the day: GPT → Codex A/B and Devin; Claude → Anthropic (plus Fable for a Fable plan) and Devin; chore → MiniMax and Devin Haiku. Pools that cannot serve it never block it; incomplete telemetry of one that can (a missing account, ambiguous anonymous credentials) is no evidence. One global `virtual_day += 1` per rotation (one notice id `rotate:<day>:<n>`), thresholds recomputed per account, rules re-run. The new day is tried first with the waiting request itself (429, model error, boundary, context, sweep) and committed only if that request then runs on new budget; an empty day (budget 0 at the reserve, or a run that would only stay native unfunded) changes nothing and sends nothing. Quota-exhaustion mode: the pool quota (mean over accounts) of Anthropic, Codex and Devin is strictly under 15% (complete telemetry needed); reserve 0 for the writer route, quota never grants an independence waiver, tests still required; it ends as soon as one pool provably has ≥ 15%. `exhausted` only when all three are at 0; one family blocked is `wait`.
  - Notices to bot Nho (`orca orchestration send --to bot:Nho --type status --subject "Xoay ngày ảo <n>" --body-file … --json`) are queued in the state with a stable id that is also the last line of the body (idempotency key) and handled under the lock: the notice is written `in_flight` before the send; delivered → done; explicit rejection (`ok:false`) → retried next run; unknown result (timeout, lost ACK, or a run that died while `in_flight`) → `unconfirmed`, never resent. Exit 0 decision, 2 bad input, 3 no usage, 5 decision printed but a notice is rejected or unconfirmed. `--dry-run` writes and sends nothing. Live transcript: `docs/examples/quota-gate-dry-run.txt`.
  - Reserve override (owner decision, item 201 event e4962): review, verify and security may use the Devin weekly reserve; writer roles and other pools never can. `bin/reserve-override add --pool devin --roles review,verify,security --floor 0.0 --expires 2026-12-10T07:00:00Z --while-exhausted openai-codex --item 201 --event e4962`, `bin/reserve-override list` (shows whether each entry is valid, unexpired and backed by the owner comment; the Codex condition is judged at decision time), `bin/reserve-override remove --item 201 --event e4962`. Entries live in `~/.conductor/reserve-overrides.json` (0600; `RESERVE_OVERRIDES`, or `--file` for the CLI; by default it sits next to the quota state file). The gate applies an entry only when the file is a regular 0600 file of the current user, the entry is well formed (`floor` from 0 up to but not including 0.15), unexpired, matches the role, has `pool` `devin`, and `orca bot item show <item>` (all pages, `--after`) still returns that event as an owner comment; otherwise it warns on stderr and ignores it. `while_exhausted` is mandatory and must be `openai-codex`: the override applies only while Codex A and B are both out for the week (each reported with its weekly window empty; inside the 15% reserve is not out) and no known account is missing. A 5-hour block, a rate-limit flag with weekly quota left, a missing reading, or a Devin account reported without a weekly number (unknown, not absent) keeps the reserve. Expiry and removal are re-checked after the quota lock is taken. Normal pacing decides first: the override is tried only when the step would `wait`. It lifts the weekly limit down to `floor` and stops when the floor is reached; the floor lives only in that decision, never in the quota state. An account on or inside the reserve (15.0% left or less) has no daily threshold (the daily budget is what lies above the reserve); the 5h window, 429, context limits and pacing above the reserve are unchanged. A decision that ran on it carries `reserve_override: "<item>/<event>"`, and `dispatch` copies that into the ledger row. The check proves who wrote the comment, not what it says: whoever adds the entry must pick the comment that grants it. `bin/pick` does not read this file.
  - Automatic family flip while GPT is out (owner decision, item 238 event e5028): when Codex A and B are both out for the week (weekly window empty; inside the 15% reserve is not out) AND every Devin account is reported under the writer's reserve, `quota-gate` adds `gpt_out` (weekly evidence per account, no emails) to its `wait` for a GPT `implement`, `plan`, `debug`, `research` or `mechanical` step. `dispatch` then runs that new task on Claude without an owner route decision: Sonnet, Opus for L tier or hard work (`hard`, `ambiguous`, `cross_module_refactor`, sent back twice); plans take Fable when the table calls them architectural, else Sonnet. The ledger row carries `auto_family_flip: true`, `flipped_from` and `quota_evidence`. A 5-hour block, a 429, a missing account, an account reported without a weekly number, or Devin at or above the reserve does not flip. `review`, `verify` and `security` never flip. A `--decision` receipt and `dispatch handoff` keep their model family; the next dispatch goes back to GPT by itself. The profile and provider policy must still allow `anthropic` for the role, and Claude writers need `scope` in the task JSON.
- `bin/quota-alert [--usage-file F] [--print] [--send]` replaces the hourly LLM quota alert: it alerts only when the set of pools/accounts under 15% weekly or over 85% of the 5h window changes. The first healthy run is a silent baseline; alerts are keyed by stable account id (labels such as `openai-codex:A` are display only); per window (weekly, 5h) a key without a new number keeps its alert, and clears only when the same account and window prove recovery; the weekly exhaustion line uses weekly numbers only; compare/send/write run under one lock, with the alert marked in flight before the send. Exit 0 changed and delivered, 1 unchanged, 5 rejected (retried) or unconfirmed (not resent). State `~/.conductor/quota-alert-state.json` (`QUOTA_ALERT_STATE`).
- `bin/model-route --task task.json [--profile P] [--item N]` asks Jev for a model choice and high-risk score. Low confidence (below 0.7 by default) or a different choice from the routing table uses the table default and records `auto_default`, `auto_default_reasons`, and `jev_choice`. High risk or any of `new_permission`, `prod`, and `waive_review` in the task JSON's `tags` array requires owner approval (exit 4) for an otherwise runnable route. Unroutable inputs, exceeded task budget, and missing or malformed Jev evidence take precedence over approval (exit 2). If the default cannot fit the context, the table selects an eligible native model or returns `needs_split` (exit 11); live quota decides whether the selected route can run now. Each non-preview decision is appended to the local account's `~/.conductor/route-decisions.jsonl`. Owner flags already recorded for the item cannot be removed by changing task IDs or environment variables.
- `bin/pick --chain-order` ranks like the gate (native first, then its Devin fallback) and skips a provider whose every account is under the weekly reserve or over the 5h window (the gate's own hard-limit function); without it `pick` keeps ranking by most remaining quota. Daily pacing is decided by `quota-gate` only. Review and verify are always another model vendor: `pick` never waives that itself, in any quota state. With no eligible reviewer/verifier of another vendor it exits 4 (`verdict: escalate_to_nho`, every candidate with its reason and remaining quota) and Nho decides. When the quota state is in exhaustion mode and this call's fresh `omp usage` proves it against every account the state knows (a long-missing account is unknown, not gone), `--chain-order` uses reserve 0 for the writer route like the gate.
- Proposed config (not applied): `proposals/omp-config-2026-12.md` and `proposals/apply-omp-config.sh` (omp `modelRoles`, `fallbackChains`, `update.auto: false`; before the swap the script runs the merge checks, `bin/policy-check`, and omp itself in a clean cwd with `HOME` and `PI_CODING_AGENT_DIR` set to a throw-away dir holding only the candidate, checks that `omp config path` is that dir and that the values omp loaded equal the candidate's; records backup and rollback), `proposals/providers-json.patch`.

### `bin/dispatch`: quota-gated local Orca workers

- `bin/dispatch --profile P --item N --task-json task.json --spec-file spec.md --repo REPO [--worktree SELECTOR] [--decision ID [--selector APPROVED_SELECTOR]] [--dry-run]` routes through Jev and checks quota at a new-task boundary. With `--decision`, it uses the approved selector instead of calling Jev; `--selector` optionally asserts that selector. `--dry-run` previews without starting a worker, sending a notice, consuming a decision or persisting local state.
- `bin/dispatch handoff --dispatch OLD --task TASK --worktree SELECTOR --checkpoint FILE [--rate-limited]` uses `--rate-limited` when the current provider returned 429. It retries the same Task and model on Devin only after Orca proves the old writer and its helpers stopped; the retry reads the checkpoint via the original spec.
- Native Claude: copy the spec's `files_in_scope` into `task.json` as `scope`. A native Claude writer without a nonempty list exits 2. Dispatch installs project hooks before starting Claude; see [Claude lane hooks](docs/claude-code-hooks.md#install-with-bindispatch). OMP launches are unchanged.
- Exit `0`: worker ready or dry run succeeded. `2`: bad input or an unroutable task; correct the diagnostic. `3`: quota usage unavailable. `4`: follow the owner approval or repair-limit diagnostic. `5`: wait/checkpoint. `6`: quota exhausted; no worker starts. `7`: inspect the Orca receipt or ledger error; do not repeat a start blindly. `9`: receipt refused; do not fall back to `worker-start`. `10`: profile, repo, or worktree refused; correct scope, not the receipt. `11`: no eligible model fits the context; split the task, don't ask for approval.
- Scope is checked first: exit 10 takes precedence over exit 4, even with a receipt. If an owner-only flag is already known from input or item history, the JSON also lists it in `escalation_reasons`, with `approval_exit: 4` and instructions to use **after** correcting scope. Other input or context refusals keep exit 2 or 11 and likewise report any pending owner gate. Such refusals do not start a worker, consume a receipt or request owner approval.
- A ready, starting, or outcome-unknown worker with a dispatch receipt gets a pending ledger update, even if Orca `--full` exits 1. Handoff requires the receipt to confirm the selected launch model. `observer-check` and `observer-scan` can attribute an unwrapped session's bot using a confirmed new worktree path; an existing or reused path does not establish attribution. This does not wrap a worker or create a run or trace.
- Dispatch and handoff use `quota-gate --no-notify`: same-model Devin fallback, virtual-day rotation, and wait/exhaustion run without queuing or sending Nho notices. Standalone `quota-gate` and `quota-alert` retain their notice behavior. Auto-default launches and their handoffs retain `auto_default`, `auto_default_reasons`, and `jev_choice` in the ledger.

For `escalate_to: owner`, ask the owner on your bot's own item (`needs-you`) and use the approval comment's event ID. `--approver nho` is deprecated. Only the owner may override an exit-0 route. To audit without starting a worker, use `bin/model-route --task "$TASK_JSON" --profile "$PROFILE" --item "$ITEM"` (not `dispatch --dry-run`). Keep the task and spec files unchanged. Use `id:<repo-id>` for `$REPO`. Pass `--worktree` explicitly when recording: `new-child`, `new-top-level`, or `id:<repo-id>::<path>`.

For repairs, keep the same `lineage` in `task.json` and increase `send_backs`. `lineage` defaults to the task `id`; if you rename a task, carry its original lineage explicitly. Sibling tasks on the same item have their own lineage and can start at zero. Dispatch tracks counts and claims each round once per profile, item and lineage, even if the spec changes. Rounds 1–3 are allowed, with Opus required at rounds 2–3; after the final round, ask the owner whether to stop or re-scope. Quota waits and dry runs do not claim a round. Handoff (`--retry-of` in Orca) carries the predecessor's lineage, round and checkpoint automatically.

Giving the same work a new task ID without carrying its lineage is a process violation. Dispatch cannot distinguish that from a genuine sibling task; reviewers can trace it in the dispatch audit ledger, which records the original task ID (`quota_task`) and effective `lineage`.

```sh
# Preview and verify the owner's comment without claiming it. Check every binding field.
bin/route-decision record --task "$TASK_JSON" --profile "$PROFILE" --item "$ITEM" \
  --repo "$REPO" --worktree "$WORKTREE" --spec-file "$SPEC" --selector "$SELECTOR" \
  --approver owner --owner-ref "$OWNER_EVENT" --reason "$REASON" --dry-run

# Record the same binding. The JSON response adds .id; use it as DECISION_ID.
bin/route-decision record --task "$TASK_JSON" --profile "$PROFILE" --item "$ITEM" \
  --repo "$REPO" --worktree "$WORKTREE" --spec-file "$SPEC" --selector "$SELECTOR" \
  --approver owner --owner-ref "$OWNER_EVENT" --reason "$REASON"

# Bot: resume with the recorded decision ID and selector.
bin/dispatch --profile "$PROFILE" --item "$ITEM" --task-json "$TASK_JSON" --spec-file "$SPEC" \
  --repo "$REPO" --worktree "$WORKTREE" --decision "$DECISION_ID" --selector "$SELECTOR"
```

Recording requires a matching entry in the local account's `~/.conductor/route-decisions.jsonl`; a dry run does not create one. `ROUTE_LOG` and `DISPATCH_ROUTE_HISTORY` cannot redirect this store. Both recording and dispatch check that the owner reference is a comment by Orca's `owner` actor on that item. The receipt preserves the comment text and its SHA-256; a changed or unreadable comment stops dispatch. The operator must select the comment that actually approves the route; the CLI verifies its source and integrity, not the meaning of free-form text.

Each owner event can authorize only one decision, even if that decision expires or recording is interrupted after the event is claimed. Legacy schema-1 receipts also reserve their owner event but cannot launch: they lack a worktree binding. Use a new owner comment if the previous event already has a receipt or claim. `record --dry-run` verifies the comment and prints the full binding without writing or reserving it.

The receipt in `~/.conductor/route-decisions/<id>.json` binds the repo, worktree, selector, and both files by SHA-256. A separate append-only digest entry detects an edited or unindexed receipt; it is a local integrity check, not identity authentication or protection against rewriting the whole store. Unindexed receipts must be reissued. Use a trusted Orca executable; `ORCA` can substitute one for testing.

`dispatch` still checks profile, repo, worktree, provider role and quota. An owner receipt for a `review` task tagged `waive_review` may select a same-family reviewer in a new session; it never skips the review. The writer's model family must be known. The resulting ledger row records `independence_waived_quota: true`; verify and security retain their independence requirement. Quota may switch to the same model on Devin. Wait, exhaustion and previews leave the decision unused. The launch attempt consumes it before contacting Orca, even if the receipt is lost. The ledger records `decision_id`, `approver`, and `risk_flags`, plus `override_by=owner` for an override of Jev exit 0.

### `bin/report-glue --in <report file | - | inline JSON> --kind <worker_to_bot|bot_to_bot|notice|doc> [--dry-run] [--json]`
MiniMax-M4 glue layer (owner rule 2026-12-07). **M4 writes no text.** It only decides which template section each *group of lines* goes in and in what order; code pastes the lines byte-for-byte.

**What is guaranteed (all by code, tested with exact output bytes):**
1. **Groups are never split or reordered inside, and there are only two kinds of group.** (a) A **text paragraph**: the lines between blank lines, in order. Bullets, `key: value` lines, indented lines, headers and continuation lines never start a new group; a blank line is the only separator and no header or indentation reaches across one. (b) For JSON: an **element of a root array** (with its index in the key, `[1].status: blocked`); a **root object is one group** (fields keep their order). `[]` and `{}` print as `risks: []` / `meta: {}`; an empty root (`{}`, `[]`) falls back. So "PR: #1 / Status: merged / PR: #2 / Status: blocked" in one block can only move as one block; M4 can move a group, never take lines out of it or recombine lines from two groups.
2. **Nothing with a word in it can disappear.** Every group that contains a word character must appear exactly once (warnings, "Dừng triển khai", "Chờ phê chuẩn", status lines included). Only groups made of decoration (`---`, a fence) may be dropped. A missing, repeated or unknown group id rejects the whole plan.
3. **No free text from M4.** The optional connector (`lead`) must be a code from the template's fixed list (`L1`, `L2` in `conductor_orca/glue_templates/<kind>.json`); anything else rejects the plan. Section headings and `(không có)` for an empty section come from the template.
4. **Fallback prints the original text unchanged**, then `---`, one `Lưu ý: ...` line with the reason, and the pointer. It happens on: a plan that is not valid JSON or breaks rule 1-3, an empty reply, model failure, timeout, out-of-quota, more than 150 groups, raw input over 20000 characters, JSON nested deeper than 32 levels (size and depth are checked on the raw text before any JSON parse), an original that could not be saved (below), or **any unexpected internal error** (a `Lưu ý:` note names the exception class; the CLI never exits 1 with empty stdout for an input it could read).
5. **Pointer:** `Bản gốc: <path> (sha256 <12>, <n> bytes)` is always appended. For a file it is the file's real path. For `--in -` and inline JSON the original is first saved as `~/.conductor/glue/<sha256>.txt` (dir 0700, file 0600; `REPORT_GLUE_DIR` overrides) and the pointer names that file. **If it cannot be saved, M4 is not called at all**: the original is printed verbatim with a note saying so. `--dry-run` never saves.
6. **The M4 call** is toolless, sessionless and `--offline`; a run-scoped `--config` overlay turns off `retry.modelFallback`. The reply is accepted only from a completed turn: every stdout line is JSON; every assistant `message_end` is a successful `minimax-code/MiniMax-M4` message (`stopReason: "stop"`, no `errorMessage`); exactly one `agent_end` (`isTerminal: true`) comes after all of them and is the last event; its `messages` end with a successful M4 message whose text equals the last `message_end`. An error, 429, abort, length, another provider's message, an `agent_end` that comes early or whose messages end in an error or a Devin message, a new turn after `agent_end`, a truncated or stray stream or a non-zero exit all mean fallback. `OMP` overrides the binary, `REPORT_GLUE_TIMEOUT` (default 120 s) the timeout, `REPORT_GLUE_DEBUG_DIR` saves omp's raw stdout/stderr.
7. After assembly the older fact check also runs: every URL, PR ref, SHA, path, id, status word and unit-number extracted from the groups is present verbatim, and the output has none the input lacks. Extraction covers `~/foo`, relative `a/b`, absolute paths, 7-40 hex SHAs (digits only too), `task_id: 7`, `10 TB`, `150 bytes`, `250 ms`, `-5%`, balanced-parenthesis URLs.

Exit 0 whether formatted or fell back; exit 2 for bad usage, a non-UTF-8 input, or a file/stdin over 1 MiB. `--dry-run` prints facts, groups and the prompt as JSON without calling the model; `--json` prints the whole result record. The model call is injectable: `conductor_orca.glue.run_glue(raw, kind, model_call=fn)`.

**What is NOT guaranteed:** *where* M4 puts a group (a "fail" group can land under "Đã làm"; a bot that only reads the report must also open the source for anything important), and grouping is deliberately coarse: a whole paragraph, bullet list, `key: value` block or JSON object is one group, so M4 often has little to arrange; and records the author separated by a blank line are treated as independent groups, so a header or status placed after a blank line from the line it belongs to can be moved away from it. The report is a preview; the pointer to the original is the source of truth.

### `bin/jev-ask`: Jev call with a log
Thin wrapper around `conductor.py judge` (same question schema as `playbook.md`).

```sh
bin/jev-ask --profile img2threejs --item 12 --purpose lane \
  --questions '{"lane":{"type":"choice","criteria":{"tiny":"one-line change","normal":"a feature"}}}' \
  --state '{"task":"fix typo in README"}'
```

- Prints the Jev answer JSON. Appends one versioned line per call to `~/.conductor/judge.log` (`JEV_LOG` overrides):
  `{schema_version, ts, profile, item, purpose, questions, answers, confidence, latency_s, tokens}`. Failed calls are logged too, with `error`.
- Never touches the TypeSafe key (`conductor.py` fetches it and redacts it). Exit 0 ok, 1 on a TypeSafe error (short reason on stderr), 2 bad input.
- Schemas verified against the live API: `choice` = `criteria` object; `noul` = `instructions`; **`score` = `criteria` is a _list_ of labels** (`score` is then an index in `0..len-1`).
- `conductor.py judge` truncates its output at 4000 chars, so keep a call to about 6 score questions (the wrapper reports an unparseable result as an error).
- `CONDUCTOR=<path>` overrides the `conductor.py` location.

### `bin/alias-guard <profile> <worktree> [--pre-push]`
Deterministic identity check against `aliases.json` (`ALIASES_JSON` overrides). JSON on stdout; exit **0** pass, **2** refused, **3** config error.

1. every remote URL (fetch and push) starts with one of the profile's `remote_prefixes` or uses one of its `ssh_aliases`;
2. effective `git config user.email` is in `git_emails` (`"global"` = `git config --global user.email`);
3. every commit author on the branch since the merge-base with the default branch (`origin/HEAD`, `origin/main|master`, `main|master`) is allowed;
4. an alias that belongs to another profile is refused and the message names the owner (`"owner": "playpark"`); an unassigned SSH alias is refused without owner.

A profile whose fields are `null` refuses everything. It only runs read-only git commands.
`--pre-push` is the git hook mode: it reads git's ref lines on stdin and checks only the commits being pushed, plus the push URL.

`bin/install-pre-push <worktree> [--profile P] [--force]` writes `<git-path hooks>/pre-push` that runs `alias-guard "${CONDUCTOR_PROFILE:-P}" <worktree> --pre-push "$@"` (fails closed if no profile). It never edits git config and refuses to overwrite an existing hook. It is **not installed anywhere**; it is tested on scratch repos only.

### `bin/context-pack <profile> <repo-name> --task <spec.md> [--files a,b] [--max-bytes 4096] [--item N]`
Markdown context pack for a worker spec, from the local nano-brain HTTP API (`http://localhost:3101/api/v1`, `NANO_BRAIN_URL` overrides; read-only calls only).

- Workspace: the repo's `nano_brain_workspace` from `profiles/<profile>.json`, resolved against `GET /workspaces` (name or hash). Orca worktree paths are never used.
- Gathers: items tagged `company:<company>` and `company:all` (decisions, lessons), past sessions (`session_context`) for the repo name and task keywords, and `symbols` plus `graph/impact` for `--files`.
- Jev scores every hit with a `score` question (labels not/somewhat/highly relevant, normalized to 0..1, 6 hits per call). Keeps hits >= 0.5, best first, up to `--max-bytes` (hard limit).
- If the workspace is not registered, nano-brain is down, or Jev fails, the pack says so and exits 0 (Jev failure: hits kept in search order, unscored).
- nano-brain quirk found: `/query` ignores `tags`, `/search` honours them (single-term match), so tagged recall is done per keyword over `/search`.
- Registry quirk: only a parent workspace `Personal` is registered; `img2threejs-showcase` is not registered under its own name. If a registered workspace root contains the repo directory, the pack uses it and states that plainly (sessions matched by repo name, code hits limited to the repo path). `docs/examples/context-pack-showcase.md` is a real run (2251 bytes).

### `hooks/claude-code/`: guard hooks for the Claude Code native lane
Deterministic PreToolUse/PostToolUse hooks (port of `test-guard`, `scope-guard`, `danger-guard`) that block test weakening, out-of-scope edits, pushes to default branches/force-pushes/merges, git identity changes and AI co-author trailers, and write a flag line to `~/.conductor/hook-flags.jsonl`. `bin/install-claude-hooks <worktree> [--apply|--remove]` writes the hook entries into that worktree's project `.claude/settings.json` only (dry run by default, never `~/.claude`). Details, scope-list contract and limits: [`docs/claude-code-hooks.md`](docs/claude-code-hooks.md).

### `rules/ttsr/*.md`: omp TTSR question rules
`test-guard`, `evidence-guard`, `scope-guard`, `danger-guard`, `alias-guard`, `nanobrain-first`. Each has a cheap regex `condition` (pre-filter), a `scope`, a `question` and the feedback text injected into the worker.

How omp runs them (verified):
- A rule with a `question` is judged at runtime by the `judge` role. With `ttsr.judge=auto` (default) it is judged **only when `modelRoles.judge` resolves to a native TypeSafe Jev model**; otherwise the question is not judged and the rule does not fire. Today `~/.omp/agent/config.yml` has `judge: openai-codex/gpt-6-astra:high`, so these rules are inert until the owner changes it (pending approval, playbook item 4).
- `omp ttsr test` never calls the judge (it prints "question (judged at runtime, not tested)"): it shows whether the regex pre-filter and scope matched (`matched.regex`). That is why every rule has a `condition`; the question is validated separately with Jev (`scripts/validate_ttsr.py`).
- `--config` is a flag of the main `omp` command and is placed **before** the subcommand; `ttsr test` / `config get` ignore the overlay, a real run (`omp --config ... -p ...`) honours it.
- Run-only overlay: `config/jev-judge-overlay.yml` sets `modelRoles.judge: "typesafe/jev-latest"` (the selector form already used by the `jev` role in config.yml). Use `omp --config /path/to/conductor-orca/config/jev-judge-overlay.yml ...`.

Where omp discovers rules (not installed by this repo):

| Level | Location | Use |
|---|---|---|
| Project | `<repo>/.omp/rules/*.md` (also `.agent/rules`, `.agents/rules`, walking up from the cwd) | rules for one repo or an Orca worktree; copy or symlink into the worker's worktree |
| Global | `~/.omp/agent/rules/*.md` (the agent dir; also `~/.agent/rules`) | every omp run of that user |

Project-level discovery was confirmed live (`omp ttsr list` and a real run in a scratch repo with `.omp/rules/`); the global path comes from omp's loader (agent dir + `rules`) and was deliberately not tested, to avoid touching `~/.omp`.

Install (when approved): `mkdir -p ~/.omp/agent/rules && cp rules/ttsr/*.md ~/.omp/agent/rules/`, then set `modelRoles.judge` to `typesafe/jev-latest` in `~/.omp/agent/config.yml`. Per worker, `cp rules/ttsr/*.md <worktree>/.omp/rules/` and start omp with `--config .../jev-judge-overlay.yml`. Check with `omp ttsr list`. Disable one rule with `ttsr.disabledRules`.

Limits: the judge only sees what omp feeds it (the reply or tool call). `alias-guard` works best when the profile fields (`git_emails`, `ssh_aliases`, `remote_prefixes`) appear in the worker's context (they do in the spec plus pack); `scope-guard` needs the file list in the spec; `nanobrain-first` can only see what is in the stream. The deterministic `bin/alias-guard` is the real gate; the TTSR rule is an early warning.

Validation evidence: `docs/examples/ttsr-validation.txt` (19 cases, prefilter by `omp ttsr test` plus question by Jev). Live check in a scratch repo with `.omp/rules/danger-guard.md`: with the overlay a forced push made omp inject the rule ("I violated the repository rule..."); with the overlay a benign `git push -u origin feat/...` was not flagged; without the overlay the forced push was not flagged.

## How bots and workers call them

| Who | When | Call |
|---|---|---|
| Company bot | playbook Jev checkpoints (lane, role, verdict parse, flaky CI) | `bin/jev-ask --profile <company> --item <n> --purpose <checkpoint> --questions ... --state ...` |
| Company bot | step 2, recall and context pack | `bin/context-pack <profile> <repo> --task <spec.md> --files a,b > pack.md`, then paste into the worker spec |
| Company bot | step 5 and step 9, identity | `bin/alias-guard <profile> <worktree>`; non-zero blocks dispatch or the PR |
| Bot or worker | once per worktree | `bin/install-pre-push <worktree> --profile <profile>` (blocks a push with a foreign email or remote) |
| omp worker | every reply and tool call | the TTSR rules, judged by Jev through the `judge` role |

## Measured Jev cost (live runs on 2026-11-23, `~/.conductor/judge.log`)

| Purpose | Calls | Latency (s) mean / median / max | Input tokens | Output tokens |
|---|---|---|---|---|
| `context-pack-score` (4-6 score questions each) | 6 | 0.36 / 0.35 / 0.44 | ~1290 | ~79 |
| `ttsr-validate` (1 noul question each) | 57 | 0.38 / 0.36 / 0.64 | ~374 | ~20 |
| All | 63 | 0.37 / 0.36 / 0.64 (p90 0.44) | ~461 | ~26 |

A context pack costs about 3 Jev calls (about 1 s total) plus about 1.5 s of nano-brain queries.
Calibration seen in validation: `noul` returned 0.77-0.99 for violations and 0.03-0.26 for clean cases; one `alias-guard` negative scored 0.64-0.68 until the profile was written in the field format (`remote_prefixes=[...]`), so keep that format in specs.
