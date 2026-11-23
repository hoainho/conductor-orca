# Local conductor observability

This stack keeps agent traces on this Mac: OpenTelemetry Collector Contrib
`0.120.0` receives OTLP, scrubs attribute values, and exports to Arize Phoenix
`15.10.0`. Phoenix persists its SQLite data in the dedicated Docker volume
`conductor-observability_phoenix-data`; it does not use or connect to
`nanobrain-pg` or `lingualive-memory-pg`.

## Run it

```sh
docker compose -f ops/observability/docker-compose.yml up -d
docker compose -f ops/observability/docker-compose.yml ps
open http://127.0.0.1:6006
```

Only loopback ports are published:

| Address | Purpose |
| --- | --- |
| `127.0.0.1:4317` | Collector OTLP/gRPC |
| `127.0.0.1:4318` | Collector OTLP/HTTP |
| `127.0.0.1:6006` | Phoenix UI, API, and internal OTLP/HTTP target |

Stop containers while retaining traces:

```sh
docker compose -f ops/observability/docker-compose.yml down
```

Phoenix has no automatic TTL in this configuration. The named volume survives
`down` and container upgrades. The destructive cleanup command is
`docker compose -f ops/observability/docker-compose.yml down -v`; it permanently
deletes this stack's trace database.

## Profiles and privacy

The collector assigns spans without a profile to `personal` and routes each
resource to Phoenix project `conductor-<profile>`. A new profile therefore needs
these resource attributes on its sender:

```sh
export CONDUCTOR_PROFILE=client-a
export CONDUCTOR_CAPTURE_CONTENT=false
export OTEL_RESOURCE_ATTRIBUTES='conductor.profile=client-a,conductor.capture_content=false,openinference.project.name=conductor-client-a'
```

Content capture defaults on only for `personal`. `conductor_orca.otel` enforces
that default, and the collector removes GenAI input/output messages, system
instructions, tool arguments/results/definitions, and Jev answers whenever
`conductor.capture_content` is not `true`. To make the explicit, profile-local
exception, set both `CONDUCTOR_CAPTURE_CONTENT=true` and the corresponding
resource attribute to `true` before launching the sender.

The collector also masks email addresses, bearer tokens, common API-key/token
formats, AWS access-key IDs, and JWTs in span attributes. Raw prompts, agent
responses, and tool content remain disabled in the Claude and Codex examples
below. Local-only binding reduces exposure but is not a substitute for the
content policy.

## omp

`omp 19.1.0` has `telemetry.otlpExportEnabled=true`, but that is only a gate.
Inspection and a live no-environment test show that it does **not** export to a
default endpoint: `OTEL_EXPORTER_OTLP_ENDPOINT` or the trace-specific endpoint
must be present. omp supports `http/protobuf`; use:

```sh
export OTEL_TRACES_EXPORTER=otlp
export OTEL_LOGS_EXPORTER=none
export OTEL_METRICS_EXPORTER=none
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318
export OTEL_RESOURCE_ATTRIBUTES='conductor.profile=personal,conductor.capture_content=true,openinference.project.name=conductor-personal'
omp -p --model @chore 'Reply exactly: observability-ok'
```

For a non-personal profile, replace all three `personal` values and use
`conductor.capture_content=false`. The committed
`ops/observability/omp-telemetry-off.yml` disables the omp exporter for an
overhead comparison:

```sh
omp --config ops/observability/omp-telemetry-off.yml -p --model @chore 'Reply exactly: observability-ok'
```

## Toolkit spans

`bin/jev-ask` emits one `conductor.jev` span after each Jev call. It includes
profile, item, purpose, answer count, confidence, latency, token usage, and
answers when content capture is enabled. `bin/ledger-span` converts
`~/.conductor/orca-ledger.jsonl` and every
`~/.conductor/ledger/*/result.json` into metadata-only spans:

```sh
CONDUCTOR_PROFILE=personal bin/ledger-span
```

Successful record fingerprints are stored in
`~/.conductor/ledger-span-state.json`, so reruns send only new or changed
records. If the collector is down, both tools keep working, leave failed ledger
records eligible for retry, and append at most one exporter error per process to
`~/.conductor/otel.log`.

## Orca-launched workers

Orca workers inherit the environment of the Orca app. These commands stage the
trace-only, metadata-first settings for apps launched later in the current macOS
login session; they do not affect the already-running Orca process:

```sh
launchctl setenv OTEL_TRACES_EXPORTER otlp
launchctl setenv OTEL_LOGS_EXPORTER none
launchctl setenv OTEL_METRICS_EXPORTER none
launchctl setenv OTEL_EXPORTER_OTLP_PROTOCOL http/protobuf
launchctl setenv OTEL_EXPORTER_OTLP_ENDPOINT http://127.0.0.1:4318
launchctl setenv OTEL_RESOURCE_ATTRIBUTES 'conductor.profile=personal,conductor.capture_content=true,openinference.project.name=conductor-personal'
launchctl setenv CONDUCTOR_PROFILE personal
launchctl setenv CONDUCTOR_CAPTURE_CONTENT true
launchctl setenv CLAUDE_CODE_ENABLE_TELEMETRY 1
```

Set the same key/value pairs in Orca's agent environment settings instead if
that facility is used. Fully quit and reopen Orca later for `launchctl` values
to be inherited; this setup deliberately does not restart Orca.

Claude Code 2.1.330 uses `CLAUDE_CODE_ENABLE_TELEMETRY=1` plus
`OTEL_TRACES_EXPORTER=otlp`. The `none` selectors above prevent its logs and
metrics from going to this trace-only pipeline. Keep `OTEL_LOG_USER_PROMPTS`,
`OTEL_LOG_ASSISTANT_RESPONSES`, `OTEL_LOG_TOOL_DETAILS`, and
`OTEL_LOG_TOOL_CONTENT` unset (their safe default) to avoid content capture.

Codex reads telemetry from its user-level `[otel]` configuration, not from a
repository-local config. The owner may later merge this into
`~/.codex/config.toml`; this task does not modify that file:

```toml
[otel]
environment = "personal"
exporter = "none"
metrics_exporter = "none"
log_user_prompt = false
log_agent_responses = false
span_attributes = { "conductor.profile" = "personal", "conductor.capture_content" = "true", "openinference.project.name" = "conductor-personal" }
trace_exporter = { otlp-http = { endpoint = "http://127.0.0.1:4318/v1/traces", protocol = "binary", headers = {} } }
```

For a non-personal Codex profile, change `environment`, the project/profile
attributes, and set `conductor.capture_content` to `false`.

Undo the staged macOS values with `launchctl unsetenv <NAME>` for each name
above before relaunching Orca.

## Measured omp overhead

`omp -p --model @chore` wall time, 3 runs each: telemetry on 3.68/2.42/1.74 s,
off 2.59/1.94/1.93 s. The difference is within run-to-run model latency noise
(no measurable exporter cost). On this Apple Silicon host Phoenix needs
`OPENSSL_armcap=0` (set in the compose file) to avoid a SIGILL in OpenSSL's CPU probe.
