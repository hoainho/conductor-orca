# Local conductor observability (O1)

Agent traces stay on this Mac: OpenTelemetry Collector Contrib `0.165.0` (pinned by digest)
receives OTLP on loopback, enforces a **fail-closed, metadata-only policy**, and
exports to Arize Phoenix `15.10.0`.

**Storage (actual).** Phoenix uses its own SQLite file `/data/phoenix.db` on the
Docker named volume `conductor-observability_phoenix-data`. It does not use or
connect to `nanobrain-pg` or `lingualive-memory-pg` (conductor-ops section 06
describes shared Postgres; this deployment deliberately does not).

## Run it

```sh
docker compose -f ops/observability/docker-compose.yml up -d
docker compose -f ops/observability/docker-compose.yml ps
open http://127.0.0.1:6006
```

| Address | Purpose |
| --- | --- |
| `127.0.0.1:4317` | Collector OTLP/gRPC |
| `127.0.0.1:4318` | Collector OTLP/HTTP (`/v1/traces`) |
| `127.0.0.1:6006` | Phoenix UI, REST API, OTLP target of the Collector |

Only loopback ports are published. Phoenix needs `OPENSSL_armcap=0` on this host
(SIGILL in OpenSSL's CPU probe); it is set in the compose file.

Stop (data kept): `docker compose -f ops/observability/docker-compose.yml down`.
`down -v` permanently deletes the trace database. Phoenix has no TTL here; the
volume grows until deleted.

## What gets ingested (and what does not)

| Source | Path | Notes |
| --- | --- | --- |
| omp | omp's own OTLP exporter | needs `OTEL_EXPORTER_OTLP_ENDPOINT` (see below); sends nothing without it |
| Jev | **push**: `bin/jev-ask` emits one `conductor.jev` span per call | metadata only (profile, item, purpose, answer count, confidence numbers, latency, tokens) |
| Ledger | `bin/observer-run` writes and emits for wrapped attempts; `bin/ledger-span` replays | `bin/observer-scan` generates importable rows for discovered unwrapped sessions. |
| Claude Code workers | OTLP via per-process env | Use `observer-run` at the launch entry point for run totals and the ledger. |
| Codex | `[otel]` config plus `OTEL_RESOURCE_ATTRIBUTES` (below) | one isolated turn verified into Phoenix; **not activated** for Orca workers |
| `~/.conductor/judge.log` | not read | Jev spans are pushed at call time instead |
| `~/.conductor/events.log` | **not ingested at all** | no path exists yet |

The Collector does not tail `ledger`, `judge.log` or `events.log`; storage is
SQLite, not Postgres; Codex is not live. See the [owner rollout proposal](../proposals/observer-rollout.md)
for runner wiring; no production launcher settings are applied by this repo.
Codex emits ~1,280 internal spans per turn; only `session_task.turn`,
`handle_responses` and `codex.exec` survive.

## Collector policy (fail closed, all profiles)

The loopback receiver accepts payloads from any local process, so every
sender-controlled field is untrusted. Policy is derived **by the Collector**
and generated from field tables (`ops/observability/render_collector_config.py`;
`--check` fails if `otel-collector.yaml` or the field list below is stale).

* **Profiles.** `conductor.profile` on the *resource* must be a string that
  matches `CONDUCTOR_KNOWN_PROFILES` (pipe-separated, default `personal`, set in
  `docker-compose.yml`) and `^[a-z0-9][a-z0-9-]{0,31}$`. Missing, non-string,
  unknown, differently-cased or spoofed values go to the fixed project
  `conductor-quarantine`. The Phoenix project is always
  `conductor-<validated profile>`; a sender's `openinference.project.name` and a
  span-level `conductor.profile` are ignored/dropped.
* **Metadata only for every profile, including `personal`.** One shared ingress;
  `conductor.capture_content` is forced to `false`.
* **Allowlists, not blocklists**, in every context (resource, scope, span, span
  event). Attributes not listed below are deleted. This removes prompts,
  responses, tool arguments/results, OpenInference `input.*`/`output.*`/
  `llm.*_messages`, event and scope attributes, paths, hostnames, URLs and every
  stable identity field (`user.*`, `organization.id`, `session.id`, conversation,
  request and response IDs, emails).
* **Value rules, not truncation.** Every retained attribute must satisfy a type
  or known-value rule; a violation deletes the attribute (numbers, booleans,
  status codes) or replaces it with `other` (strings). A sentence in `model`,
  `stop_reason`, `conductor.purpose`, a token count and so on therefore never
  reaches Phoenix. Residual risk, stated plainly: a string field that is a
  single token (a model, item, purpose, ledger id or provider name) is still
  sender-chosen, so a hostile local sender can smuggle a 64-character
  no-whitespace string through it. The redaction processor (email, bearer, API
  key, JWT patterns) is the last scrub on those.
* **Names and status.** Span names must be known values; `chat <model>`-style
  names collapse to the bare kind, everything else becomes `unclassified` and
  the span is **dropped** (this also removes ~1,270 internal Codex spans per
  turn). Event and scope names become fixed strings; status text and
  `trace_state` are cleared.
* **Links are removed from every span.** Collector `0.165.0` supports
  `set(span.links, nil)`, which clears all link attributes, trace state and
  target IDs regardless of the (sender-controlled) instrumentation scope. There
  is no Claude Code exception. A `filter/drop` backstop drops any span that still
  has links after sanitizing, so a regression fails closed (the image pin and
  the probe guard against that). The probe verified, at Collector egress, a
  linked span that claims the Claude Code scope: it arrives with its metadata
  and zero links. Clients whose spans only differ by links are kept, not
  dropped, so there is no model-span loss from this rule.

Exact retained fields (generated):

<!-- fields:start (generated) -->

**Numbers** (int or double; anything else is deleted): `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`, `gen_ai.usage.cache_creation.input_tokens`, `gen_ai.usage.cache_write.input_tokens`, `gen_ai.response.time_to_first_chunk`, `omp.gen_ai.usage.total_tokens`, `omp.gen_ai.cost.estimated_usd`, `omp.gen_ai.cost.input_usd`, `omp.gen_ai.cost.output_usd`, `omp.gen_ai.agent.chats.count`, `omp.gen_ai.agent.chats.total_latency_ms`, `omp.gen_ai.agent.cost.estimated_usd.total`, `omp.gen_ai.agent.errors.count`, `omp.gen_ai.agent.step.count`, `omp.gen_ai.agent.step.number`, `omp.gen_ai.agent.tools.count`, `omp.gen_ai.agent.tools.ok.count`, `omp.gen_ai.agent.tools.error.count`, `omp.gen_ai.agent.tools.aborted.count`, `omp.gen_ai.agent.tools.blocked.count`, `omp.gen_ai.agent.tools.skipped.count`, `omp.gen_ai.agent.tools.timeout.count`, `omp.gen_ai.agent.tools.total_latency_ms`, `omp.gen_ai.agent.usage.input_tokens.total`, `omp.gen_ai.agent.usage.output_tokens.total`, `omp.gen_ai.agent.usage.total_tokens.total`, `omp.gen_ai.agent.usage.cache_read.input_tokens.total`, `omp.gen_ai.agent.usage.cache_creation.input_tokens.total`, `omp.gen_ai.agent.usage.reasoning.output_tokens.total`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_creation_tokens`, `duration_ms`, `first_content_ms`, `ttft_ms`, `interaction.duration_ms`, `interaction.sequence`, `attempt`, `codex.turn.token_usage.input_tokens`, `codex.turn.token_usage.output_tokens`, `codex.turn.token_usage.total_tokens`, `codex.turn.token_usage.cached_input_tokens`, `codex.turn.token_usage.non_cached_input_tokens`, `codex.turn.token_usage.cache_write_input_tokens`, `codex.turn.token_usage.reasoning_output_tokens`, `codex.usage.total_tokens`, `codex.usage.reasoning_output_tokens`, `conductor.answer_count`, `conductor.latency_s`, `conductor.confidence_min`, `conductor.confidence_mean`, `conductor.requests`, `conductor.duration_s`, `conductor.cost_api_equiv_usd`, `conductor.exit_code`, `conductor.virtual_day`, `conductor.route_switches`

**Booleans** (anything else deleted): `success`

**HTTP status codes** (int, or a string of exactly 100-599; else deleted): `http.response.status_code`, `http.status_code`

**Strings** (full match of the rule, otherwise replaced by `other`):

| Attribute | Allowed value (regex) |
| --- | --- |
| `gen_ai.request.model` | `^@?[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,63}$` |
| `gen_ai.response.model` | `^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,63}$` |
| `model` | `^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,63}$` |
| `gen_ai.provider.name` | `^[a-z][a-z0-9_.-]{0,31}$` |
| `gen_ai.system` | `^[a-z][a-z0-9_.-]{0,31}$` |
| `gen_ai.operation.name` | `^(chat|invoke_agent|execute_tool|text_completion|embeddings|generate_content)$` |
| `stop_reason` | `^(end_turn|stop|tool_use|toolUse|tool_calls|max_tokens|length|stop_sequence|content_filter|refusal|pause_turn|error|aborted|timeout|completed|cancelled)$` |
| `conductor.stop_reason` | `^(end_turn|stop|tool_use|toolUse|tool_calls|max_tokens|length|stop_sequence|content_filter|refusal|pause_turn|error|aborted|timeout|completed|cancelled)$` |
| `span.type` | `^(interaction|llm_request|tool|tool_execution|hook|blocked_on_user)$` |
| `speed` | `^(normal|fast)$` |
| `effort` | `^(minimal|low|medium|high|xhigh|max|none)$` |
| `omp.gen_ai.request.reasoning.effort` | `^(minimal|low|medium|high|xhigh|max|none)$` |
| `llm_request.context` | `^[a-z][a-z_-]{0,31}$` |
| `query_source_safe` | `^[a-z][a-z_-]{0,31}$` |
| `error.type` | `^[A-Za-z][A-Za-z0-9_.]{0,63}$` |
| `conductor.item` | `^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$` |
| `conductor.purpose` | `^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$` |
| `conductor.ledger.id` | `^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$` |
| `conductor.ledger.role` | `^[a-z][a-z_-]{0,31}$` |
| `conductor.ledger.status` | `^[a-z][a-z_-]{0,31}$` |
| `conductor.bot` | `^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$` |
| `conductor.task` | `^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$` |
| `conductor.dispatch` | `^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$` |
| `conductor.retry_of` | `^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$` |
| `conductor.account` | `^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$` |
| `conductor.harness` | `^(omp|claude)$` |
| `conductor.run_id` | `^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$` |

**Span names** (known values; anything else becomes `unclassified` and the span is dropped; a leading `chat `, `invoke_agent ` or `execute_tool ` suffix is collapsed to the bare kind): `chat|invoke_agent|execute_tool|conductor[.](jev|ledger)|claude_code[.](interaction|llm_request|tool|tool[.]blocked_on_user|tool[.]execution|hook)|session_task[.]turn|handle_responses|codex[.]exec`

**Resource attributes kept**: `conductor.profile`, `conductor.capture_content`, `openinference.project.name`, `service.name`, `service.version`, `telemetry.sdk.name`, `telemetry.sdk.language`, `telemetry.sdk.version`, `os.type`, `host.arch`, `process.runtime.name`, `process.runtime.version`, `conductor.run_id`, `conductor.bot`. Service/runtime values must match `^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$` or become `other`. `conductor.run_id` and `conductor.bot` use the matching span rules above and are copied onto native spans.

<!-- fields:end -->

Validate and probe the policy with the pinned image (disposable container on
`127.0.0.1:14318`, synthetic data, file exporter standing in for Phoenix so the
Collector's egress is observed directly; touches nothing else):

```sh
python3 ops/observability/render_collector_config.py --check   # config + this field list are current
docker run --rm --network none -e CONDUCTOR_KNOWN_PROFILES=personal \
  -e OTLP_GRPC_ENDPOINT=127.0.0.1:4317 -e OTLP_HTTP_ENDPOINT=127.0.0.1:4318 \
  -e PHOENIX_ENDPOINT=http://127.0.0.1:6006 \
  -v "$PWD/ops/observability/otel-collector.yaml:/etc/otelcol/config.yaml:ro" \
  otel/opentelemetry-collector-contrib:0.165.0@sha256:e40d61f10c9a617cca1ffd1be4d7e2b3a4b0f0001798ff07e58cabe82e618cea \
  validate --config=/etc/otelcol/config.yaml
