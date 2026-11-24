# MiniMax code-summary send budget — local only

**Activation OFF; not safe to activate. No paid summary requests authorized.**

## Scope and provenance

- Item 4 addendum, `task_34acab38a069`, parent `task_6dbb4e3a5b89`, Run `run_efc690294a33`.
- Artifacts on existing nanobrain-index branch base `07ae4dfd0964bf61cd677d8470c3c227629b24b0`.
- Downstream source pinned to `49e058f3869df010f512a516a1bbab540804ff89`; apply the existing nil-embed-queue patch first, then `scripts/code-summary-budget/wiring.patch` plus its Go source overlays.
- Implementation: `@implement`, actual `openai-codex/gpt-6.1-sol` (OpenAI); policy-check, personal alias-guard and pick passed. Supplied baseline: `go test ./internal/codesummarize -count=1`, exit 0, 0.393s; not rerun to confirm.
- Live launchd points to `~/.local/bin/nano-brain`; observed SHA-256 `0210c6e70b04203ebceb0211c6eb2d07b4f204440cbe59a6b49e54ee4af4ca0a`. Its Go metadata says `go1.23.0`, `(devel)`, CGO enabled, without VCS revision. `/health` reports `version: dev`; equality with the pinned source or existing downstream patch is **not proved**.
- No global config, credential, upstream source, live DB, scheduler, reindex, provider switch, activation, restart, push, merge or item 24 changes. Cross-vendor review belongs to the coordinator and is required before acceptance.

## Enforcement boundary

`RunOnce` (manual/retry handlers and worker caller) → `splitAndSend` (including token splits, oversized symbols and graph-stale work) → `sendWithRetry` → `SummarizeBatch` → guarded `RoundTrip` → durable SQLite COMMIT → HTTP.

- Exact endpoint/model only: `https://api.minimax.io/v1/chat/completions`, `MiniMax-M3.1-Flash`. Every service retry re-enters the guard; every attempted send needs another claim.
- Only the six canonical hash/path pairs in `guard.go`, verified against read-only `/api/v1/workspaces` on the actual local daemon on each send. Names, aliases, `Personal`, unknown hashes, mismatched roots, noncanonical/symlink sources and out-of-workspace graph sources fail closed. Content comes from workspace-scoped service SQL; exported provider calls without the private service scope cannot send.
- Separate flow/harvest `summarize.Client` instances use `cfg.Summarization`, not the code-summary provider. Coordinator scope decision: leave this shared client unchanged; the separate flow path is OFF and outside code-summary acceptance. No code-summary caller transitions into it. This package does not claim a daemon-wide generic-summary guard.
- The code-summary transport disables redirects, proxies, connection reuse and HTTP/2; POST replay bodies are disabled and idempotency headers forbidden. Go's reused-connection/replay retry path cannot resend symbol bytes. Explicit service retries are separately claimed.
- One fixed host-wide ledger: `/Users/hoainho/.nano-brain/code-summary-attempts.sqlite`, shared by all six workspaces and processes. Separate schema names `summary_attempts_v1`/`summary_reservations_v1`; no application migrations or generated SQL changed.
- `BEGIN IMMEDIATE`, `synchronous=FULL`, atomic attempt plus window reservations, then COMMIT before content transport. Limit **1500 total claims per UTC calendar day**, `[00:00, next 00:00) UTC`; not 1500 per workspace. Day is determined at durable claim time. Clock rollback, corrupt/unavailable state and uncertain commit deny sending.
- No refund after claim, including timeout, cancellation, HTTP failure, process kill or ambiguous send. Reservations remain for the account/window/reset epoch, even when a newer meter snapshot may already include the usage (conservative double counting). Do not remove/reset the ledger or run a second namespace. Existing lower per-workspace successful-batch budgets and nil-queue safeguard remain.

## Quota authority: missing prerequisite, not an enabled positive path

