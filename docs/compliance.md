# Independent dispatch compliance (v2)

`bin/compliance-check` detects and verifies dispatch compliance independently of the
worker's report, conductor ledger and Phoenix. It is read-only. It queries only
`orchestration run-list`, `run-show`, `worker-list` and `worker-show`; it never launches, stops or repairs a
worker, runs preflight commands, modifies policy, or schedules automation.

## Invocation and decisions

```sh
# Explicit local host and Run; all pages and each detailed dispatch are inspected.
bin/compliance-check --host local --run run_EXACT \
  --trusted-authority /operator/exact-dispatch-mapping.json \
  --trusted-evidence /operator/preflight-receipts.json \
  --telemetry /operator/telemetry-observations.json

# Explicit discovery: enumerate visible local Runs without supplying Run IDs.
bin/compliance-check --host local --discover \
  --trusted-authority /operator/exact-dispatch-mapping.json \
  --trusted-evidence /operator/preflight-receipts.json \
  --telemetry /operator/telemetry-observations.json

# Historical, sanitized replay. Deliberately no receipt, item, ledger or trace.
bin/compliance-check --host local --run run_d59837de5a54 \
  --inventory tests/fixtures/compliance/asha-inventory.json \
  --trusted-authority tests/fixtures/compliance/asha-authority.json \
  --now 2026-11-24T05:30:00Z
```

JSON stdout is always the result for evaluated inputs, including unreadable source
files and failed runtime queries. Invalid CLI syntax exits 2 with argparse usage.
`ORCA_CLI_COMMAND` (then `ORCA`, then `orca`) selects the read-only executable.

| Result `status` | Default exit | Meaning |
|---|---:|---|
| `verified` | 0 | Live complete scoped inventory, every enumerated dispatch correlated and compliant, expected telemetry present on time |
| `no_work` | 0 | Live canonical Run existence confirmed, complete empty inventory and no expected mapping missing |
| `violation` | 2 | At least one independently bound non-OMP launch or exactly matched failed preflight gate |
| `unverified` | 3 | Cannot verify all required scope, launch, evidence or expected telemetry |
| `simulated_verified`, `simulated_no_work` | 3 | Offline replay only; cannot authorize production success |

There is no permissive exit mode. Missing telemetry cannot produce an overall pass.
Per-attempt `compliance` excludes telemetry; thus proven compliant preflight plus a
missing trace is `compliance: verified`, overall `status: unverified`. Conversely a
proven direct launch remains `violation` even when inventory is partial or both
telemetry sources are unavailable. Findings retain separate stable codes for
missing, failed, mismatched, late, expired, stale, invalid and replayed evidence.

Version 2 results require `provenance: live|offline_replay`, selected by the CLI
entry point, never by a field in input JSON. `--inventory` always selects offline
replay, with or without `--now`; qualified replay is explicitly simulated and never
exits 0. Asha replay violations remain actionable exit 2. Direct `check()` API calls
default to offline replay; production code explicitly supplies live provenance only
after collecting runtime receipts. The aggregate discovery result is always live.

Migration: `compliance-result`, `compliance-discovery`, `compliance-telemetry`, and
inventory snapshots now use version 2. Authority and preflight-evidence records
remain version 1. Update consumers to require the new output version and live
provenance for production success. Old v1 telemetry/snapshots are rejected as
unverified rather than silently upgraded. The Asha snapshot fixture was migrated
with its observed canonical Run confirmation; no preflight evidence was invented.

`schemas/compliance-result.schema.json` versions the result. Item 9's health
reporting can consume it without another automation; item 5's dashboard can display
aggregate `status`, per-attempt `compliance`, coverage and telemetry states. Neither
integration nor any live configuration is installed by this change.

## Coverage: only one explicit local Run

The `--run ID` path retains its explicit scope. No no-argument listing,
bound-Run fallback, fleet or remote claim is made. Its coverage boundary is Orca's
supervised and context-only dispatch records in the specified local Run, not all
Codex chats, UI launches, arbitrary terminals or agents that Orca never recorded as
dispatches. Collection first requires canonical
`run-show --environment local --id ID --json --full` with an exact returned
`result.run.id`, then uses
`worker-list --environment local --run ID --limit 100 --json --full`.
It follows opaque `nextCursor` unchanged and calls detailed `worker-show` for every
listed dispatch, including stopped workers and dispatches without item linkage.
Orca returns a successful empty worker list for nonexistent Run IDs, so that list
alone never proves genuine no-work. Missing/failed/malformed/mismatched canonical
confirmation sets `coverage.run_confirmed: false` and produces a structured
non-pass, including Runs that disappear between discovery and inspection.

