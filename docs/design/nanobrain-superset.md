# nano-brain Superset (local, read-only): design and test plan

Item #363, Personal. Status: **design only, revision 2** (after the review of
`b002b83`). Nothing here has been built, started, granted, probed or queried.
Every command and expected output in sections 10 and 11 is a prediction that
the build must prove; none has been run. Build starts only after a review by a
different vendor's model and the owner's approval (section 12).

## 1. Goal

A local Apache Superset on this Mac, reachable only at `127.0.0.1`, with one
dashboard named `nano-brain` that shows at least five charts computed from the
real `nanobrain_personal` database through a login that can read a small set of
metadata columns and nothing else.

## 2. Reason

The owner wants to watch nano-brain (documents, embedding backlog, vectors,
synced sessions, storage) without asking an agent each time. Today those
numbers come from ad hoc queries. A dashboard is useful only if it cannot harm
the database it observes, so most of this design is about the read-only role,
the one data path, load limits and privacy; the charts are the small part.

## 3. Facts and how each is known

| Fact | Source | Status |
| --- | --- | --- |
| This revision starts from `b002b83` (parent `844e5a0`), worktree clean, 195 tests pass | run in this worktree, 16 Dec | verified |
| This repo has no Janus, no `scripts/bin/harness-cli`, no CI workflow | file search in this worktree | verified |
| `ops/observability/` is the existing pattern: named compose project, digest pin, loopback ports, named volume | `ops/observability/docker-compose.yml` | verified |
| nano-brain tables, columns, indexes and triggers (section 7) | `nano-brain-go/migrations`, local checkout `49e058f` of 25 Sep | read from source, **not checked against the live DB** |
| `documents.created_at` is set on first insert; a re-ingest updates `updated_at` only | upsert in `nano-brain-go` | read from source |
| `nanobrain-pg` runs `pgvector/pgvector:pg16` and holds `nanobrain_personal` (about 17 GB) plus a team and a dev database | Nho's handoff of 16 Dec | recalled, not re-verified |
| Port 5432 is published on `127.0.0.1` only; shared memory is 1 GB; the admin password was rotated | Nho on #366, 16 Dec 17:50 ICT | **reported, not verified**; checked at execution time (5.3, A23) |
| Session documents sit in collection `sessions`, carry the tag `session_context` and a source tag, and use `source_path` `session://<source>/<session id>/part/<n>` | a handful of recalled rows | observed on few rows; other layouts are possible |
| Superset: `SECRET_KEY` is mandatory; an export stores the database URI with a mask and no password; importing a database that does not exist yet needs the password supplied; a chart-data response carries the generated SQL for an Admin; `ALLOW_ADHOC_SUBQUERY` defaults to off; the image's thread count has its own default | Context7 `/apache/superset` (master docs and source) | documented for master, to confirm on the pinned version |
| Compose: a network with `internal: true` has no gateway to the host's interfaces; Compose loads `.env` from the project directory when no `--env-file` is given | Context7 Docker Compose docs | documented; how `host.docker.internal` behaves on the installed runtime is **not verified** |
| PostgreSQL 16 behaviour this design leans on: read-only mode is tested before privileges; privileges are tested before any statement trigger fires; `GRANT` on a default ACL stores it explicitly and `REVOKE` does not undo that; a role-level `temp_file_limit` cannot be changed by the role; revoking a privilege that is not held is a no-op | general PostgreSQL knowledge | **assumed**; each has a fixture test in section 10 before it is relied on |

## 4. Decisions

### 4.1 For the owner (they use rights only the owner has)

| # | Decision | Default until answered |
| --- | --- | --- |
| O1 | Go or no-go on creating `superset_ro`, given after the preflight report (5.3). The report will most likely show that `PUBLIC` may `CONNECT` to the other databases and holds `TEMP` here, because those are PostgreSQL defaults. Removing them means editing an existing ACL, which this item forbids. | No role is created. |
| O2 | The admin channel for the one-time role DDL and the catalog checks: the approved implementer runs `docker exec -i nanobrain-pg psql -w` with SQL on stdin, or the owner runs those commands personally. | Nothing at L3 runs. If the channel asks for a password, stop (5.3). |
| O3 | Whether to grant `SELECT (source_path)`. Only this column can count distinct transcripts, and it also holds file paths of every non-session document. | Not granted. C6 shows session documents; the transcript count is shown as unavailable (5.7). |
| O4 | What to do if the Superset container cannot reach `nanobrain-pg` (A23). Attaching to its network, `extra_hosts`, changing the published binding or `pg_hba` are all outside this item. | Stop. No workaround. |

### 4.2 Safe defaults (no decision needed; a reviewer may object)

* The evidence screenshot masks every chart whose labels come from data
  (workspace, collection and tag names). Only the masked image leaves the machine.
* `chunks` and `embeddings` totals are labelled estimates from planner
  statistics; pending and failed counts stay exact.
* After merge the stack runs from `~/Document/Personal/conductor-orca`; `.env`
  is moved there once by `mv`, same user, mode 0600.
* No backlog-over-time chart and no history collector. nano-brain keeps no such
  history and none is invented. A collector would be a new item and would have
  to store its snapshots outside nano-brain.
* No substitute browser when CloakBrowser is missing; A17b waits.

### 4.3 Settled, not reopened

Local deployment on this host; `nanobrain_personal` only; the role name and its
limits; a review by a different vendor's model before build. The review of
`b002b83` was same-vendor, admitted under a waiver limited to that one review.
It does not satisfy gate 1 of section 12.

## 5. Design

### 5.1 Topology

```
browser ── 127.0.0.1:<port> ──> superset ──> metadata (postgres, own volume)
                                    │
                                    └── host.docker.internal:5432 ──> nanobrain-pg / nanobrain_personal
                                        login superset_ro, read-only
```

Two compose projects that share nothing, not even a file:

| | Real: `nanobrain-superset` | Fixture: `nanobrain-superset-verify` (5.9) |
| --- | --- | --- |
| Compose file and project directory | `docker-compose.yml` in `ops/nanobrain-superset/` | `verify/docker-compose.yml` in `verify/`, so the real `.env` is never loaded |
| Stack label | `io.conductor-orca.stack=nanobrain-superset` | `io.conductor-orca.stack=nanobrain-superset-verify` |
| Network | `nanobrain-superset_net` | `nanobrain-superset-verify_net`, `internal: true` |
| Published ports | `superset` only, `127.0.0.1:${SUPERSET_PORT}:8088` | none |
| Storage | named volumes `nanobrain-superset_metadata-db`, `nanobrain-superset_superset-home` | `tmpfs` only |
| Secrets | four values from `.env` | throwaway values made per run, never written to disk |
| Data source | `nanobrain-pg` through the host gateway | `fixture-pg`, synthetic rows only |

* Services of the real project: `superset` and `metadata`. No Redis, Celery,
  alerts, thumbnails or example data. Usage telemetry off (`SCARF_ANALYTICS=false`).
* The real project does not join the network of `nanobrain-pg` and changes
  nothing about that container.
* The metadata database is a separate Postgres container, never `nanobrain-pg`.
* Images are pinned by tag and `sha256` digest. The Superset tag is chosen at
  build from the newest stable release and recorded with its digest (section 13).
* `ctl.py up` picks a free loopback port on first start and stores it in `.env`
  (the port is not a secret). Later starts reuse it; if another process holds
  it, start fails with a message naming the port and the occupant is left alone.
* `up` prepares the metadata and the admin user and registers no data source.
  That is `ctl.py register`, a separate step that runs only after the role
  exists (section 12), so an early start never sends a login to `nanobrain-pg`.
* Health: both services have a compose healthcheck; Superset answers
  `GET /health` with 200.
* Concurrency: compose sets `SERVER_WORKER_AMOUNT=1` and `SERVER_THREADS_AMOUNT=2`
  explicitly. The hard ceiling is the role's `CONNECTION LIMIT 3`, which the
  checks in section 10 share, so they run while the dashboard is idle.

