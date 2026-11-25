# Monitoring and correctness tooling

Nho is the single place that aggregates everything; there is no new bot. All tools are read-only against the policy directory, Orca state, Phoenix, nano-brain and the ledgers. They run from `HEALTH=/Users/hoainho/orca/workspaces/conductor-orca/health`.

| Tool | Who calls it | Output | Exit |
|---|---|---|---|
| `bin/health-scan [--precheck --out F] [--json]` | hourly automation through `~/.orca/bots/nho/ops/health-precheck.sh`; Nho on demand | summary text, or full JSON | `--precheck`: **0 = RED (wake Nho)**, 1 = no RED. Without `--precheck`: 0 |
| `bin/daily-digest [--format md\|plain] [--profile P] [--json]` | 08:30 automation | Vietnamese report, under 3500 characters | 0 |
| `bin/scorecard --since 7d [--json] [--no-gh]` | Friday automation | per-profile metrics and week-over-week deltas | 0 |
| `bin/audit-sample --since 7d [--json]` | Nho, weekly after the scorecard | audit specs plus a third-vendor reviewer pick; starts no worker | 0 |
| `bin/mutation-check <worktree> --base <sha> [--files ...] [--min-score 0.6] [--timeout 600]` | `@verify` step, normal and high-risk lanes | JSON: score, survived mutants (file:line) | 0 pass, 2 below threshold, 3 unsupported or tooling error |
| `bin/dep-guard <worktree> --base <sha> [--spec S] [--install]` | `@verify` step, every lane | JSON: changed manifests, out-of-scope ones, install steps | 0 ok, 2 violation or broken dependencies, 3 tooling error |

Test everything with `python3 -I -m unittest discover -s tests -t .`. Thresholds live in `config/health.json`; `HEALTH_CONFIG=<file>` overrides only the keys it sets. Paths follow the same env overrides as the rest of the toolkit (`POLICY_DIR`, `ORCA_LEDGER`, `JEV_LOG`, `OMP_CONFIG`, plus `HEALTH_CACHE`, default `~/.conductor/health-cache.json`).

Rule for every number: if the source is missing the output says `chưa có dữ liệu` (or `chưa rõ`), never `0`. Today the ledger file `~/.conductor/orca-ledger.jsonl` does not exist yet, so scorecard values are all "chưa có dữ liệu" until the first company bot task appends a line.

## health-scan signals

Findings are RED (wake Nho) or YELLOW (shown in the digest only). Every system failure carries the exact command and its output in the summary, for example ``$ omp --version  →  exit 127: omp: command not found``.

### System

| Signal | Check | Level |
|---|---|---|
| `phoenix_down` | `GET :6006/healthz` is not 200 | RED |
| `collector_down` | `POST :4318/v1/traces {"resourceSpans":[]}` is not 200 | RED |
| `nano_brain_down` | `GET :3101/health` not `ready:true` | RED |
| `docker_down` | `docker info` fails | RED |
| `omp_down` | `omp --version` fails | RED |
| `orca_down` | `orca status` fails | RED |
| `policy_check_failed` | `bin/policy-check` exit non-zero against the live policy | RED |
| `toolkit_tests_failed` | the toolkit suite fails; run at most once per `toolkit_tests_every_h` (24) per code state (HEAD plus dirty files), cached in `health-cache.json` | RED |
| `nano_index_stalled` | for each workspace that is a git repo root: files changed more than `nano_index.stall_hours` (12) after `last_document_updated` **and** `doc_count` equal to the previous scan | RED |
| `jev_unreachable` | last successful call in `judge.log` is older than `jev_stale_s` (1 h) and one cheap `jev-ask` call (`purpose=health-probe`) fails. At most one real call per hour; a fresh success in the log means no call | RED |
| `provider_blocked` | every omp usage report of a provider has `limitReached` | RED |
| `quota_low` | any limit at or under `quota_warn_remaining` (10 %) | YELLOW |
| `usage_unreadable` | `omp usage --json` fails | YELLOW |

### Per profile (personal, playpark, smartosc; needs_owner profiles are skipped)

Bots are Nick (Personal), Vesper (Playpark), Yara (SmartOSC); Nho's own items are "Nền tảng". `config/health.json` `orca_bots` maps profile to Orca bot name because `profile.bot` holds an older display name.