Coverage verifies successful receipts, explicit `scope: {run: ID, source: flag}`,
same `_meta.runtimeId` across Run confirmation/pages/details, row/detail task and dispatch identities,
local host scope, valid dispatch time, consistent totals, page limits, cursor chain,
terminal page and unique dispatch IDs. Empty pages with `hasMore`, missing pages,
query failures, missing detail, non-informational warnings/permission gaps, duplicate
rows, orphan details, changed runtime, partial results and source-shape errors fail
closed. Collection is bounded at 1,000 pages; hitting that bound is incomplete.
There is no atomic inventory snapshot API: changing totals/duplicates are rejected;
a concurrent replacement that preserves the same count is not detectable here.
An upstream permission filter that silently conceals rows without a warning cannot
be detected by a consumer; coverage assumes the runtime truthfully reports its
scope, authorization gaps and totals. It does not prove host-wide authorization.

One warning is narrowly informational: `result.warnings` must be the one-element
array `["Showing LIMIT of TOTAL Dispatches, newest first; more are on later pages.
Follow page.nextCursor with --cursor."]` with those exact words and the page's exact
integer counts. Only worker-list may use it, and only with a full LIMIT-sized page,
TOTAL greater than LIMIT, `hasMore: true`, a nonempty opaque cursor, explicit flagged
scope and valid runtime identity. The normal checker still corroborates scope,
runtime, cursor progression, unique rows and terminal totals across every page.
Changed counts/text, additional warnings, permission/partial flags or a missing
cursor are never exempted. Run-list, run-show and worker-show accept no warnings.

`coverage` reports `mode`, `host`, `run`, `fleet: false`, complete/incomplete status,
page/row/detail counts, canonical Run confirmation, runtime ID and capture timestamp. A complete inventory does
not mean verified compliance. Both `scope_role_unverified` and missing mappings
keep known dispatch IDs visible in `attempts`; every expected but absent dispatch
produces `mapped_dispatch_missing`.

Freshness defaults to 300 seconds (`--max-age-seconds`). Live evaluation uses the
system clock after collection, with capture time at collection start. A replay
snapshot has `schema_version: 2`, `host`, `run`, `captured_at`, `run_confirmation`,
`pages` containing `{cursor, response}` and `details` keyed by dispatch ID containing
full Orca JSON receipts. Its source provenance must still be independently protected;
this format is not a signature. `--now` is permitted only with `--inventory` and records
the explicit historical evaluation time in `checked_at`. It does not turn an old
snapshot into evidence of current health. Snapshot timestamps must have offsets;
only Orca's exact legacy `YYYY-MM-DD HH:MM:SS` dispatch field is interpreted as UTC.
Input JSON is bounded to depth 64 and 100,000 traversed values before recursive
schema validation. Deep/malformed/nonfinite inputs and timestamp arithmetic overflow
produce structured non-pass results rather than tracebacks or local source paths.

## Explicit discovery of visible local Runs

`--discover` is mutually exclusive with `--run`, `--inventory` and `--now`. It
queries `run-list --environment local --limit 100 --json --full`, reads only each
row's `id`, follows opaque `result.nextCursor` unchanged, then applies the existing
per-Run collection/check logic to every discovered ID. `--full` is necessary because
the compact response omits `_meta.runtimeId`. No Run objective, task text or raw
runtime response is output. No cursor decoding, creation-time filtering, sort-order
assumption, previous-ID cache or stored schedule is used: every invocation enumerates
the current pages again. A newly visible Run therefore requires no caller-supplied
Run list and no launch interception. The CLI does not run periodically on its own.

`compliance-discovery.schema.json` versions the aggregate result. It includes:

- `scope.kind: visible_local_runs`, local host, and explicit false remote,
  unrecorded and ACL-hidden coverage claims;
- discovery completion, attempted Run pages, discovered/checked Run counts,
  command count, runtime ID, elapsed seconds and configured limits;
- per-Run existing checker results plus sanitized collection errors;
- prominent verified/unverified/violating dispatch counts and source states.

Coverage is **visible local Orca Runs**, not every Run or every host. ACL-hidden,
remote, deleted/unrecorded and non-Orca launch paths remain outside this enumeration.
The Run-list API supplies no atomic snapshot/total contract: a changing list that
does not expose duplicates, broken cursors or runtime-ID changes is not provably
stable. No timestamp or unverified ordering semantics are inferred from its cursor.

Every page requires a successful warning-free response, runtime identity, a `runs`
array and explicit `nextCursor` (null only for the terminal page). IDs must be
unique safe `run_...` identifiers; unknown identity layouts fail closed rather than
being guessed. Repeated/malformed cursors, duplicate/invalid IDs, failed queries,
permission warnings, changed runtime across discovery **and** worker queries,
partial per-Run inventory or exhausted limits mean incomplete coverage. Valid IDs
already seen are still checked, so a known direct bypass is not erased by another
page's failure. Trusted mapped Runs not visible in the scan remain explicit
`mapped_run_not_visible` findings, not silently excluded.