### 5.2 Secrets

`ops/nanobrain-superset/.gitignore` is committed **before** any secret exists and
ignores `.env`, `evidence/` and `tmp/`. `ctl.py init-env` refuses to run unless
`git check-ignore` confirms `.env` is ignored. It then writes four distinct
values from `secrets.token_urlsafe(48)`, mode 0600:

`SUPERSET_SECRET_KEY`, `SUPERSET_ADMIN_PASSWORD`, `METADATA_DB_PASSWORD`,
`SUPERSET_RO_PASSWORD`.

Values reach containers as compose secrets mounted under `/run/secrets`, not as
container environment, so `docker inspect` does not show them. No secret is
ever a command-line argument. Consequences:

* The admin user is created by `bootstrap.py` inside the container, not by
  `superset fab create-admin --password`.
* The data source is registered by importing the committed export with the
  password supplied from the secret file, not by `superset set-database-uri`.
* The role password reaches PostgreSQL as a SCRAM-SHA-256 verifier computed
  locally. `ctl.py role-sql` writes it only to a pipe and refuses a terminal.
  The server log can then hold a verifier, never the password.
* The role password lives only in `.env` and in Superset's encrypted metadata.
  There is no host-side login as `superset_ro` and no `.pgpass`.
* No admin credential of `nanobrain-pg` is stored by this stack, typed into
  Superset or handed to a worker.

Commands that print resolved values are banned for this stack: `docker compose
config` without `--no-interpolate`, unfiltered `docker inspect`, `cat .env`,
`env`, `set -x`. The owner reads the login password from `.env` directly; the
README says where it is, never what it is.

### 5.3 Admin channel and preflight (L3, catalog only)

All of this happens inside the quiet window (5.6) and before any grant. None
of it reads a table row, and none of it opens another database.

1. **Channel check (A7).** `ADMIN` is `docker exec -i nanobrain-pg psql -w`
   with SQL on stdin. `-w` never prompts, so a channel that wants a password
   fails at once. It must report a superuser session; if not, stop (O2). Never
   `PGPASSWORD`, never a password in `docker exec -e`.
2. **Binding check.** `docker port nanobrain-pg 5432/tcp` must print only
   `127.0.0.1:5432`. Anything else contradicts #366: stop and report.
3. **Reachability (A23a).** A bare TCP connect from the `superset` container,
   no login. If it fails, stop before any role exists (O4).
4. **Preflight (A8).** `role/preflight.sql` reports what a brand-new role would
   hold before any grant of ours, through `PUBLIC` and defaults:

| Check (catalog only) | Result | Action |
| --- | --- | --- |
| A role named `superset_ro` exists | must be absent | stop: it is not ours to reuse or drop |
| `PUBLIC` holds any privilege on a table, column or sequence outside system schemas | must be none | stop |
| `PUBLIC` holds `CREATE` on a schema, or `CREATE` on this database | must be none | stop |
| `PUBLIC` can execute a `SECURITY DEFINER` function outside system schemas | must be none | stop |
| `dblink`, `postgres_fdw` or `file_fdw` is installed, or a foreign server or user mapping is open to `PUBLIC` | must be none | stop |
| `pg_default_acl` grants anything to `PUBLIC` | must be none | stop |
| `pg_parameter_acl` grants `SET` on any parameter to `PUBLIC` | must be none | stop |
| `pg_hba_file_rules` has a `trust` rule that a TCP login could match, or a rule with an error | must be none | stop |
| `PUBLIC` holds `TEMP` on this database | PostgreSQL default is yes | report for O1 |
| `PUBLIC` holds `CONNECT` on other databases (from `pg_database` only) | PostgreSQL default is yes | report for O1, as a count |
| Schema assumptions of section 7 | each holds | stop the chart or the proof that needs it |

A `stop` line means no role is created and nothing is revoked from anyone. The
`report` lines go to the owner, who answers O1. A `CONNECT` entry for `PUBLIC`
is a **possibility**, not confirmed access: a login also has to pass `pg_hba`,
and what it could read there is in that database's own catalog, which this
item never opens. The report says "possible, extent unknown", nothing stronger
in either direction.

### 5.4 The read-only role

Run once, after O1, through the admin channel, as one transaction.
`CREATE ROLE` has no `IF NOT EXISTS`, so a pre-existing role fails with
SQLSTATE `42710` and the transaction changes nothing.

```sql
BEGIN;
SET LOCAL lock_timeout = '2s';
CREATE ROLE superset_ro LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT
  NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 3
  PASSWORD '<SCRAM-SHA-256 verifier>';        -- text generated by `ctl.py role-sql`, sent on stdin
GRANT CONNECT ON DATABASE nanobrain_personal TO superset_ro;
GRANT USAGE ON SCHEMA public TO superset_ro;
GRANT SELECT (workspace_hash, collection, created_at, tags) ON public.documents TO superset_ro;
GRANT SELECT (embed_status, created_at) ON public.chunks TO superset_ro;
GRANT SELECT (hash, name) ON public.workspaces TO superset_ro;
ALTER ROLE superset_ro SET max_parallel_workers_per_gather = 0;
ALTER ROLE superset_ro SET statement_timeout = '30s';
ALTER ROLE superset_ro SET lock_timeout = '2s';
ALTER ROLE superset_ro SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE superset_ro SET default_transaction_read_only = on;
ALTER ROLE superset_ro SET jit = off;
ALTER ROLE superset_ro SET temp_file_limit = '256MB';
COMMIT;
```

Eight columns. With O3 approved, `role-sql --with-source-path` adds
`source_path` to the `documents` list and nothing else differs.

What the role does not get: any privilege on `embeddings` (vectors), on
`documents.content`, `title`, `metadata` or (by default) `source_path`, on
`chunks.content` or `summary`, on `workspaces.path`, on the graph, telemetry
and summarization tables; no `ALTER DEFAULT PRIVILEGES`; no `ON ALL TABLES`; no
membership in any role. No existing role or ACL entry of another role is edited.

Three limits, stated so nobody reads more into them:

* **Settings are defaults, not enforcement.** A session can set its own
  `statement_timeout`; only `temp_file_limit` needs a superuser to change. The
  boundary is the ACL. A10 tests settings, A8 and A11 test the ACL, and neither
  result is reported as the other. Superset also sends the same settings as
  connection options and has DML, CTAS, file upload and SQL Lab off for this database.
* **Settings are role-wide**, so they would also apply in another database.
  That limits damage for a possibility (5.3). It is not evidence about access
  and is never tested, because no command here connects to another database.
* **`PUBLIC` rights are inherited as they stand**: inspected and reported, not changed.

### 5.5 The one data path

Only one path counts as proof: the `superset` container, through Superset's own
database object (its stored URI, encrypted password and connection options), to
`host.docker.internal:5432/nanobrain_personal` as `superset_ro`. Every L2
check runs there, through `checks/probe.py` fed on stdin to the container. A
host-side `psql` as the role would prove a different path and is not used.

Whether `host.docker.internal` reaches a port published on loopback only is not
known for this runtime; A23 is the only proof. If it fails, stop (O4): no
network attachment, no `extra_hosts`, no change to the published binding or
`pg_hba`, no admin credential as a fallback.

### 5.6 Load safety

* **Quiet window.** No L2 or L3 command runs unless, on the same day, Nho or
  the owner has confirmed in writing that no drain, backup, dump, migration or
  bulk job is running or due within the hour, and the A12 probe prints `0|0|0`.
  Earlier confirmations and old backlog figures do not count. Without both,
  stop and report.
* **Plan gate.** `EXPLAIN` (no `ANALYZE`, so nothing executes) as `superset_ro`
  over every dataset query and over the SQL Superset generates for every chart.
  A sequential scan on `chunks` or `embeddings`, any parallel node, or a cost
  above the budget in `checks/plan_budget.json` blocks that chart. A blocked
  chart is shown as unavailable; it is not replaced with an invented number.
  Datasets are gated before any chart is built on them.