python3 ops/observability/collector_probe.py            # exit 0 iff all assertions hold
O1_DOCKER_TESTS=1 python3 -I -m unittest discover -s tests -t .   # same probe inside the suite
```

### New profile

1. Add it to `CONDUCTOR_KNOWN_PROFILES` (for example
   `CONDUCTOR_KNOWN_PROFILES='personal|client-a' docker compose -f ops/observability/docker-compose.yml up -d --no-deps --force-recreate otel-collector`).
2. Give its senders `conductor.profile=client-a` (resource attribute). Its
   Phoenix project `conductor-client-a` appears on first span. Nothing else
   to set; there is no per-profile content switch.

### Content capture

Off for every profile; there is no switch. Enabling it would need a separate,
explicitly approved content-enabled receiver and pipeline, which this change
deliberately does not add. Prompt/response bodies stay in the local agent
transcripts, not in Phoenix.

## omp

`omp 19.1.0` has `telemetry.otlpExportEnabled=true`, which is only a gate. With
no `OTEL_EXPORTER_OTLP_ENDPOINT` (or trace-specific endpoint) it exports
nothing; there is no default endpoint. To send:

```sh
export OTEL_TRACES_EXPORTER=otlp OTEL_LOGS_EXPORTER=none OTEL_METRICS_EXPORTER=none
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318
export OTEL_RESOURCE_ATTRIBUTES='conductor.profile=personal'
omp -p --model @chore 'Reply exactly: observability-ok'
```

For all new OMP processes using the default config root, put the following in
`~/.omp/.env` (verified with OMP 19.4.7). Back up the file if it exists and
merge only these keys; keep mode `0600`. OMP reads them privately, without
exporting them to other tools or requiring a restart of Orca, Phoenix, or the
Collector. The earlier per-process variables still override the dotenv values.

```dotenv
OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://127.0.0.1:4318/v1/traces
OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf
OTEL_TRACES_EXPORTER=otlp
OTEL_LOGS_EXPORTER=none
OTEL_METRICS_EXPORTER=none
```

Do not assign a global `conductor.profile`: unlabelled native spans go to
`conductor-quarantine`. Use `bin/observer-run` to supply verified profile and
run metadata; `bin/observer-check` can attribute native spans only when the
running Collector keeps `conductor.run_id`. Restore the saved dotenv keys (or
remove these entries if newly added) to roll back.

`ops/observability/omp-telemetry-off.yml` disables the exporter for comparisons.
Measured overhead: indistinguishable from run-to-run model latency
(on 1.7-3.7 s, off 1.9-2.6 s, 3 runs each).

## Toolkit emitter (`conductor_orca/otel.py`)

* Loopback only. The endpoint (explicit argument, `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`
  or `OTEL_EXPORTER_OTLP_ENDPOINT`) must be `http://127.0.0.1:4318/v1/traces` or
  `http://[::1]:4318/v1/traces`: scheme `http`, literal address (not
  `localhost`, no hostnames or numeric aliases), port 4318, exact path, no
  credentials, query or fragment. Anything else is rejected before any socket is
  opened. The transport ignores `*_proxy` variables and refuses redirects.