| Signal | Source and rule | Level |
|---|---|---|
| `worker_failed` | `orca bot item list --bot B --all`: a dispatch link in state `failed` or `stopped` with no `report` (no worker_done), settled within `worker_failure_window_h` (24) | RED |
| `item_idle` | item `in_progress` silent more than `idle_hours.in_progress` (12 h) or `planned` more than `idle_hours.planned` (72 h), with no live worker | YELLOW |
| `fix_rounds_exhausted` | ledger line within `flag_window_h` (24) with that flag, or `send_back` at attempt >= `max_fix_rounds` (3) | RED |
| `test_weakening` | ledger flag containing `test_weakening`, `tests_removed` or `weaken` (these are `report-check` codes) | RED |
| `scope_violation` | ledger flag `file_out_of_scope`, `file_not_reported` or `scope_violation` | YELLOW |
| `token_spike` | a task in the last 24 h above `token_spike.factor` (3) times that profile's median tokens per task over the previous 14 days; needs 5 samples | YELLOW |
| `ttsr_spike` | Phoenix project `conductor-<profile>`: spans whose name contains `ttsr` or that carry a `ttsr.*` attribute; the last 3 h count is at least 5 and at least 3 times the profile's own per-window mean over the previous 7 days (floor 1) | YELLOW |

Not collected, reported as `chưa có dữ liệu` in `unavailable`: ledger absent, Phoenix project absent, `orca` unreadable. A crash of the scanner itself writes `RED: health-scan-error` and exits 0 so a broken scanner never looks green.

### Ledger conventions the tools read

Beyond the schema, `flags` use these names: `test_weakening`, `file_out_of_scope`, `fix_rounds_exhausted`, `owner_touch`, `mutation_pass`, `mutation_fail`, `mutation_unavailable`, `audit_defect`. Optional fields used when present: `base_sha`/`head_sha` (diff range for audits), `criteria` (list), `pr` (URL or `owner/repo#n`). Fix rounds are `attempt - 1` of the accepted line; `outcome=accepted` with a `dispatch` is a delivered subtask. The judge log purposes `lane` (answer key `lane`) and `verdict` / `review` feed lane display and Jev agreement.

## How each automation uses the tools

- **Hourly "Health-scan"** runs `health-precheck.sh`, which calls `bin/health-scan --precheck --out ~/.conductor/health-last.txt`. Exit 0 wakes Nho with the summary (RED ids, then one `$ command → output` line each). Exit 1 skips the run. The scan costs about 3 s, 10 s when the daily toolkit tests run, and one Jev call only when the log is stale.
- **08:30 daily-digest** prints the report. Order inside each bot's table: needs you, stuck or failing, running, finished in 24 h. One table per profile (`| Task | Trạng thái | Tiến độ | Việc tiếp theo / cần ai | Link |`), then `Cần bạn quyết`, then `Hệ thống:` and a quota line only when a provider is blocked or at or below 10 %. Statuses: Chưa bắt đầu, Đang làm, Chờ bạn duyệt, Đang review, Chờ CI, Sẵn sàng merge, Đã merge, Kẹt, Lỗi, and Xong for a done item that has no PR to check. Progress is `done/total · current stage` over Tiếp nhận, Thiết kế, Duyệt, Code, Test, Review, PR+CI, Merge (the tiny lane skips Thiết kế and Duyệt, so 6 stages). Stages come from ledger lines, Jev lane answers, item links, worker liveness and `gh pr view`; when a fact is missing the stage shows `?` and `chưa rõ`. Links are real: PR links from ledger `pr` refs and URLs found in the item. With nothing open and nothing finished in 24 h it prints exactly `Hôm nay không có task nào được giao.` plus the `Hệ thống:` line. `--profile nick|vesper|yara|nho|personal|...` and `--format plain` produce a single-profile text for one manager. Over 3500 characters the report first shortens names and drops finished rows, then truncates, always keeping the system line.
- **Friday scorecard** `bin/scorecard --since 7d` (add `--json` for dashboards). Per profile: first-pass acceptance, fix rounds, escaped defects (a revert PR or `bug` issue naming the merged PR within 14 days, read with `gh`; unknown when `gh` fails or the PR is unmerged), test integrity (share of lines without weakening flags), CI first-try pass, lead time p50/p90 (sum of attempts), owner touches (`owner_*` flags), tokens per accepted task by role and model, Jev agreement (judge verdict versus the next ledger outcome of that item) and the nano-brain effect (mean tokens with and without a context pack, only when both groups have at least 3; associational, not causal). Each is shown with the change from the previous 7 days.
- **Audit loop**: after the scorecard Nho runs `bin/audit-sample --since 7d`. A delivered subtask is selected when `int(sha256(dispatch)[:8], 16) % 5 == 0`, so the choice is stable and repeatable. Each spec prints the diff range (ledger SHAs, else the PR), criteria, implementer vendor, earlier reviewer vendors and the `bin/pick ... review --against <implementer> --exclude-vendor <earlier reviewers>` answer (a third vendor, or the reason none exists). It starts no worker.
- **Verify step**: `dep-guard` then `mutation-check`; see the proposed playbook diff.