* **Refresh.** Chart cache is one hour (six for sizes). The dashboard has no
  auto-refresh. There are no scheduled queries.
* **No fanout.** One query per chart, at most one join (to `workspaces`, whose
  `hash` is unique, so the join cannot multiply rows).

### 5.7 Dashboard `nano-brain`

Each chart is a virtual dataset whose SQL is a file under `datasets/`, so the
same text is linted, explained, tested and exported. Datasets pre-aggregate;
a chart only sums a dataset measure by dataset dimensions, with no custom SQL.

| # | Chart | Source | Exactness | Access path |
| --- | --- | --- | --- | --- |
| C1 | Documents by workspace and collection | `documents`, `workspaces` | exact | scan of `documents`; allowed only if the plan gate passes, otherwise by workspace only via `idx_documents_workspace_hash` |
| C2 | Chunks: pending, failed, embedded | `chunks`, `pg_class` | pending and failed exact; embedded is a **labelled estimate** | partial index `idx_chunks_embed_status` |
| C3 | Pending chunks by day they were created | `chunks` | exact | same partial index |
| C4 | Vectors and embedding coverage | `pg_class` only | **labelled estimate** | catalog |
| C5 | New documents per day by collection, last 30 days | `documents` | exact for the window | `idx_documents_created_at` |
| C6 | Session documents by source and workspace | `documents` | exact count of documents; **not** a transcript count (see below) | the C1 scan |
| C7 | Database size and ten largest tables with their index size | catalog size functions | exact at query time | catalog |
| C8 | Documents per tag, last 30 days, top 15 tags | `documents` | exact for the window; untagged documents are a named bucket | `idx_documents_created_at` |

Semantics that must not drift:

* **Created** means `documents.created_at`: the first time nano-brain stored
  the document, not the time the file or session was made. The axis title says
  "first stored in nano-brain".
* **Days** are Asia/Ho_Chi_Minh days:
  `(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date`. The window filter is
  written against bare `created_at` so the index is used. A dataset outputs
  only that `day` column, never a timestamp, so a Superset time grain cannot
  re-bucket it in another zone.
* **Zeroes.** C2 is one row of `count(*) FILTER (WHERE embed_status = …)` under
  the partial index predicate, so pending and failed are present also when
  zero. Embedded is the estimate minus both; if stale statistics make that
  negative it is shown as unavailable, not as zero. C3 and C5 are bar charts on
  a continuous day axis: a day with nothing has no bar and no row is invented.
* **Session documents (C6, default).** Rows with `collection = 'sessions'` or
  the tag `session_context`. Source comes from the tags `codex`, `claude`,
  `omp`; another one is "other", none is "none", two are "ambiguous". The
  title says "documents (parts and others), not transcripts", and a text tile
  reads "Distinct transcripts: unavailable, needs `source_path` (not granted)".
* **Transcripts (C6, only with O3).** The universe adds rows whose
  `source_path` starts with `session://`. A transcript is one distinct
  `(source, session id)` whose id passes the id pattern. The chart shows
  distinct transcripts, part documents and other session documents. The
  per-source total is its own distinct count, not a sum of workspaces, so a
  transcript with parts in two workspaces counts once. A row that fits no
  known layout goes to "unparsed", shown with its count. No dataset outputs
  `source_path` itself.
* **Tags (C8).** Documents that carry each tag; a document with two tags is in
  two bars. Null and empty tag arrays are both "untagged".
* **Estimates** come from `pg_class.reltuples`. When it is `-1` (never
  analyzed) the chart shows "unavailable".

### 5.8 Export and reimport

The dashboard is exported with `superset export-dashboards`, unpacked to YAML
under `export/`, scanned (A6) and committed. The database file keeps the masked
URI. `ctl.py register` imports the same YAML, so the committed files are the
source of truth. Reimport is proven in the fixture project (5.9): same
dashboard, same chart and dataset UUIDs, and every chart runs on synthetic rows.

### 5.9 Fixture project `nanobrain-superset-verify`

It exists to test statements, the export and the probes before anything
touches `nanobrain-pg`. It is never a data source of the real dashboard.

* Services: `superset`, `metadata` and `fixture-pg` (PostgreSQL 16 with
  pgvector, pinned), all on `tmpfs`. `fixture-pg` holds a database that is also
  named `nanobrain_personal`, loaded from `tests/fixtures/nanobrain_superset/`
  with the tables this design names and synthetic rows, so the committed role
  SQL and export run unchanged. It has statement logging on; nothing else does.
* `fixture-pg` carries the network alias `host.docker.internal`, so the
  exported URI resolves to the fixture inside this project.
* It is started only by `ctl.py verify <steps>`: one process generates
  throwaway secrets, starts the project, checks isolation, runs the named
  steps, and stops it with `down` (no `-v`; there is no volume to remove).
* Isolation is checked before any import or login, and a failure stops the run:
  the name `host.docker.internal` resolves to `fixture-pg`; the container has
  no default route; the server reached is `fixture-pg` by address. The probe is
  told which target to expect (`fixture` or `live`) and refuses the other one.
* Static tests pin the rest: its compose file has no `ports`, no `env_file`,
  no `extra_hosts`, no named volume, none of the four real key names, a
  different project name, label and network, and `internal: true`.

## 6. Files

All new, all in one feature PR. Nothing outside these paths changes.

| Path | Purpose |
| --- | --- |
| `ops/nanobrain-superset/.gitignore` | first commit; ignores `.env`, `evidence/`, `tmp/` |
| `ops/nanobrain-superset/docker-compose.yml` | real project: pinned images, loopback port, secrets, healthchecks, labels |
| `ops/nanobrain-superset/verify/docker-compose.yml` | fixture project (5.9) |
| `ops/nanobrain-superset/superset_config.py` | reads secrets from files; cache, flags, limits |
| `ops/nanobrain-superset/bootstrap.py` | in-container: migrate metadata, create admin, import `export/` on request |
| `ops/nanobrain-superset/ctl.py` | `init-env`, `up`, `register`, `down`, `status`, `url`, `role-sql`, `verify`; stdlib only |
| `ops/nanobrain-superset/.env.example` | key names, no values |
| `ops/nanobrain-superset/role/{preflight,create,inspect,snapshot,teardown}.sql` | catalog preflight, role DDL template, ACL inspection, effective-ACL snapshot, removal |
| `ops/nanobrain-superset/datasets/c1..c8_*.sql` | one query per chart |
| `ops/nanobrain-superset/checks/{probe.py,scan_secrets.py,mutants.py,plan_budget.json}` | `probe.py` runs inside the Superset container; the rest on the host |
| `ops/nanobrain-superset/e2e/dashboard.mjs` | headless CloakBrowser run |
| `ops/nanobrain-superset/export/**` | scrubbed YAML export |
| `ops/nanobrain-superset/README.md` | start, stop, URL, where the login is, how to add a chart |
| `tests/test_nanobrain_superset.py`, `tests/fixtures/nanobrain_superset/` | hermetic static tests run by the existing gate; fixture schema and synthetic rows |
| `docs/design/nanobrain-superset.md` | this document |

Planned commits, each short: ignore file; failing static tests; compose files
and config; ctl and bootstrap; role SQL and probe; datasets; export; E2E; README.

## 7. Schema assumptions

From `nano-brain-go` at `49e058f`. The live database may be ahead or behind.
`role/preflight.sql` confirms each line with catalog-only queries
(`information_schema.columns`, `pg_indexes`, `pg_trigger`, `pg_rewrite`,
`pg_database`, `pg_class`), which read no table rows. A mismatch stops the
chart or proof that depends on it.