The defaults are `--discovery-max-runs 100`, `--discovery-max-pages 100`,
`--discovery-max-commands 1000`, `--discovery-max-seconds 60`, and
`--discovery-command-timeout 10`. Bounds must be positive and finite; command/run/page
counts are integers. The command budget is shared by Run pages, canonical Run
confirmation, worker pages and details. Each subprocess timeout is the smaller of the remaining scan budget and
the per-command timeout; after a bound is exhausted no additional subprocess is
issued. Reaching a bound while enumeration/checking remains incomplete is recorded,
never a successful truncation. Scan elapsed time exceeding its deadline also
fails closed. This is a bounded synchronous scan, not a process watchdog: Python
parsing/checking finishes before reporting an elapsed-time violation.

Authority, receipt and telemetry sources remain independently required for a
verified aggregate, including a trusted empty-source record for genuine no-work.
Missing/invalid sources are prominently unverified. Unknown scope or role for a
new dispatch is never inferred from its harness or labeled implement. The exact
separate trusted mapping and receipts described below still govern each attempt;
discovery creates neither authority nor retroactive gate evidence. A qualified OMP
attempt can verify while a separately mapped direct-Codex attempt produces a
violation in the same new Run. The aggregate uses the same exit codes: violation
takes precedence; otherwise incomplete/unverified input exits 3; only verified or
genuine no-work exits 0.

The deterministic injected runtime test performs a second scan exposing a new Run
with both direct and qualified OMP attempts, without supplying Run IDs to discovery.
No real launch is used. The existing sanitized Asha fixture remains a direct-harness
violation when its explicit retrospective trusted scope mapping is supplied.


## Authority is explicit, not inferred from a model

`--trusted-authority` is an **operator assertion of trusted provenance**, not a
claim that JSON becomes authoritative by being well-shaped. Protect this source
outside worker-writable paths, obtain it from an authorized task/dispatch record,
and review/retain its provenance. Do not derive it from worker prose, prompts,
telemetry, model names, an item title or `projection.role: worker`.

`compliance-authority.schema.json` requires a versioned `bindings` array. Each
binding supplies exact `host`, `run`, `dispatch`, `task`, unique launch `attempt`,
`profile`, conductor `role`, Orca `repo` and resolved `workspace`, plus expected
`telemetry_channels` (`ledger`, `trace`, or both) and `telemetry_deadline_s`.
Deadline is positive and at most one year. Exact task, repo and workspace must also
match the independent runtime detail. Do not reuse one binding for another retry.

For verified preflight, the binding must additionally pin these expectations:

- `base_sha`: immutable 40-hex Git base; a branch name is insufficient;
- `policy_sha`, `playbook_version`, `spec_version`, `spec_sha` (SHA-256);
- approved positive `max_cost_usd`, positive integer `max_duration_s`;
- exact selected OMP `selector` including provider/model/effort.

Missing preflight expectations produce `preflight_expectation_missing` without
hiding a dispatch whose scope and role are independently known. This separation
allows honest retrospective scope mapping for a known bypass without inventing a
base SHA, spec, budget or successful preflight. Such a mapping is not a receipt.

The harness is proved only by stored detailed
`worker.startOptions.launch.effective.agent`. A missing, null, blank, non-string or
malformed effective value is unknown; nominal/requested options and legacy
`startOptions.agent` are diagnostic hints, never actual-launch proof. Conflicting
valid nominal/effective agents produce `harness_conflict` plus `harness_unverified`
and no proved harness. A supported factual effective agent does not require a
nominal hint. Model selection is checked separately against `launch.effective.model`:
OpenAI/Codex models through `omp` are not direct-Codex violations. Unknown scope/role
remains `scope_role_unverified`, never a blanket violation inferred from model names.

## Strict preflight receipts and provenance limit

`--trusted-evidence` similarly asserts an operator-trusted evidence source; no
signature verification or runtime-issued preflight receipts exist in this toolkit.
A worker report, an operator-edited success claim without independently retained
artifacts, global policy validity, a healthy endpoint and a trace are **not**
authoritative preflight. With unavailable or untrusted receipts, omit this option:
results stay unverified even if today's policy check would pass. Protect both
mapping and receipts from the workers they govern. An attacker able to replace
these operator sources can forge assertions; this checker is not a trust root.