## mutation-check details

- Changed source files come from `git diff --name-only base` plus untracked files; tests, specs, fixtures, `*.d.ts`, config, `dist/` and `node_modules/` are never mutated. JS/TS mutates only the changed line ranges (`--whole-files` for entire files; `--files` overrides the diff).
- JS/TS: `npx --yes --prefix <scratch> -p @stryker-mutator/core@9.6.1 [-p typescript@<installed-version>] stryker run <temp config>`; the config lives in a temporary directory and the command runner uses `npm test --silent` (or `--test-command`). Stryker and, when present in the project, the exact installed TypeScript version are installed together in the isolated npx cache: Node's ESM imports resolve from Stryker's location, not the project working directory. The empty scratch prefix prevents npm from omitting TypeScript because it is already installed in the copied project. The project's test runner (including Vitest) runs from the copied `node_modules/.bin`. Project dependencies must already be installed in the worktree; mutation-check never installs or changes them there. Pin Stryker 9.6.1 because Stryker 10 needs Node 22.
  The runner inherits `CI` and `GITHUB_ACTIONS` unchanged; it must not pretend a local mutation run is CI, since projects can select different tests or require CI-only infrastructure. For an explicit non-CI run from a CI parent, use `--test-command 'env -u CI -u GITHUB_ACTIONS npm test --silent'`; for CI semantics, set `CI=1` when invoking mutation-check. Prefer non-watching commands such as `vitest run` rather than relying on an injected CI flag.
- Python: copies the worktree to a scratch directory (mutmut rewrites sources), creates a temp venv with `--system-site-packages`, installs `mutmut==2.5.1` there and mutates whole changed files; test command defaults to pytest if the repo uses it, otherwise `unittest discover -s tests -t .`.
- Score = killed / (killed + survived); timeouts count as killed, compile errors are ignored. No mutants means exit 0 with status `skipped`. Time-box hit, crash, missing tool or an unsupported stack (Go, Rust, Java, ...) is exit 3 with a reason. The whole run is killed by process group at `--timeout` (default 600 s).
- It never edits `package.json`, lockfiles or any tracked file and installs nothing globally.
- Regression: `python3 -I -m unittest discover -s tests -t . -p 'test_mutation*.py'` includes a real temporary TypeScript 5.9.3 / Vitest 3.2.4 repository and the actual CLI. It requires Node >=20 and npm registry access (skipped only when Node/npm are absent), asserts a numeric score and exit 0/2, and checks the target's manifests, source, index, installed dependency versions and git status are unchanged.

## dep-guard details

Manifests: `package.json`, `package-lock.json`, `npm-shrinkwrap.json`, `pnpm-lock.yaml`, `yarn.lock`, `requirements*.txt`, `pyproject.toml`, `poetry.lock`, `Pipfile(.lock)`, `go.mod`, `go.sum`, `Cargo.toml`, `Cargo.lock`, at any depth, including deleted and untracked ones. Scope match is an exact path, a directory prefix ending in `/`, or a glob. Without `--spec` the manifests are listed and the exit is 0. `--install` copies tracked plus untracked files (no `.git`) to a temp directory, then runs `npm ci` (or `npm install` without a lockfile), `npm ls --all` and `npm run build` if a build script exists; Python dirs get a temp venv, `pip install -r` or `pip install .`, and `pip check`. pnpm, yarn, Go and Cargo changes are scope-checked and listed but not installed. The worktree is never modified.

## Proposed playbook change (not applied)

`docs/proposals/playbook-v4-monitoring.patch` applies to `~/.orca/bots/nho/policy/playbook.md` (`patch -p1 < file` from the policy directory; checked with a dry run against a copy). It adds `$HEALTH`, switches the dependency-guard bullet to `bin/dep-guard ... --install`, adds the mutation-check bullet to step 7 for normal and high-risk lanes, documents the ledger flag names, and adds step 12, the weekly audit loop. Bump the playbook heading to v4 when the owner applies it.

## Review-round changes (after the independent review of 7a95cd8)