| Assumption | Used by |
| --- | --- |
| Tables live in schema `public` | all grants |
| `documents(workspace_hash text not null, collection text not null default 'default', created_at timestamptz not null, tags text[] nullable, source_path text not null default '')` | C1, C5, C6, C8 |
| `chunks(embed_status text not null, check in 'pending','embedded','embed_failed'; created_at timestamptz not null)` | C2, C3 |
| `workspaces(hash text unique not null, name text not null)`; `documents.workspace_hash` has a foreign key to it | C1, C6 |
| Index `idx_chunks_embed_status (embed_status, created_at) WHERE embed_status IN ('pending','embed_failed')` exists | C2, C3 |
| Indexes `idx_documents_created_at` and `idx_documents_workspace_hash` exist | C1, C5, C8 |
| `workspaces` is an ordinary table with no rule and no trigger except internal row-level foreign-key triggers; `documents` and `chunks` have triggers | A11 uses `workspaces` |
| Session documents are marked by collection `sessions` or tag `session_context`, and carry one source tag | C6 |
| Size functions (`pg_total_relation_size` and related) need no privilege on the relation; `pg_database_size` needs `CONNECT` | C7 |
| `pg_class.reltuples` is maintained by autovacuum for `chunks` and `embeddings` | C2, C4 |
| Only with O3: session id forms (UUID for codex and claude, `ses_…` for legacy, **omp form unknown**) and the path layouts in use | C6 |

## 8. Risks

| Risk | Effect | Mitigation |
| --- | --- | --- |
| The Superset container cannot reach a loopback-only publish through `host.docker.internal`, or `pg_hba` refuses its source address | no dashboard | A23 before and after role creation; stop rule and O4; no workaround |
| Dashboard queries compete with a drain, dump or migration | failed reads, slower backup | quiet window, plan gate on dataset and chart SQL, two-thread ceiling, one-hour cache, no auto-refresh |
| Parallel plans or large sorts add load and shared-memory pressure (1 GB reported) | errors for nano-brain itself | parallel workers 0 role-wide and in connection options; `temp_file_limit`; plan gate rejects parallel nodes |
| A new password login on `nanobrain-pg` | guessing, if the port is reachable more widely than reported | 48-byte random password, SCRAM, three-connection limit, eight readable columns; binding and `trust` rules checked in 5.3 |
| `superset_ro` may be able to open other databases through `PUBLIC` | unknown; possible reads of whatever `PUBLIC` may read there | preflight report and O1; role-wide limits; never tested by connecting |
| The fixture project reaches the real database, or runs with a real password | a second, untested client | own directory and file, internal network, no ports, throwaway secrets, isolation checks before any login, static tests |
| `GRANT CONNECT` turns a default database ACL into an explicit one, and teardown cannot turn it back | stored form of `datacl` changes; effective rights do not | A9 compares effective ACLs and reports the change in form; told to the owner before O1 |
| The A11 statement takes a row-exclusive lock for an instant | would wait behind a schema migration | `lock_timeout` 1s, quiet window, rollback; never retried with a longer timeout |
| A secret lands in git, a log, an export, a screenshot, the PR or the item | credential leak | ignore-before-generate, file secrets, no secret arguments, `role-sql` refuses a terminal, A5 and A6 scans |
| With O3: `source_path` readable by the role | file paths visible to whoever holds the role password | default is no grant; with O3 no dataset outputs it, SQL Lab and ad hoc subqueries off, A17a payload check |
| Workspace, collection or tag names name private or work projects | leak through the screenshot | data-label charts masked in the evidence image; image never committed |
| Live schema differs from the source checkout | wrong or failing charts | section 7 checks; chart blocked, not guessed |
| Stale planner statistics | wrong estimates | label; `-1` or a negative remainder shows unavailable; A14 compares two catalog sources |
| Superset version drift, or a documented behaviour that differs on the pinned version | broken import or probe | digest pin; every such behaviour is proven on the fixture first (5.9, section 13) |
| Worktree deleted with `.env` inside | metadata unreadable, admin login lost | run from the main checkout (4.2); README recovery: new volume, re-import from `export/` |
| CloakBrowser not installed as documented | A17b cannot run | reported as a missing prerequisite (section 13); A17a still checks payloads without a browser |

## 9. Acceptance criteria

Levels: **L0** static, hermetic, no Docker; **L1** this item's own containers
only (real stack without a data source, and the fixture project); **L2** from
the `superset` container to `nanobrain-pg` as `superset_ro`; **L3**
`nanobrain-pg` catalog through the admin channel (owner-approved); **L4**
headless browser; **L5** review. No criterion is met by a host-side check
alone when it concerns the role's access.

| # | Criterion | Level |
| --- | --- | --- |
| A1 | Own compose projects, labels, networks, volumes and metadata DB; real and fixture projects share nothing | L0, L1 |
| A2 | Every image pinned by digest; no `latest` | L0 |
| A3 | Only the real Superset publishes a port, on `127.0.0.1`, chosen at run time | L0, L1 |
| A4 | Both services healthy; `/health` returns 200 | L1 |
| A5 | `.env` ignored before generation; four distinct strong secrets; none in arguments, logs, a terminal or container environment | L0, L1 |
| A6 | Every commit, the unpacked export, the PR text and the item text are free of secrets before they leave the machine | L0 |
| A7 | Admin channel usable without a secret; role creation fails closed on an existing role; role has no elevated attribute | L0, L1, L3 |
| A8 | Effective rights are only `CONNECT`, schema `USAGE` and the eight column grants; no content, no default or blanket grant; `PUBLIC` rights inspected and reported, other databases from the catalog only | L1, L3 |
| A9 | No existing role, effective ACL, schema object or setting changed | L1, L3 |
| A10 | Role session, seen from the container: parallel 0, statement timeout 30s, lock timeout 2s, read-only default, temp limit; settings are shown to be defaults, not enforcement | L1, L2 |
| A11 | From the container: a write is refused by ACL with no effect, content is refused, an allowed read works | L1, L2 |
| A12 | Quiet window held; every dataset and every chart query passes the plan gate | L0, L1, L2, L3 |
| A13 | Dashboard `nano-brain` has ≥ 5 charts on real data; estimates and unavailable metrics labelled; zero states shown; no invented numbers | L0, L1, L2, L4 |
| A14 | Each dataset equals an independent aggregate in the same snapshot, and each chart equals its dataset | L1, L2 |
| A15 | Day buckets are Asia/Ho_Chi_Minh in the SQL and in the chart settings | L0, L2 |
| A16 | Session documents are counted as documents and labelled so; a transcript count appears only with O3 and then counts distinct validated ids once | L0, L1, L2 |
| A17 | A17a: chart payloads carry no path, session id, address or secret (no browser). A17b: headless CloakBrowser login, render, masked owner-only screenshot | L1, L2, L4 |
| A18 | Scrubbed YAML export committed and reimported into the isolated fixture project | L0, L1 |
| A19 | README covers start, stop, URL, where the login is, adding a chart | L0 |
| A20 | Teardown stops only this item's stacks, removes the role, leaves effective ACLs as before, keeps volumes | L0, L1, L3 |
| A21 | Red then green per criterion; full suite; mutants killed; dependency, other-vendor and security review; one PR, no merge | L0, L5 |
| A22 | Only `nanobrain_personal`; no Playpark, Azur, LinguaLive, team, dev or external data or service; no connection to another database | L0, L1 |
| A23 | The real data path works: from the Superset container, as `superset_ro`, through `host.docker.internal:5432`; if not, everything stops | L1, L2 |

## 10. Test plan

Shell setup used by every command below. No command takes a secret as an
argument, and none prints one. `set -o pipefail` is on.

```sh
R="$(git rev-parse --show-toplevel)"; S="$R/ops/nanobrain-superset"
DC()    { docker compose -p nanobrain-superset -f "$S/docker-compose.yml" --env-file "$S/.env" "$@"; }
IN()    { DC exec -T superset python - "$@" < "$S/checks/probe.py"; }        # the real data path (5.5)
ADMIN() { docker exec -i nanobrain-pg psql -X -w -At -v ON_ERROR_STOP=1 -v VERBOSITY=sqlstate \
          -U "$NB_ADMIN_USER" -d nanobrain_personal "$@"; }
CTL()   { python3 -I -B "$S/ctl.py" "$@"; }
UT()    { python3 -I -B -m unittest "$@"; }
```