* Best effort: a rejected endpoint, down Collector or HTTP error never fails the
  tool; one line per process is appended to `~/.conductor/otel.log`.
* `bin/jev-ask` builds its span inside a guard, so malformed judge metadata
  (bad latency, non-dict usage, non-dict answers) cannot change the judge
  result. Answers are never exported; error text is not exported either.

## Ledger export (`bin/ledger-span`)

```sh
CONDUCTOR_PROFILE=personal bin/ledger-span
```

Delivery semantics are **at-least-once with a local checkpoint, not
exactly-once**:

* A record is marked sent (in `~/.conductor/ledger-span-state.json`) only after
  the Collector accepted its span. Failed sends stay unsent and retry next run.
* Exporters are serialized with an exclusive lock on the state file's `.lock`.
* The checkpoint is test-written before anything is sent; if it is not writable
  nothing is sent and the result reports `state_saved:false` with an error.
* If saving fails after spans were accepted, the run stops and reports
  structured partial progress (`exported`, `unsaved`, `state_saved:false`,
  `error`) and exits 2. Those records stay unmarked and will be re-sent.
* Each span's trace/span ID is derived from the record fingerprint, so a re-send
  reuses the same IDs. Whether the backend collapses such a duplicate is a
  property of Phoenix, not a guarantee of this tool. Observed once on Phoenix 15.10:
  two synthetic records exported twice with the same IDs appeared once each.