`readSummaryQuota` reads `omp usage --provider minimax-code --json` for every otherwise-eligible send; it parses observation time and the exact `general:5h`/`general:7d` windows, excluding video. The shared decision function requires evidence at most 15 seconds old, a valid future guarantee and reset, both windows, exact endpoint/model, account plus credential/payload binding, known positive upper-bound debit, and an authoritative bound covering outside concurrent/in-flight account use. Durable local reservations plus planned debit must leave **at least 30% in each window**, using integer arithmetic; equality is allowed.

The installed source exposes percent snapshots, cache timestamps and a credential ID, **not** a request-bound debit ceiling, key-to-account attestation or account-wide atomic reservation/external-consumption guarantee. The observed CLI snapshot was already cached, and aggregated capacity mixed video/text; neither fractions nor aggregate capacity authorize text sends. Token-plan usage observation alone does not supply reservation semantics. The adapter deliberately leaves unsupported guarantees absent, so the real decision rejects it; no config or environment override can assert authority. A production-positive authoritative quota integration is **unavailable/unimplemented**. Synthetic authority fixtures prove the common decision/ledger/transport path, not live reserve enforcement. Keep activation OFF until a trustworthy supported authority can supply those guarantees and independent review approves it.

## Reproduction and evidence

Run `scripts/verify-code-summary-budget.sh` with Go 1.23 toolchain, Docker, the already-installed `pgvector/pgvector:pg16` image and psql. It archives only the pinned source into a disposable copy, applies both local patches/overlays, demonstrates baseline red and inert-guard red, runs `internal/codesummarize` with `-race`, builds the actual daemon and a native fixture executable, then exercises real service/SQL/ledger/HTTP code with synthetic observations and loopback transport. Every database test uses a newly-created disposable PostgreSQL container; SQLite ledgers use temporary directories. The fixture executable is **not the installed launchd daemon**; it injects external observations/transport only, not a replacement decision function. No positive live send, daemon activation or paid API test is performed.

Exact commands, exits, native binary hash, red/green output and observed receiver counts are in [evidence/code-summary-send-budget.log](evidence/code-summary-send-budget.log). The verifier removes its container and source copy on exit. Retired restart/probe scripts now refuse; do not run the key/probe helpers. Local integration is not deployment approval.

The coordinator also measured native read-only `mmx quota show --output json`: General total-count fields were zero while remaining percentages were nonzero; a different video record exposed 5/35 counts. This is additional evidence that video counts cannot supply the missing text debit/capacity authority. No credential read or provider probe was needed here.

## Observed final gate

- `scripts/verify-code-summary-budget.sh` exited 0; command wall time 14.26s. Baseline regression exit 1 with one escaped local request; guard-inert mutation exit 1 with **9 failing top-level tests and 34 failing nested subcases**. This is targeted inertness evidence, not a formal mutation-score claim.
- Restored guard: `go test -race ./internal/codesummarize -count=1 -v` exit 0, 3.446s, zero skips. Includes all six identities racing for the final slot; separate six-process race observed exactly one receiver request and 1500 durable claims; killed-after-receipt process plus restart observed two receiver requests and 1500 claims. Redirect 301/302/303/307/308 fixtures each observed one request and one claim, never a resend.
- `CGO_ENABLED=0 go build -trimpath -o nano-brain-budget ./cmd/nano-brain` exit 0; SHA-256 `eb4560b1800f803ebb0cda9d77c1309e56db07e4f350c6f8cb12489b176c5f41`. Native fixture compilation exit 0; execution exit 0, 1.30s.
- Native fixture: **3 received requests, 3 durable attempts, 1 stored summary, 1 graph re-summary, 1 denied-quota error, ordinary document write OK**. The first request was a 503 and its retry consumed another claim. All transport was local; no paid requests or activation.
- `bash -n` on the verifier and retired restart/probe scripts exited 0; the key/probe helpers were not executed. Personal alias-guard passed before commit.
- Task budget: ≤15 USD API-equivalent / 2h, no children; model request/token/spend counters are not exposed to this worker and no quota savings are inferred. Independent cross-vendor review and live authoritative quota capability remain outside this local writer's completion.