`CTL verify <steps>` runs the same `probe.py`, role SQL and `psql` options
inside the fixture project (5.9) and prints one line per step. `probe.py`
prints SQLSTATE codes and counts only: never a URI, a value, a label or an
error message. "Red" is the same command run before the implementing commit,
or against the named fixture variant; it must fail for the stated reason, and
that output is kept as evidence. Tests are never relaxed to get green.

### A1 Isolation

* Red: `UT tests.test_nanobrain_superset.ComposeTests` fails, compose files absent.
* Green (L0): same command. For both files it asserts the project name, the
  stack label on every service, network and volume, no `external:` resource,
  no `network_mode`, no `container_name`. For the fixture file it asserts the
  list in 5.9, and that no name, label value or network is shared with the real file.
* Green (L1): `docker ps --filter label=io.conductor-orca.stack=nanobrain-superset --format '{{.Names}}' | wc -l` prints `2`;
  `docker network inspect nanobrain-superset_net --format '{{len .Containers}}'` prints `2`;
  `CTL verify isolation` prints `resolve=fixture default_route=none server=fixture isolation=ok`.
* Diagnostic: the test names the offending key; a count other than 2 means a
  stray or missing container; `isolation=fail <check>` names the failed check.
* Mitigation: fix the compose file. A fixture run that fails isolation is
  stopped before any import or login. Never attach to another project's network.

### A2 Pinned versions

* Red/Green (L0): `UT tests.test_nanobrain_superset.ComposeTests.test_images_pinned_by_digest`.
  Every `image:` in both files matches `^[^:@]+:[^:@]+@sha256:[0-9a-f]{64}$`.
* Diagnostic: `image not pinned: <service>`.
* Mitigation: resolve the digest with `docker buildx imagetools inspect <image>:<tag>` and record it.

### A3 Loopback only, port chosen at run time

* Green (L0): `UT tests.test_nanobrain_superset.ComposeTests.test_only_superset_publishes_loopback`.
  The real file has exactly one `ports` entry, `127.0.0.1:${SUPERSET_PORT}:8088`; the fixture file has none.
* Green (L1): `docker ps --filter label=com.docker.compose.project=nanobrain-superset --format '{{.Names}} {{.Ports}}'`.
  The `superset` line contains `127.0.0.1:`; no line contains `0.0.0.0:` or `:::`.
* Green (L1): `CTL up` twice with the port held by a listener in between:
  the second start exits non-zero with `port <n> is in use`.
* Mitigation: stop the stack; correct the binding; nothing else on the host is stopped.

### A4 Health

* Green (L1): `DC ps --format '{{.Service}} {{.Health}}'` prints `metadata healthy` and `superset healthy`.
* Green (L1): `curl -s -o /dev/null -w '%{http_code}\n' "$(CTL url)/health"` prints `200`.
* Red: both fail before `up`: no containers, `000`.
* Diagnostic: `unhealthy` or `starting` after 180s. Logs go through A5's runtime scan before anyone reads or pastes them.
* Mitigation: `DC down` (no `-v`), fix, `up` again.

### A5 Secrets

* Red: `CTL init-env` in a tree where the ignore rule is removed exits 2 with `refusing: .env is not ignored`.
* Green (L0): `git check-ignore -q "$S/.env" && echo ignored` prints `ignored`.
* Green (L0): `python3 -I -B "$S/checks/scan_secrets.py" --env-shape` prints
  `4 keys, distinct, each >= 48 chars, mode 0600`. It reads the file and prints counts only.
* Green (L1): `python3 -I -B "$S/checks/scan_secrets.py" --runtime` reads
  `docker inspect` of this project's containers and `DC logs` in memory and
  prints `0 hits` or `rule, source, line number`; never the value.
* Green (L0): `UT tests.test_nanobrain_superset.SecretHandlingTests` asserts no
  script builds an argument list from a secret, compose uses `secrets:` rather
  than `environment:` for the four keys, no file mentions `PGPASSWORD` or
  `.pgpass`, and `role-sql` on a pseudo-terminal exits 2 with `refusing: stdout is a terminal`.
* Mitigation on any hit: rotate that secret, purge the source (log, file),
  rerun. A leaked role password is rotated with a new verifier through `role-sql --rotate`.

### A6 History, export and outgoing text

* Green (L0): `python3 -I -B "$S/checks/scan_secrets.py" --range origin/main..HEAD --tree "$S/export"`.
  For every commit in the range it scans the full patch and message, and every
  file under `export/`, for the four exact values, any password in a URI other
  than the mask, SCRAM verifiers, private keys, home-directory paths
  (`/Users/<name>/…`) and `session://` URIs that carry an id. Prints `commits=<n> files=<m> hits=0`, exit 0.
* Green (L0): `git log --all -p | python3 -I -B "$S/checks/scan_secrets.py" --stdin`
  prints `hits=0`: the four exact values and verifiers in any local ref, stash included.
* Green (L0): `python3 -I -B "$S/checks/scan_secrets.py" --text-file <draft>` on
  the PR body and on every item comment before it is posted prints `hits=0`.
* Red: the same commands on a fixture commit or text carrying a planted dummy secret exit 1.
* Mitigation: a hit before push means rewriting the local commit, which is
  safe because nothing was pushed. A hit after push is an incident: rotate first, then tell the owner.

### A7 Admin channel and fail-closed creation

* Channel (L3, first command of all): `ADMIN -c "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"`
  prints `t`. A password request shows as `fe_sendauth: no password supplied`.
  Anything but `t`: stop, O2.
* Pre-check (L3): `ADMIN -f - < "$S/role/preflight.sql"` (A8) must show the role absent.
* Green (L1): `CTL verify role` sends the role SQL to the fixture twice and
  prints `first=ok second=42710 snapshot=unchanged`.
* Create (L3, after O1): `CTL role-sql | ADMIN -f -` prints the command tags
  ending in `COMMIT`. A broken pipe or any error leaves no `COMMIT`, so nothing is kept.
* Green (L3): `ADMIN -c "SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit, rolreplication, rolbypassrls, rolconnlimit FROM pg_roles WHERE rolname='superset_ro'"`
  prints `f|f|f|f|f|f|3`.
* Green (L3): `ADMIN -c "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid IN (m.member, m.roleid) WHERE r.rolname='superset_ro'"` prints `0`.
* Red (L0): `UT tests.test_nanobrain_superset.RoleSqlTests` asserts the SQL
  sent live and to the fixture differs only in the verifier, has no
  `IF NOT EXISTS`, no `IN DATABASE`, and no `source_path` without the flag.
* Mitigation: none automated. A pre-existing role or an unusable channel goes to the owner.

### A8 Least privilege and PUBLIC

Before creation (L3): `ADMIN -f - < "$S/role/preflight.sql"` prints one line per
check of the table in 5.3, each `ok`, `report <count>` or `stop <count>`.
After creation (L3): `ADMIN -f - < "$S/role/inspect.sql"`, catalog only, one line each:

| Check | Expected |
| --- | --- |
| relations where `has_table_privilege('superset_ro', oid, 'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')` | `0` |
| columns where `has_column_privilege('superset_ro', …, 'SELECT')` outside the eight granted (nine with O3) | `0` |
| columns with `INSERT` or `UPDATE` for the role | `0` |
| `has_column_privilege` on `documents.content`, `documents.title`, `documents.metadata`, `documents.source_path` (without O3), `chunks.content`, `chunks.summary`, `workspaces.path`; `has_table_privilege` on `embeddings` | all `f` |
| `pg_default_acl` rows naming the role | `0` |
| `has_schema_privilege('superset_ro','public','CREATE')` and `has_database_privilege('superset_ro','nanobrain_personal','CREATE')` | `f` |
| `has_database_privilege('superset_ro','nanobrain_personal','TEMP')` | same as the preflight report; `t` only through `PUBLIC` |
| databases other than `nanobrain_personal` where `has_database_privilege('superset_ro', datname, 'CONNECT')`, as a count | same as the preflight report; "possible, extent unknown" |
| `pg_db_role_setting` rows of the role | one, with no database and the seven settings of 5.4 |