Output is one JSON object; exit 0 means no error, 2 means lock/checkpoint
trouble.
Malformed observer rows count as `failed` without stopping replay. Unwrapped
session imports and non-run events do not create summary spans.

## Run coverage (`bin/observer-run`, `bin/observer-check`)

The wrapper journals a new run before process launch, reads only metadata from
the run's own OMP or Claude Code transcript, and appends a provenance-stamped
ledger row before attempting OTLP. The ledger deduplicates by `(run_id, event_type)`
(`run` by default); `ledger-append` refuses duplicates with exit 2. Use `verdict`
or `update` for a separate event, not a replacement run row. When observer run
provenance is unavailable, the row has null provenance fields and the flag
`provenance_unavailable`; emission and the child exit code are unaffected. A
transport failure leaves the row available for `bin/ledger-span`
replay with the same span IDs and timestamps. The summary has the last observed
model/provider/account, route-switch count, attempt and optional handoff source
and virtual day. Native traces can be correlated with `conductor.run_id`; the
summary is not the parent of independent native traces. Exit 0 is a successful
process, not an accepted review. Missing usage is unknown, not zero.

`bin/observer-check` joins local evidence and Phoenix by run ID, reporting per
bot:

* `seen`: journaled attempts started in the last 24 hours, plus distinct OMP or
  Claude Code session IDs modified in that window with no journal entry.
