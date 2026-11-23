# Local conductor observability (O1)

Agent traces stay on this Mac: OpenTelemetry Collector Contrib `0.120.0`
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
| ledger | **explicit ingestion**: run `bin/ledger-span` | reads `~/.conductor/orca-ledger.jsonl` and `~/.conductor/ledger/*/result.json`; nothing runs it automatically |
| Claude Code workers | OTLP via env (below) | spans only; not active until the owner applies the env |
| Codex | `[otel]` config (below) | documented and parser-checked, **not activated** |
| `~/.conductor/judge.log` | not read | Jev spans are pushed at call time instead |
| `~/.conductor/events.log` | **not ingested at all** | no path exists yet |

Gaps against the conductor-ops section 06 contract, stated plainly: the
Collector does not tail `ledger`, `judge.log` or `events.log`; storage is SQLite,
not Postgres; Codex is not live; nothing schedules `bin/ledger-span`. These are
rollout items for the coordinator, not hidden behaviors.

## Collector policy (fail closed, all profiles)

Policy is derived **by the Collector**; senders cannot change it.

* **Profiles.** `conductor.profile` on the resource must be a string that matches
  `CONDUCTOR_KNOWN_PROFILES` (pipe-separated, default `personal`, set in
  `docker-compose.yml`) and `^[a-z0-9][a-z0-9-]{0,31}$`. Missing, non-string,
  unknown, differently-cased or spoofed values go to the fixed project
  `conductor-quarantine`. The Phoenix project is always
  `conductor-<validated profile>`; a sender's `openinference.project.name` is
  overwritten.
* **Metadata only for every profile, including `personal`.** There is one shared
  ingress and no content-enabled receiver. `conductor.capture_content` is
  forced to `false`; sender values are ignored.
* **Allowlists, not blocklists**, in every context: resource, scope, span, span
  event. Kept span fields are model, provider, token counts, durations, HTTP
  status codes, finish/stop reasons, a few `conductor.*` metadata fields, and
  Claude Code's numeric/boolean request fields. Prompts, responses, tool
  arguments/results, OpenInference `input.*`/`output.*`/`llm.*_messages`, event
  attributes, scope attributes and every stable identity field
  (`user.*`, `organization.id`, `session.id`, conversation/request/response IDs,
  emails) are dropped because they are not on the list.
* **Names and status.** Span names are normalized to a fixed set
  (`chat`, `invoke_agent`, `execute_tool`, `conductor.jev`, `conductor.ledger`,
  `claude_code.*`) or `unclassified`. Event and scope names become fixed
  strings. Status text and `trace_state` are cleared. Remaining string values
  pass through the redaction processor (email, bearer, API keys, JWT).
* **Links.** OTTL in Collector 0.120 has no span-link context, so link
  attributes cannot be sanitized per key. Any span that carries links is
  dropped, except Claude Code's own tracing scope (its `llm_request` spans carry
  one `link.type=parent_of` link). Phoenix's `spans` table has no links column,
  so links are not stored. A local sender that spoofs that scope can still get a
  link through the Collector, but not into Phoenix.

Validate and probe the policy with the shipped image (disposable container on
`127.0.0.1:14318`, synthetic data, file exporter; touches nothing else):

```sh
docker run --rm --network none -e CONDUCTOR_KNOWN_PROFILES=personal \
  -e OTLP_GRPC_ENDPOINT=127.0.0.1:4317 -e OTLP_HTTP_ENDPOINT=127.0.0.1:4318 \
  -e PHOENIX_ENDPOINT=http://127.0.0.1:6006 \
  -v "$PWD/ops/observability/otel-collector.yaml:/etc/otelcol/config.yaml:ro" \
  otel/opentelemetry-collector-contrib:0.120.0 validate --config=/etc/otelcol/config.yaml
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

## Orca-launched workers (owner applies; nothing here was applied)

Orca workers inherit the Orca app's environment. These stage trace-only,
metadata-first settings for apps launched later in this login session; they do
not affect the running Orca process, and Orca must be fully quit and reopened to
pick them up (this task did not restart it):

```sh
launchctl setenv OTEL_TRACES_EXPORTER otlp
launchctl setenv OTEL_LOGS_EXPORTER none
launchctl setenv OTEL_METRICS_EXPORTER none
launchctl setenv OTEL_EXPORTER_OTLP_PROTOCOL http/protobuf
launchctl setenv OTEL_EXPORTER_OTLP_ENDPOINT http://127.0.0.1:4318
launchctl setenv OTEL_RESOURCE_ATTRIBUTES 'conductor.profile=personal'
launchctl setenv CONDUCTOR_PROFILE personal
launchctl setenv CLAUDE_CODE_ENABLE_TELEMETRY 1
launchctl setenv CLAUDE_CODE_ENHANCED_TELEMETRY_BETA 1
launchctl setenv OTEL_LOG_USER_PROMPTS 0
launchctl setenv OTEL_LOG_TOOL_DETAILS 0
launchctl setenv OTEL_LOG_TOOL_CONTENT 0
launchctl setenv OTEL_LOG_ASSISTANT_RESPONSES 0
```

Or set the same key/values in Orca's agent environment settings. Undo with
`launchctl unsetenv <NAME>` for each name.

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

**Codex** reads telemetry from its user-level `[otel]` configuration. The owner
may merge this into `~/.codex/config.toml` (this task does not touch it); it is
parser-checked only, no Codex turn has been traced:

```toml
[otel]
environment = "personal"
exporter = "none"
metrics_exporter = "none"
log_user_prompt = false
log_agent_responses = false
span_attributes = { "conductor.profile" = "personal" }
trace_exporter = { otlp-http = { endpoint = "http://127.0.0.1:4318/v1/traces", protocol = "binary", headers = {} } }
```

For another profile change `environment` and `conductor.profile`, and add the
profile to `CONDUCTOR_KNOWN_PROFILES`.

## Privacy summary

Loopback ports only; metadata-only allowlists on every resource/scope/span/event;
unknown profiles quarantined; identity fields never stored; redaction on what
remains; Phoenix data lives in one named volume with no TTL. Spans exported
before this policy existed (for example earlier omp spans that carried
session/user identifiers) stay in the Phoenix volume until it is pruned.

## Known limitations / rollout items

* `events.log` is not ingested; `judge.log` is not tailed; `bin/ledger-span` is
  manual; Codex is not activated; no worker env is applied yet.
* Link attributes cannot be stripped in Collector 0.120 (see Links above).
* Ledger delivery is at-least-once, not exactly-once.
* SQLite, not Postgres, backs Phoenix.