* Green (L1): `CTL verify inspect` prints the same lines on the fixture. Red:
  with a planted `GRANT SELECT ON public.documents TO PUBLIC`, preflight prints
  `stop 1` and the run creates no role.
* Diagnostic: any unexpected `t` or non-zero count, with the object name.
* Mitigation: an excess that comes from our grants means teardown and a fixed
  SQL. An excess that comes from `PUBLIC` is reported to the owner and left as
  it is. No other database is opened to learn more.

### A9 Nothing else changed

* Green (L3): `ADMIN -f - < "$S/role/snapshot.sql" | shasum -a 256` before and
  after install. The snapshot lists, excluding `superset_ro` itself: roles with
  attributes and settings (never password hashes), memberships, relation and
  column inventory, triggers, `pg_db_role_setting` of other roles, and
  **effective** ACLs of databases, schemas, relations and columns, for example
  `aclexplode(coalesce(datacl, acldefault('d', datdba)))`, without the role's
  own entries. The two digests are equal.
* The script also prints, outside the digest, `datacl form: default -> explicit`
  when that happened. It is expected, cannot be undone without an ACL edit, and
  is reported, not hidden.
* Green (L1): `CTL verify snapshot` on the fixture, whose database starts with
  a default ACL: digest equal after create and again after teardown. Red: a
  planted `GRANT SELECT ON ALL TABLES IN SCHEMA public TO PUBLIC` changes the digest.
* Diagnostic: `diff` of the two snapshots kept under ignored `evidence/`; only the digest is reported.
* Mitigation: teardown (section 11), then find the statement that touched something else.

### A10 Role settings

* Green (L2): the A23b line shows
  `parallel=0 statement_timeout=30s lock_timeout=2s read_only=on jit=off temp_file_limit=256MB`
  as seen by a session opened from the container.
* Green (L1): `CTL verify settings` prints the same values, then
  `sleep31=57014` (statement timeout cancels it), `set_statement_timeout=allowed`
  (a session can change it: a default, not a boundary) and
  `set_temp_file_limit=42501` (it cannot change this one). None of these three
  is ever run against `nanobrain-pg`.
* Red: on a fixture role created without the `ALTER ROLE` lines the first values are server defaults.
* Mitigation: teardown and recreate with the settings; connection options in Superset carry the same values.

### A11 ACL denial proof

`IN acl-proof` (L2), after `CTL verify acl-proof` (L1) has passed. In order:

1. Catalog precheck, no table row read: the role has no `UPDATE` privilege on
   `public.workspaces` or any of its columns, and the table is ordinary, with
   no rule and no trigger other than internal row-level ones. If the catalog
   shows an `UPDATE` right, the result is `fail` and the statement is **not**
   run. If the table does not qualify, the result is `unsafe target` and the
   statement is not run; no other table is tried.
2. One transaction that is always rolled back; the script has no commit call:

   ```sql
   BEGIN READ WRITE;
   SET LOCAL lock_timeout = '1s';
   UPDATE public.workspaces SET name = name WHERE false;
   ROLLBACK;
   ```

3. `SELECT … LIMIT 0` on `documents.content`, `documents.title`,
   `documents.source_path` (without O3), `workspaces.path` and `embeddings`.
4. `SELECT count(*) >= 0 FROM public.workspaces`.

* Expected: `precheck=ok write=42501 rolled_back=yes content=42501x5 read=ok acl-proof=pass`
  (`x4` with O3, where `source_path` is readable).
* Why this proves the ACL and changes nothing: the role's default is
  read-only and PostgreSQL tests that first, so without `READ WRITE` the
  refusal would be `25006` and say nothing about the ACL; a `25006` is an
  invalid proof, not a pass. A refused statement never starts, so no trigger
  fires. The statement runs only when the catalog predicts refusal; were it to
  run anyway, it matches no row on a table without statement triggers and is
  rolled back. No `DELETE` and no table with triggers is used.
* Fixture cases (L1, synthetic rows), printed by `CTL verify acl-proof`:
  `denied_trigger_table=42501 counter=unchanged` (a refused update fires no
  statement trigger); `granted_role=refused_by_precheck`;
  `granted_role_forced=UPDATE_0 counter=advanced` (run by the test itself: a
  statement trigger does fire on zero rows, which is why the precheck exists);
  `no_read_write=25006 invalid`; `lock_held=55P03`;
  `plan=Result one_time_filter=false` (no scan).
* Diagnostic: `write=<other code>` or `content=<n>x returned` names what the
  role can do. `55P03` means the lock wait hit one second: retry later, do not raise the timeout.
* Mitigation: stop Superset, run teardown, report.

### A12 Load safety

* Quiet window (L3): `ADMIN -c "SELECT (SELECT count(*) FROM pg_stat_activity WHERE application_name = 'pg_dump'), (SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend' AND state = 'active' AND pid <> pg_backend_pid() AND now() - query_start > interval '60 seconds'), (SELECT count(*) FROM pg_locks WHERE NOT granted)"`
  prints `0|0|0`. The counts are server-wide, so a dump of another database is
  seen too. The same-day confirmation (5.6) is quoted in the evidence. Either one missing: stop.
* Plan gate (L2): `IN explain` runs `EXPLAIN (FORMAT JSON)` for each registered
  dataset and for the SQL of each saved chart, and prints one line each:
  `c2 dataset ok cost=<n> nodes=<types>`, `c2 chart ok …`. Exit 1 on a
  sequential scan of `chunks` or `embeddings`, on any `Gather` node, or on cost above budget.
* Chart SQL source (L1 first): `CTL verify chart-sql` asks Superset for each
  chart's SQL without results and prints `query_only_statements=0 matches_executed=yes`,
  both read from the fixture's statement log. If the pinned version does not
  give that, the gate uses the SQL captured on the fixture instead, and says so.
* Red: a fixture dataset `SELECT count(*) FROM chunks` makes the gate exit 1 with `seq scan on chunks`.
* Static (L0): `UT tests.test_nanobrain_superset.DatasetLintTests` asserts no
  dataset mentions `embeddings`, `content`, `title`, `metadata`, `summary` or
  `path`, none outputs `source_path`, the exported dashboard has
  `refresh_frequency: 0` and cache timeouts ≥ 3600, and compose sets one worker and two threads.
* Mitigation: rewrite the query to use an index, narrow the window, or mark the chart unavailable.

### A13 Dashboard on real data

* Green (L0): `UT tests.test_nanobrain_superset.ExportTests.test_dashboard_has_five_charts`:
  one dashboard titled `nano-brain`, ≥ 5 charts, each bound to a dataset whose
  SQL is byte-identical to its file in `datasets/`; every chart metric is a
  plain sum of a dataset measure; C2 and C4 carry the word "estimate"; C6's
  title says documents, not transcripts; no dataset contains a literal row
  (`VALUES`, `generate_series`, `UNION ALL SELECT <constant>`).
* Green (L1): `CTL verify zero-states` on a fixture with no pending and no
  failed chunk prints `c2 pending=0 failed=0 rows=1`.
* Green (L2, L4): A17a and A17b, which require five charts with rows and no error state.
* Red: before the export exists the test fails with `export/ missing`.
* Mitigation: a chart that cannot be backed by real data is removed or shown as unavailable.

### A14 Values against independent aggregates

`IN aggregates` (L2), after `CTL verify aggregates` (L1). Per chart it opens one
`REPEATABLE READ, READ ONLY` transaction, runs the dataset query and a
differently shaped reference query in that snapshot, and compares:

| Chart | Reference | Rule |
| --- | --- | --- |
| C1 | `count(*)` of `documents` grouped by `workspace_hash` only | per-workspace sums equal; unknown-workspace bucket present if any |
| C2 | pending and failed via two separate `count(*)` with equality filters | equal; embedded is never below zero |
| C3 | total of the daily series vs the C2 pending count | equal |
| C4 | `pg_stat_user_tables.n_live_tup` vs `pg_class.reltuples` | both compared; flagged if they differ by more than 10 % |
| C5 | per-day `count(*)` using half-open `+07` timestamp ranges | equal for every day |
| C6 | session documents counted once by collection and once by tag, then merged | equal; with O3, distinct ids recomputed in Python from `(source, id)` pairs fetched without paths |
| C7 | sum of table sizes plus indexes vs `pg_database_size` | sum ≤ database size |
| C8 | per tag, `count(*) FILTER (WHERE tags @> ARRAY[tag])`; tagged plus untagged | per-tag counts equal; tagged plus untagged equals the C5 total |

Then `IN chart-values` (L2): each chart is run once through Superset with the
cache bypassed and must equal its dataset summed by the chart's dimensions.
The two reads cannot share a snapshot, so they run in the quiet window; a
difference is re-run once, and a second one is a failure.

* Output: `c1 dataset ok`, `c1 chart ok`, … and exit 0. Values are compared in
  memory; the log shows the chart id and `ok` or `mismatch`, never a value or a label.
* Red: a dataset with the join condition removed makes C1 report `mismatch`;
  a chart with a row limit of 1 makes `c1 chart mismatch`.
* Mitigation: fix the dataset or chart. A test that passes only with a tolerance on an exact chart is a failed test.

### A15 Timezone

* Green (L0): `UT tests.test_nanobrain_superset.DatasetLintTests.test_day_buckets_use_ict`:
  every dataset that buckets by day contains `AT TIME ZONE 'Asia/Ho_Chi_Minh'`,
  none casts a bare `timestamptz` to `date`, and none outputs a timestamp column.
  `ExportTests.test_chart_time_axis`: each time chart uses the `day` column
  with a time grain that is empty or one day.
* Green (L2): the C5 row of A14, whose reference uses explicit `+07` boundaries.
* Red: a fixture dataset bucketing in UTC fails the first lint; a fixture chart with a time grain on `created_at` fails the second.
* Mitigation: fix the SQL or the chart; do not rely on the session or Superset time zone.

### A16 Session and transcript semantics

* Green (L0): `UT tests.test_nanobrain_superset.SessionCountTests` feeds the C6
  expressions' Python twin with fixture rows. Default: a session document with
  one source tag counts under that source; none, an unknown one and two give
  "none", "other" and "ambiguous"; a non-session document is not counted; the
  title carries "not transcripts". With O3: two parts of one session are one
  transcript and two parts; a malformed id and an unknown layout land in
  "unparsed"; a non-part document is counted apart; the same id under two
  sources is two transcripts; one transcript with parts in two workspaces is
  one in the per-source total.
* Green (L1): `CTL verify aggregates` covers C6 on synthetic rows of every case above.
* Green (L2): `IN shapes` writes class names and counts only (source tag
  classes; with O3 also layout classes) to ignored `evidence/` and prints
  `shapes=written classes=<k>`; then the C6 row of A14.
* Red: a fixture that counts parts as transcripts fails the O3 case; a dataset that sums workspaces for the per-source total fails the last one.
* Mitigation: a source or layout that does not match the assumption is shown as "other" or "unparsed" with its count, and the affected bar is marked unavailable until the form is confirmed. The path grant is never added to get around this.

### A17 Payloads and headless browser

A17a needs no browser. A17b needs CloakBrowser installed as the owner's global
instructions describe; today it is not (section 13), and no other browser is
used in its place.

* Green A17a (L1 then L2): `CTL verify payload`, then `IN payload`. It requests
  every chart of the dashboard through Superset and asserts: ≥ 5 charts with
  ≥ 1 row, none in an error state, only allowlisted columns, and no value that
  looks like an absolute path, a `session://` URI, an email address or one of
  the four secrets. Prints `charts=<n> with_rows=<n> payload_hits=0`.
* Red A17a: on the fixture, whose synthetic rows hold path-like and
  address-like text, a dataset that selects `title` gives `payload_hits=1 rule=path chart=<id>`.
* Green A17b (L4): `node "$S/e2e/dashboard.mjs"`, headless. It resolves
  `cloakbrowser` from `${CLOAKBROWSER_E2E_HOME:-$HOME/cloakbrowser-e2e}` and exits
  3 with `missing prerequisite: cloakbrowser` if it is not there. It reads the
  admin password from `.env` itself, logs in, opens `nano-brain`, waits for
  every chart, and asserts ≥ 5 charts rendered, none in an error state, no
  console error. It writes `evidence/nano-brain.png`, mode 0600, with C1, C5,
  C6 and C8 masked and the login page never captured. Prints
  `charts=<n> masked=4 screenshot=written`.
* Red A17b: against a dashboard with a broken dataset it exits 1 with `chart <id>: error state`.
* Mitigation: fix the chart. Only the masked screenshot goes to the owner on the item; it is not committed and not put in the PR.

### A18 Export and reimport

* Green (L0): `UT tests.test_nanobrain_superset.ExportTests`: the database
  file's URI password is the mask, host is `host.docker.internal`, user is
  `superset_ro`, `allow_dml`, `allow_ctas`, `allow_cvas`, `allow_file_upload`
  and `expose_in_sqllab` are false; `superset_config.py` leaves
  `ALLOW_ADHOC_SUBQUERY` off; no file holds an absolute path.
* Green (L1): `CTL verify reimport` prints
  `isolation=ok import=ok dashboard=nano-brain charts=<n> datasets=<n> uuids=match charts_run=<n>/<n> down=ok`.
  The import gets the throwaway fixture password, never the real one.
* Red: with one chart file deleted from a copy of the export, it prints `uuids=mismatch` and exits 1.
* Mitigation: re-export from the working instance and scan again (A6).

### A19 README

* Green (L0): `UT tests.test_nanobrain_superset.ReadmeTests`: sections Start,
  Stop, URL, Login, Add a chart exist; the commands shown are the `ctl.py` ones;
  the Login section names `.env` and contains no password-like token.
* Red: fails before the file exists.
* Mitigation: fix the README; a command it shows must be one the tests run.

### A20 Teardown

* Green (L1): `CTL down` runs `DC down` without `-v`.
  Then `docker ps -a --filter label=com.docker.compose.project=nanobrain-superset -q | wc -l` prints `0`,
  `docker volume ls --filter label=com.docker.compose.project=nanobrain-superset -q | wc -l` prints `2`,
  and `docker inspect -f '{{.State.StartedAt}} {{.RestartCount}}' nanobrain-pg` prints the same line as before the stack was first started.
* Green (L1): `CTL verify teardown` prints `revoked=ok dropped=ok role=0 digest=equal down=ok`,
  for the default grant set and again for the O3 set, and
  `docker ps -a --filter label=io.conductor-orca.stack=nanobrain-superset-verify -q | wc -l` prints `0` afterwards.
* Green (L3, when rollback is ordered): section 11, ending with the A9 digest equal to the pre-install digest.
* Static (L0): `UT tests.test_nanobrain_superset.SafetyLintTests` asserts no
  script contains `prune`, `down -v`, `volume rm`, `pg_terminate_backend`,
  `restart`, `DROP OWNED`, `network connect`, `ALTER SYSTEM`, `pg_reload_conf`
  or a write to `pg_hba`, and no compose file contains `extra_hosts`.
  Volume removal exists only as the manual step 3 of section 11.
* Mitigation: if teardown stops part-way, rerun it; each step is a no-op when already done.

### A21 Process