* `traced`: seen runs with a verified `conductor.ledger` summary trace ID.
* `ledgered`: seen runs with a run row (verdicts and updates don't count).
* `native_traced`: seen runs with a non-summary span carrying `conductor.run_id`.
* `unwrapped_sessions`: the subset of `seen` discovered from session files alone.

The check is read-only. It reads only names and modification times under
`~/.omp/agent/sessions` and `~/.claude/projects`, respecting `PI_CODING_AGENT_DIR`
and `CLAUDE_CONFIG_DIR`. `--omp-sessions` and `--claude-projects` override those
locations. For unwrapped sessions the working directory must match a known bot
directory, a new worktree confirmed by a dispatch receipt in the ledger, or a
supplied `--bot-root BOT=/absolute/cwd` (repeatable); otherwise the bot is
`unknown`. An explicit `--bot-root` overrides dispatch attribution. An existing
placement or reuse of a previously created path does not establish bot ownership.
File modification time indicates activity, not when the process started or how
many times it was resumed. Native spans without a run ID cannot be counted as matched.

`bin/observer-scan` accepts the same path and bot options and prints JSON Lines
for unwrapped sessions that lack a ledger row. It does not write files or send
telemetry. To import, review the output and pass each JSON object to
`bin/ledger-append` on stdin. The row records session activity only: no inferred
duration, model or result, and no retroactive summary span. Ledger provenance
on import records the configuration at import time, not at session start.

Dispatch ledger updates provide path attribution only. They do not count as
observer runs, write a run journal, or emit a trace. Orca `worker-start --agent`
does not accept per-launch environment or command overrides; wrapping the actual
worker process for telemetry requires support at the Orca launcher.

### Local session effectiveness and dispatch outcomes

`bin/session-report` reads the personal ledger and owned local session buckets
for the last seven rolling days. Use `--by-task` for item/lineage summaries and
per-dispatch metrics, and `--since`/`--as-of` to pin a launch window. `--profile`
scopes the report; journals in or below another company's worktree and journals
in shared worktrees are excluded. Ambiguous and reused journals are not billed
to any candidate. The report prints coverage,
nearest-rank p50/p95 over observed sessions, and wall time alongside active
time (wall time minus each gap strictly longer than 15 minutes). Orca launch
and completion timestamps bound measured activity when available. Model groups
use the launch selector; attempt details list the observed models. OMP
auxiliary model requests and persisted subagents are counted; unpersisted
activity cannot be measured. Usage counts and USD estimates are based on
recorded data, not invoices or subscription limits; missing estimates are `NA`.

To require a final result before starting another implement/repair on the same
item and lineage, add `"require_outcome_from": "<UTC rollout timestamp>"` to
`profiles/<profile>.json` in the policy directory. A set
`CONDUCTOR_REQUIRE_OUTCOME_FROM` overrides the profile, even when set to an
empty string to disable the gate. With neither setting, the gate is disabled.
Pre-cutoff launches, review dispatches, and quota handoffs are not blocked.
A future cutoff warns and leaves the gate inactive. A missing lineage warns and
falls back to the task ID when present; set an explicit lineage to match after
a task ID change. Unconfirmed Orca status warns and allows the launch. The gate
and report skip malformed or incomplete ledger rows and warn with the count.

After observing the review, test artifact, or owner decision, record the
outcome of the exact ended dispatch (uses the same `ORCA_LEDGER` as `dispatch`):

```sh
bin/ledger-append result --profile personal --dispatch ctx_example \
  --outcome send_back --evidence review:ctx_review
```

Use `accepted`, `send_back`, `failed`, or `abandoned`. The reference identifies
the evidence the operator inspected; the command verifies the Orca dispatch
state, not the evidence contents. Neither `worker_done` nor `observer-run`
exit status is a final outcome. Legacy final ledger rows without evidence still open the gate
for compatibility; the gate alone does not guarantee evidence exists.

Identical result retries are idempotent. To correct a mistake, use `--replace LINE`
with the current result's 1-based ledger line (reported when an ordinary write
conflicts) and a new evidence reference:

```sh
bin/ledger-append result --profile personal --dispatch ctx_example \
  --replace 42 --outcome accepted --evidence test:rerun
```

This appends a result that references the superseded line; the old line stays
intact. The report and gate use the new result. A concurrent correction that
already replaced the named line makes a second correction fail as stale.

Counts use the latest launch per job (item, lineage and role) in each view.
Only `implement` and `fix` role/model groups show a `success` fraction:
`accepted / final`, with `final` and `missing` shown alongside it. Review
conclusions show `accepted`, `send_back`, and `missing` counts, not successes.
`overdue` lists dispatches confirmed ended over 24 hours ago without a result
or a successor linked by `retry_of`. `overdue_unknown` counts dispatches launched
over 24 hours ago that have no result or successor and whose status is unknown.
A terminal dispatch with no usable end time is also unknown. The report warns
once with the total number of unknown statuses and excludes those attempts from
usage and time metrics; an otherwise matching session is marked `status_unknown`.
Repair rounds report the highest recorded
round per writer lineage in each group, without counting its quota handoffs.

See [apply and rollback](../proposals/observer-rollout.md) for exact launch commands.

## Orca-launched workers (owner applies; nothing here was applied)

Scope environment by bot and profile, at the actual worker launch boundary.
See the rollout proposal for exact variables and rollback. Do not set a common
`conductor.profile` in the login/session environment of a multi-profile Orca.

**Claude Code** (2.1.330) emits trace spans only when **both**
`CLAUDE_CODE_ENABLE_TELEMETRY=1` and `CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1` are
set, with `OTEL_TRACES_EXPORTER=otlp`. Keep the four `OTEL_LOG_*` flags at `0`
(explicitly off). The Collector would drop content anyway; the flags keep it from
leaving the process at all. Verified cheap-turn recipe that touches no global
config:

```sh
cd "$(mktemp -d)" && CLAUDE_CODE_ENABLE_TELEMETRY=1 CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1 \
  OTEL_TRACES_EXPORTER=otlp OTEL_LOGS_EXPORTER=none OTEL_METRICS_EXPORTER=none \
  OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 \
  OTEL_LOG_USER_PROMPTS=0 OTEL_LOG_TOOL_DETAILS=0 OTEL_LOG_TOOL_CONTENT=0 OTEL_LOG_ASSISTANT_RESPONSES=0 \
  OTEL_RESOURCE_ATTRIBUTES='conductor.profile=personal' \
  claude -p --model haiku --no-session-persistence --setting-sources "" \
    --strict-mcp-config --mcp-config '{"mcpServers":{}}' --tools "" -- 'Reply exactly: ok'
```

**Codex** (`codex-cli 0.171.0`) reads telemetry from its user-level `[otel]`
configuration, and its `span_attributes` are span-level only, so the profile must
also arrive as a *resource* attribute: set `OTEL_RESOURCE_ATTRIBUTES` in the
worker environment (without it the spans go to `conductor-quarantine`; Codex's
own `env` resource attribute is not used for routing). The owner may merge this
into `~/.codex/config.toml` (this task does not touch it):

```toml
[otel]
environment = "personal"
exporter = "none"
metrics_exporter = "none"
log_user_prompt = false
log_agent_responses = false
trace_exporter = { otlp-http = { endpoint = "http://127.0.0.1:4318/v1/traces", protocol = "binary", headers = {} } }
```

Verified isolated, per-invocation recipe (nothing written to `~/.codex/config.toml`;
`--ephemeral` skips session persistence):

```sh
cd "$(mktemp -d)" && OTEL_RESOURCE_ATTRIBUTES='conductor.profile=personal' codex exec --ephemeral \
  --skip-git-repo-check -s read-only -C "$PWD" -c 'otel.environment="personal"' -c 'otel.exporter="none"' \
  -c 'otel.metrics_exporter="none"' -c 'otel.log_user_prompt=false' -c 'otel.log_agent_responses=false' \
  -c 'otel.trace_exporter={otlp-http={endpoint="http://127.0.0.1:4318/v1/traces",protocol="binary",headers={}}}' \
  'Reply exactly: ok'
```

For another profile change `OTEL_RESOURCE_ATTRIBUTES` and add the profile to
`CONDUCTOR_KNOWN_PROFILES`. Runtime limits: the user's global Codex hooks still
run during `codex exec` (they are outside this change); the turn used the
account's normal model.

## Privacy summary

Loopback ports only; metadata-only allowlists with value rules on every resource/scope/span/event; links removed;
unknown profiles quarantined; identity fields never stored; redaction on what
remains; Phoenix data lives in one named volume with no TTL. Spans exported
before this policy existed (for example earlier omp spans that carried
session/user identifiers) stay in the Phoenix volume until it is pruned.

## Known limitations / rollout items

* `events.log` is not ingested and `judge.log` is not tailed. Unwrapped OMP and
  Claude Code sessions require an explicit import; native Codex is not inventoried.
  Hard-killed attempts can remain seen-only. Replay is manual unless scheduled
  by the owner.
* Single-token string fields remain sender-chosen (see Value rules).
* Ledger delivery is at-least-once, not exactly-once.
* SQLite, not Postgres, backs Phoenix.
* N4: A zero-token OMP call with zero recorded cost can make a session's estimated cost `NA`.
* N6: Parallel reviews for the same item and lineage collapse to the latest review in a summary.
* N8: Session matching by cwd and time can include an unrelated manually opened session even if the model differs.
* N13: The 30-second Orca query deadline can leave run status `NA`. Metrics and
  the confirmed overdue list are incomplete when the report warns about unknown status.
* N14: Cost recorded only on a pending run row is not reflected in the report's `paid_usd`.