- **Privacy projection (digest).** Every task is reduced to a public record before any renderer (Markdown, plain, JSON, `--out`). Profiles in `protected_profiles` (default playpark, smartosc) show only bot, item number, enumerated status and stage, numeric progress, a generic owner action ("trả lời câu hỏi trên item") and canonical GitHub PR links; titles, questions, options, descriptions, close notes and done-means are never emitted. Other profiles keep their title and question but pass through `redact.sanitize` (emails, `key=value` secrets including quoted and JSON-escaped values, which are consumed to their real closing quote or, if unterminated, to the end of the text, so repeated rendering is stable; bearer tokens, long tokens, URL userinfo/query/fragment). Credential values are masked whole on the original text before any URL is rewritten; when a URL's end cannot be told apart from the text around it (a quote, bracket or backslash inside its query, fragment or userinfo), the whole field is replaced by the placeholder, errors included. Links are rebuilt from `https://github.com/o/r/pull/n` (all profiles), `https://claude.ai/artifact/<id>` and `.../docs/design/*.md` blob URLs (non-protected only); anything else is dropped.
- **CLI boundary.** `health-scan` converts any unexpected exception (configuration, collection, evaluation, rendering, summary write, even an import failure in the launcher) into `RED: health-scan-error` and exit 0 in `--precheck` mode, with a sanitized message. The summary is written atomically; if it cannot be written the stale file is removed and the text goes to stderr. Each collector is isolated: a failing one becomes a `collector_error` RED finding and the others' evidence is kept. Decoded response shapes are validated.
- **Incomplete data is visible.** Item, worker and Phoenix listings return a `complete` flag; a page cap with a cursor left, or a later-page failure, adds a `source_incomplete` YELLOW finding and an `unavailable` entry, and a truncated span sample is never used as a TTSR baseline.
- **Isolation.** `mutation-check` runs Stryker and mutmut entirely in a scratch copy (sources, `node_modules`, npx cache, sandbox, report); `dep-guard --install` also. Working files come from `git ls-files`, never a direct `.git` copy; symlinks that leave the tree or point into `.git` are refused (exit 3), in-tree links are materialized. Stryker additionally gets an independent local Git clone (`--no-hardlinks --no-checkout`, origin removed, index populated from HEAD) so tests can read the real revision from its nested sandbox without sharing objects, refs or index with the target. No checkout overwrites uncommitted files or resurrects deleted files. Git calls use `--no-optional-locks` so the target index is not rewritten.
- **One deadline** (`--timeout`) covers git, copying, venv/pip setup, every stack and file, and report export; a step never starts without time left. Exit 3 for any time-box, tool or input error, including malformed manifests/specs/reports; `dep-guard` reports a timed-out install as `install_timeout` (exit 3), not broken dependencies.
- **No false green.** A non-zero Stryker exit, or any mutant status other than Killed/Timeout/Survived/NoCoverage (CompileError and Ignored are excluded), fails the run. mutmut results must have no untested, skipped or suspicious mutants; its junit export uses `--suspicious-policy error --untested-policy error`.
- **Subtask identity.** Ledger lines may carry `subtask` (stable across redispatches). Digest stage state uses the latest attempt per subtask (else per dispatch), so a repaired failure stops showing as failed; lead time chains attempts by `subtask`, otherwise only attempt 1 (or an unambiguous group) counts and the rest is reported as `lead_time_unknown`. Escaped defects are counted once per canonical PR.
- **Jev probe budget.** A failed probe is cached; within `jev_stale_s` the failure is reused (still RED) instead of calling Jev again.
- **pick.** The role's primary selector is used unless blocked, at `max_workers_per_provider`, under the omp `usageReservePct` reserve on every account, or excluded by profile/vendor rules; only then is the fallback chain walked in order (quota only ranks the unordered review-selector pool). The result prints `primary` and the rule that moved off it.

## Known limits

- Phoenix TTSR spans: no TTSR spans exist yet (rules are inert until `judge` points to Jev), so `ttsr_spike` reports no data for now. The span rule (`name` contains `ttsr` or a `ttsr.*` attribute) is the contract O1 should keep.
- Stage detection in the digest depends on the ledger and on Jev `lane` answers logged with `profile`/`item`; until bots log them, stages show `?`.
- The nano-brain stall check needs one previous scan for its baseline and only covers workspaces whose root is a git repository.
- Nho items cannot be checked per done-means part automatically, so the table shows `chưa rõ` progress until the item is done.