* Full suite, before and after every commit: `UT discover -s tests -t .` exits 0 with no fewer tests than the base (195).
* Mutants (L0): `python3 -I -B "$S/checks/mutants.py"` applies each named
  mutant to a temporary copy and reruns the static tests against it:
  loopback → every interface; digest removed; secret in `environment:`;
  content column in a dataset; UTC day bucket; `allow_dml: true`; unmasked URI
  password; `refresh_frequency` 30; fixture network not internal; fixture
  port; real key name in the fixture file; role setting scoped to one
  database; `source_path` in the default grant; time grain on a timestamp;
  commit call in `probe.py`; host-side login as the role. Prints
  `killed 16/16`. A surviving mutant is a missing test and blocks the PR.
* Dependencies: Superset and Postgres image digests and the CloakBrowser
  version are listed in the PR with release dates and known advisories; no new
  Python package enters this repo.
* Review (L5): code review by a different vendor's model, a separate security
  review of role SQL, secret handling, probe and export, then the owner. CI:
  this repo has none today; if one appears it must be green.
* One feature PR, short commits, no merge. No trailer naming an assistant.
* Mitigation: a failing gate blocks the PR; it is fixed in the code, never by changing the gate.

### A22 Scope

* Green (L0): `UT tests.test_nanobrain_superset.ScopeLintTests`: the only
  database name in the tree is `nanobrain_personal`; a list of out-of-scope
  names (the team and dev databases, LinguaLive, Playpark, Azur) matches
  nothing under `ops/nanobrain-superset/` or its tests. The list is stored
  encoded and matched on word boundaries, so the test does not match itself or the word "azure".
* Green (L1): `CTL status` lists the databases registered in the running real
  Superset and prints `databases=1 name=nanobrain_personal` (`databases=0` before `register`).
* Green (L0): `SafetyLintTests` also asserts that no command or script names a
  database other than `nanobrain_personal` after `-d`, `dbname=` or in a URI.
* Mitigation: remove the reference; adding a second database is a new item.

### A23 The real data path

* Green (L1): `CTL verify data-path` runs both probes against the fixture and
  prints `reach=ok` and `target=fixture user=superset_ro db=nanobrain_personal … read=ok`.
  Red, same step: with a wrong throwaway password `connect=fail sqlstate=28P01`;
  with `fixture-pg` stopped `reach=fail class=dns`; told to expect `live`,
  the probe exits 1 with `refusing: target is fixture`.
* A23a (L2, no login, before any role exists): `IN reach` opens and closes a
  TCP connection to `host.docker.internal:5432` and prints `reach=ok`.
* A23b (L2, after role creation and `CTL register`): `IN connect` opens a
  session through Superset's own database object and prints one line:
  `target=live user=superset_ro db=nanobrain_personal server=16 parallel=0 statement_timeout=30s lock_timeout=2s read_only=on jit=off temp_file_limit=256MB read=ok`.
  Then A11 and A12 to A17a run through the same path.
* Diagnostic: `reach=fail class=<dns, refused or timeout>`;
  `connect=fail sqlstate=<28P01 password, 28000 pg_hba, 3D000 database, 53300 connection limit, 08… network>`.
  Nothing else is printed.
* Mitigation: none automated. On any failure stop Superset and report (O4).
  If the role already exists it is removed by section 11 step 2 unless the
  owner orders otherwise. A host-side success is never offered instead.

## 11. Teardown and rollback

Ordered from least to most intrusive. Each step names only resources this
item created.

1. **Stop** (reversible, data kept): `CTL down`.
2. **Remove the role** (owner-ordered, quiet window, L3). First
   `ADMIN -c "SELECT count(*) FROM pg_stat_activity WHERE usename='superset_ro'"`
   must print `0`; if not, wait, do not terminate sessions. Then
   `ADMIN -f - < "$S/role/teardown.sql"`:

   ```sql
   BEGIN;
   SET LOCAL lock_timeout = '2s';
   REVOKE SELECT (workspace_hash, collection, created_at, tags, source_path) ON public.documents FROM superset_ro;
   REVOKE SELECT (embed_status, created_at) ON public.chunks FROM superset_ro;
   REVOKE SELECT (hash, name) ON public.workspaces FROM superset_ro;
   REVOKE USAGE ON SCHEMA public FROM superset_ro;
   REVOKE CONNECT ON DATABASE nanobrain_personal FROM superset_ro;
   DROP ROLE superset_ro;
   COMMIT;
   ```

   The revokes mirror the grants; `source_path` is listed so one script serves
   both grant sets. `DROP ROLE` refuses (SQLSTATE `2BP01`) if the role still
   owns or is granted anything, and then the whole transaction rolls back, so
   a surprise is reported instead of being swept away. `DROP OWNED` is not
   used. The role's settings go with the role. Proof:
   `SELECT count(*) FROM pg_roles WHERE rolname='superset_ro'` prints `0`, and
   the A9 digest equals the pre-install digest. The stored form of the
   database ACL may stay explicit (A9); effective rights are as before.
3. **Delete local state** (destructive, owner approval each time): remove the
   two volumes by exact name
   (`docker volume rm nanobrain-superset_metadata-db nanobrain-superset_superset-home`)
   and delete `.env`. Never `prune`.
4. **Code**: before merge, close the PR and delete the branch; after merge, a revert PR.

A failed install is rolled back with steps 1 and 2 and started again; there is
no in-place repair of a half-created role. The fixture project needs no
rollback: it holds nothing after `down`.

## 12. Build order and gates

1. Review of this revision by a different vendor's model, then the owner's
   approval with O2 and O3 answered. O1 and O4 are answered later, on evidence.
2. L0: ignore file, then failing static tests, then code until green.
3. L1: real stack up without a data source, health; fixture project: isolation,
   role rehearsal, the synthetic ACL and trigger cases, settings, snapshot,
   teardown, chart SQL source, reimport, payloads.
4. Quiet window confirmed. Channel check, binding check, A23a, preflight.
   Report to the owner. Wait for O1.
5. A9 pre-snapshot; create the role; A7 to A9.
6. `CTL register`; A23b; A10, A11, dataset plan gate, dataset aggregates.
7. Build the charts, export, scrub, lint, fixture reimport; chart plan gate,
   chart values, A17a; A17b once CloakBrowser is available.
8. History and text scan (A6), then push, one PR, reviews. No merge by the worker.

## 13. Unverified facts and missing prerequisites

Reported, not worked around. No runtime evidence exists yet for any of them.

* **Data path.** Whether `host.docker.internal` reaches a loopback-only
  publish on the runtime in use, which runtime that is, and the source address
  and `pg_hba` rule PostgreSQL would apply. Only A23 answers this.
* **#366 report.** Loopback-only binding, 1 GB shared memory and the rotated
  admin password are as reported. Only the binding is checked (5.3).
* **Admin channel.** Superuser name, and whether local authentication inside
  the container works without a password (A7).
* **`PUBLIC` rights** here are unknown until the preflight; what `PUBLIC`
  could read in other databases stays unknown.
* **Fixture isolation.** That a network alias wins over the runtime's own
  `host.docker.internal`, and that an internal network leaves no default
  route: proven by `CTL verify isolation` before anything else runs.
* **Superset on the pinned version.** Tag and digest are not chosen (the docs
  describe master and mention 7.0.0; the newest indexed version is 6.1.0). To
  confirm there: compose secrets sourced from the environment, the import call
  and its password argument, the database-object call used by `probe.py`, the
  worker and thread variable names, the query-only chart request, and the
  default of `ALLOW_ADHOC_SUBQUERY`.
* **PostgreSQL behaviours** of section 3 are assumed until their fixture tests pass.
* **Live schema** was not inspected. Section 7 is read from a September checkout.
* **Session data.** Tag and collection conventions, the omp id form and the
  path layouts are assumptions from a few rows.
* **CloakBrowser** is not installed where the owner's instructions say:
  `/opt/homebrew/bin/cloakbrowser` and `~/cloakbrowser-e2e/` are absent; only
  `~/.cloakbrowser/` exists. A17b is blocked until this is restored.
* **`ctx7`** is not installed; it was run through `npx`.