`compliance-evidence.schema.json` requires version 1 and a `records` array. Each
record repeats **all** pinned identity/contract/cap fields, plus unique `receipt_id`,
`issued_at`, `expires_at` and a `gates` object. Receipt IDs cannot be reused and
multiple receipts for one exact dispatch are quarantined as `evidence_replayed`,
not resolved by last-write-wins. The same receipt cannot authorize another run,
dispatch or attempt. Scope mapping is never inferred from a receipt.

For each of `policy-check`, `alias-guard`, `pick`, `baseline`, `budget`, a gate
requires `status: pass`, integer `exit: 0`, offset-bearing `checked_at`, and
`artifact_sha` (64-hex SHA-256 of the retained observation artifact). Unknown fields,
nonfinite caps, malformed records and unsupported versions fail closed. Gates may
be absent so each missing gate is reported separately rather than inferred pass.
A failed gate is reported independently of missing/late gates. A receipt for the
wrong attempt cannot accuse the current attempt of a failed preflight.

The receipt must be issued at/before the independent dispatch timestamp and valid
through that launch. Gates must finish at/before both issuance and launch. Receipt
and gate ages at launch may not exceed 3,600 seconds (`--preflight-ttl-seconds`).
Expiry is evaluated at launch, not at today's replay time: a valid historical
receipt does not become false merely because it has since expired.

The trusted producer must retain real read-only command observations bound to the
record's profile/repo/base/policy/spec/caps: policy-check exit 0; alias-guard for the
exact checkout exit 0; pick for the exact role exit 0 with the recorded selector;
all baseline commands on that immutable base in a clean worktree exit 0; and the
approved budget/spec artifact. The checker compares exact assertions and artifact
hashes, not the arbitrary contents of command stdout. Orca detail stores a base
branch, not a verified immutable Git SHA; the base and clean-baseline attestation
therefore remain dependent on the trusted producer. No retroactive preflight is
run or manufactured by this CLI. A future authenticated producer is separate work,
not silently supplied by worker testimony or a launch wrapper here.

## Telemetry is a separate observation

Version-2 `compliance-telemetry.schema.json` supplies `observations` bound by exact
host/run/dispatch/attempt/channel. Each has offset-bearing `observed_at` and `status`; `present`
additionally requires a clean `reference: sha256:<64 hex>` to an explicit retained
observation artifact containing the independently checked matching record/trace.
No prompt, trace body, URL query, local path or application content is printed.
The consumer must trust the observer to inspect that artifact; a digest alone does
not fetch or authenticate it. Optional `endpoint_live` is deliberately ignored for
compliance: endpoint liveness cannot substitute for a matching trace.

The output carries a per-channel deadline derived from independent launch time.
An available source with no matching observation is `pending` until its deadline,
then `missing`. Missing/invalid source is `unavailable`, never an empty successful
query. Explicit missing/quarantined/unavailable/degraded/stale/late observations stay
separate; expired pending becomes missing. A present observation whose `observed_at`
is after the configured deadline is `late`, even if its endpoint is healthy; it
cannot become a pass by refreshing liveness. If also stale, `telemetry_stale` is
retained alongside the late status. Future/pre-launch timestamps, duplicates and
present-without-reference are quarantined. Deadline overflow gives quarantined
channels with null deadlines and `telemetry_deadline_invalid`, never a fabricated
deadline or traceback. Every expected channel must be present and on time for exit 0.
Only channels explicitly expected by the trusted mapping are required; an optional
trace must not be silently promoted to mandatory or vice versa by endpoint health.

## Asha fixture and activation boundary

The sanitized Asha fixture replays local Run `run_d59837de5a54`, task
`task_ac8337cc53e4`, dispatch `ctx_4694c17f07da`, stopped after a stored direct
`startOptions.agent: codex` launch at `2026-11-24 04:56:36` UTC. Detailed effective
model is null; the compact Codex/model label comes from item 22's observation and
is not used as harness proof. Only launch identities/metadata are retained; no
prompt, app content, item linkage, receipt, ledger or trace is included.

The separate fixture authority is a retrospective **test** mapping: personal and
implement come from coordinator item 22/23 evidence, not `projection.role`. It
intentionally omits unknown preflight expectations. It is not an authenticated
runtime receipt or a production registry. With this explicitly trusted scope
mapping, replay reports `direct_harness`, `evidence_missing`, missing preflight
expectations and unavailable telemetry, exit 2. Without it, the same dispatch
remains visible but scope/role is unverified, exit 3.

**Not enforced at the Orca calling path.** This fail-closed consumer exit cannot
prevent direct Orca launches. Hard enforcement requires an Orca runtime admission
point covering CLI/API/UI/reuse, or a separately authorized privileged broker with
all alternative launch paths closed. That is a separate security/owner decision.
No such control, automation, receipt producer, protected registry, telemetry
observer, schedule or service change is activated here. A caller must explicitly
run this check and honor its exit code; doing so still does not close bypass paths.
