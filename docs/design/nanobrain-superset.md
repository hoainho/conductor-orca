# nano-brain Superset (local, read-only): design and test plan

Item #363, Personal. Status: **design only**. Nothing in this document has been
built, started, granted or queried. Build starts only after an independent
review by a different vendor's model and the owner's approval (section 12).

## 1. Goal

A local Apache Superset on this Mac, reachable only at `127.0.0.1`, with one
dashboard named `nano-brain` that shows at least five charts computed from the
real `nanobrain_personal` database through a login that can read a small set of
metadata columns and nothing else.

## 2. Reason

The owner wants to watch nano-brain (documents, embedding backlog, vectors,
synced transcripts, storage) without asking an agent each time. Today those
numbers come from ad hoc queries. A dashboard is useful only if it cannot harm
the database it observes, so most of this design is about the read-only role,
load limits and privacy; the charts are the small part.

## 3. Facts and how each is known

| Fact | Source | Status |
| --- | --- | --- |
| Base is `844e5a0` (`origin/main`), worktree clean, 195 tests pass | run in this worktree, 16 Dec | verified |
| This repo has no Janus, no `scripts/bin/harness-cli`, no CI workflow | file search in this worktree | verified |
| `ops/observability/` is the existing pattern: named compose project, digest pin, loopback ports, named volume | `ops/observability/docker-compose.yml` | verified |
| nano-brain tables and columns (section 7) | `nano-brain-go/migrations`, local checkout `49e058f` of 25 Sep | read from source, **not checked against the live DB** |
| `documents.created_at` is set on first insert; a re-ingest updates `updated_at` only | `ON CONFLICT (source_path, workspace_hash) DO UPDATE` in `nano-brain-go` | read from source |
| `nanobrain-pg` runs `pgvector/pgvector:pg16`, publishes 5432 on all interfaces, holds `nanobrain_personal` (about 17 GB) plus a team and a dev database | Nho's handoff of 16 Dec, recalled from NanoBrain | recalled, not re-verified |
| Shared memory is 64 MB and parallel reads can fail | Nho's ops note of 15 Dec, quoted in the task | recalled, not re-verified |
| Session documents use `source_path` `session://<source>/<session id>/part/<n>`, collection `sessions`, tags that include the source | three recalled documents (codex, claude, legacy) | observed on three rows only |
| Superset: `SECRET_KEY` is mandatory; the default image bundles `psycopg2-binary`; a database export never contains the password and stores the URI with a mask | Context7 `/apache/superset` (master docs and source) | documented, to confirm on the pinned version |

## 4. Decisions for the owner at approval

| # | Decision | Recommendation |
| --- | --- | --- |
| D1 | In PostgreSQL every role can connect to every database through `PUBLIC` unless that was revoked. `superset_ro` would then be able to open a session on the team and dev databases, where it could read only what `PUBLIC` can read. Removing that means changing an existing ACL, which this item forbids. | Accept and measure: criterion A8 reports whether `PUBLIC` has `CONNECT` there. Closing it is a separate item for Nho, together with binding 5432 to loopback. |
| D2 | How the one-time role DDL reaches the server. | `docker exec -i nanobrain-pg psql` with SQL on stdin, run by the approved implementer. No admin password is handed to a worker. The superuser name is not known yet (section 13). |
| D3 | Workspace names and tag strings are the owner's own labels. Showing them makes the charts readable. | Show workspace names. Mask the tags chart in the evidence screenshot. The screenshot goes to the owner on the item and is never committed. |
| D4 | Where the stack lives after merge. Named volumes do not depend on the path, but `.env` does, and a deleted worktree would take `SECRET_KEY` with it. | Run from `~/Document/Personal/conductor-orca` after merge. Move `.env` and `.pgpass` there once, by `mv`, same user, mode 0600. |
| D5 | Exact `chunks` and `embeddings` totals need a scan of a whole index. | Show totals as labelled estimates from planner statistics. Pending and failed chunk counts stay exact. |

## 5. Design

### 5.1 Topology

```
browser ── 127.0.0.1:<port> ──> superset ──> metadata (postgres, own volume)
                                    │
                                    └── host.docker.internal:5432 ──> nanobrain-pg / nanobrain_personal
                                        login superset_ro, read-only
```

* Compose project `nanobrain-superset` (fixed with `name:`), every resource
  also labelled `io.conductor-orca.stack=nanobrain-superset`.
* Services: `superset` and `metadata`. No Redis, Celery, alerts, thumbnails or
  example data. Usage telemetry off (`SCARF_ANALYTICS=false`).
* Network `nanobrain-superset-net`, created by the project. The stack does not
  join the network of `nanobrain-pg`; it reaches the published port through the
  host gateway, so nothing about `nanobrain-pg` changes.
* Volumes `nanobrain-superset_metadata-db` and `nanobrain-superset_superset-home`.
* The metadata database is a separate Postgres container and is never
  `nanobrain-pg`.
* Images pinned by tag and `sha256` digest. The Superset tag is chosen at build
  from the newest stable release and recorded with its digest (section 13).
* Only `superset` publishes a port: `127.0.0.1:${SUPERSET_PORT}:8088`.
  `ctl.py up` picks a free loopback port on first start and stores it in `.env`
  (the port is not a secret). On later starts it reuses that port; if another
  process holds it, start fails with a message naming the port and the
  occupant is left alone.
* Health: both services have a compose healthcheck; Superset answers
  `GET /health` with 200.
* Concurrency: one gunicorn worker with two threads, so at most two queries
  reach `nanobrain-pg` at a time.

### 5.2 Secrets

`ops/nanobrain-superset/.gitignore` is committed **before** any secret exists and
ignores `.env`, `.pgpass`, `evidence/` and `tmp/`. `ctl.py init-env` refuses to
run unless `git check-ignore` confirms both files are ignored. It then writes
four distinct values from `secrets.token_urlsafe(48)`:

`SUPERSET_SECRET_KEY`, `SUPERSET_ADMIN_PASSWORD`, `METADATA_DB_PASSWORD`,
`SUPERSET_RO_PASSWORD`.

Files are created with mode 0600. Values reach containers as compose secrets
mounted under `/run/secrets`, not as container environment, so `docker inspect`
does not show them. `superset_config.py` and `bootstrap.py` read those files.

No secret is ever a command-line argument. Consequences:

* The admin user is created by `bootstrap.py` inside the container, not by
  `superset fab create-admin --password`.
* The data source is registered by importing the committed export with the
  password supplied from the secret file, not by `superset set-database-uri`.
* The role password reaches PostgreSQL as a SCRAM-SHA-256 verifier computed
  locally, piped on stdin. The server log can then hold a verifier, never the
  password.

Commands that print resolved values are banned for this stack: `docker compose
config` without `--no-interpolate`, unfiltered `docker inspect`, `cat .env`,
`env`, `set -x`. The login password is read by the owner from `.env` directly;
the README says where it is, never what it is.

### 5.3 The read-only role

Run once by the approved implementer, inside the quiet window (5.4), as one
transaction. `CREATE ROLE` has no `IF NOT EXISTS`, so a pre-existing role fails
with SQLSTATE `42710` and the transaction changes nothing.

```sql
BEGIN;
SET LOCAL lock_timeout = '2s';
CREATE ROLE superset_ro LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT
  NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 3
  PASSWORD '<SCRAM-SHA-256 verifier>';        -- text generated by `ctl.py role-sql`, sent on stdin
GRANT CONNECT ON DATABASE nanobrain_personal TO superset_ro;
GRANT USAGE ON SCHEMA public TO superset_ro;
GRANT SELECT (workspace_hash, collection, created_at, source_path, tags)
  ON public.documents TO superset_ro;
GRANT SELECT (embed_status, created_at) ON public.chunks TO superset_ro;
GRANT SELECT (hash, name) ON public.workspaces TO superset_ro;
ALTER ROLE superset_ro IN DATABASE nanobrain_personal SET max_parallel_workers_per_gather = 0;
ALTER ROLE superset_ro IN DATABASE nanobrain_personal SET statement_timeout = '30s';
ALTER ROLE superset_ro IN DATABASE nanobrain_personal SET lock_timeout = '2s';
ALTER ROLE superset_ro IN DATABASE nanobrain_personal SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE superset_ro IN DATABASE nanobrain_personal SET default_transaction_read_only = on;
ALTER ROLE superset_ro IN DATABASE nanobrain_personal SET jit = off;
COMMIT;
```

What the role does not get: any privilege on `embeddings` (vectors), on
`documents.content`, `title` or `metadata`, on `chunks.content` or `summary`,
on `workspaces.path`, on the graph, telemetry and summarization tables; no
`ALTER DEFAULT PRIVILEGES`; no `ON ALL TABLES`; no membership in any role.

Three limits of this design, stated so nobody reads more into it:

* `source_path` is granted because distinct transcripts can only be counted
  from it, and a view would be a schema change. It contains file paths for
  non-session documents. The control is on the output side: no dataset returns
  it, SQL Lab is off for this database, and A17 checks what the browser receives.
* The per-role settings are guardrails. A session can change its own
  `statement_timeout`. The boundary is the ACL; Superset also sends the same
  settings as connection options and has DML, CTAS, file upload and SQL Lab
  turned off for this database.
* `PUBLIC` rights are inherited as they stand (D1). They are inspected and
  reported, not changed.

### 5.4 Load safety

* **Quiet window.** No command at level L2 or L3 runs until Nho confirms on
  #349 that the drain, the 15:30 test, the dump and the cleanup are finished,
  and the probe in A12 shows no dump and no long statement. Without both, stop
  and report.
* **Plan gate.** Every dataset query is run through `EXPLAIN` (no `ANALYZE`,
  so nothing executes) as `superset_ro`. A plan with a sequential scan on
  `chunks` or `embeddings`, any parallel node, or a total cost above the budget
  in `checks/plan_budget.json` blocks that chart. A blocked chart is shown as
  unavailable; it is not replaced with an invented number.
* **Refresh.** Chart cache is one hour (six for sizes). The dashboard has no
  auto-refresh. There are no scheduled queries.
* **No fanout.** One query per chart, at most one join (to `workspaces`, whose
  `hash` is unique, so the join cannot multiply rows).

### 5.5 Dashboard `nano-brain`

Each chart is a virtual dataset whose SQL is a file under `datasets/`, so the
same text is linted, explained, tested and exported.

| # | Chart | Source | Exactness | Access path |
| --- | --- | --- | --- | --- |
| C1 | Documents by workspace and collection | `documents`, `workspaces` | exact | scan of `documents`; allowed only if the plan gate passes, otherwise by workspace only via `idx_documents_workspace_hash` |
| C2 | Chunks: pending, failed, embedded | `chunks`, `pg_class` | pending and failed exact; embedded = estimated total minus those, **labelled estimate** | partial index `idx_chunks_embed_status` |
| C3 | Pending chunks by day they were created | `chunks` | exact | same partial index |
| C4 | Vectors and embedding coverage | `pg_class` only | **labelled estimate** | catalog |
| C5 | New documents per day by collection, last 30 days | `documents` | exact for the window | `idx_documents_created_at` |
| C6 | Synced transcripts by source and workspace | `documents` | exact; see below | `uq_documents_source_path_workspace` or the C1 scan |
| C7 | Database size and ten largest tables with their index size | catalog size functions | exact at query time | catalog |
| C8 | Tags on documents of the last 30 days | `documents` | exact for the window; documents with no tag are a named bucket | `idx_documents_created_at` |

Semantics that must not drift:

* **Created** means `documents.created_at`: the first time nano-brain stored
  the document. It is not the time the file or the session was made. The axis
  title says "first stored in nano-brain".
* **Days** are Asia/Ho_Chi_Minh days:
  `(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date`. The window filter is
  written against bare `created_at` so the index is used.
* **Transcripts (C6).** Rows with `source_path LIKE 'session://%'`. Source is
  path segment 3, session id is segment 4. A transcript is one distinct
  `(source, session id)` whose id passes the id pattern. The chart shows three
  separate numbers per source and workspace: distinct transcripts, part
  documents, and session documents that are not parts (for example summaries).
  Rows whose id does not pass go to a bucket named "unparsed"; they are not
  dropped and not counted as transcripts. Sources other than codex, claude and
  omp appear under their own name.
* **Estimates** come from `pg_class.reltuples`. When it is `-1` (never
  analyzed) the chart shows "unavailable".
* **History.** There is no backlog-over-time chart, because nano-brain keeps no
  such history and none is invented. If the owner later wants a trend, the
  snapshots are stored in the Superset metadata Postgres, never in nano-brain.

### 5.6 Export and reimport

The dashboard is exported with `superset export-dashboards`, unpacked to YAML
under `export/`, and committed. The database file keeps the masked URI. The
check in A6 scans it. `bootstrap.py` imports the same YAML on a fresh volume,
so the committed files are the source of truth.

Reimport is proven on a second project, `nanobrain-superset-verify`, with its
own metadata volume and no route to `nanobrain-pg`. It checks structure (same
dashboard, same chart and dataset UUIDs), not data.

### 5.7 Rehearsal database

Role SQL, the ACL proof and teardown are first run against a throwaway
Postgres 16 inside the `verify` project, loaded with `tests/fixtures/`
schema-only DDL for the four tables used. It exists to test statements. It is
never a data source of the `nano-brain` dashboard.

## 6. Files

All new, all in one feature PR. Nothing outside these paths changes.

| Path | Purpose |
| --- | --- |
| `ops/nanobrain-superset/.gitignore` | first commit; ignores `.env`, `.pgpass`, `evidence/`, `tmp/` |
| `ops/nanobrain-superset/docker-compose.yml` | project, pinned images, loopback port, secrets, healthchecks, labels |
| `ops/nanobrain-superset/superset_config.py` | reads secrets from files; cache, flags, limits |
| `ops/nanobrain-superset/bootstrap.py` | in-container: migrate metadata, create admin, import `export/` |
| `ops/nanobrain-superset/ctl.py` | `init-env`, `up`, `down`, `status`, `url`, `role-sql`, `verify-reimport`; stdlib only |
| `ops/nanobrain-superset/.env.example` | key names, no values |
| `ops/nanobrain-superset/role/{create,inspect,snapshot,teardown}.sql` | role DDL, ACL inspection, catalog snapshot, removal |
| `ops/nanobrain-superset/datasets/c1..c8_*.sql` | one query per chart |
| `ops/nanobrain-superset/checks/{acl_proof.sql,acl_proof.expected,explain_gate.py,verify_aggregates.py,scan_secrets.py,mutants.py,plan_budget.json}` | live and static checks |
| `ops/nanobrain-superset/e2e/dashboard.mjs` | headless CloakBrowser run |
| `ops/nanobrain-superset/export/**` | scrubbed YAML export |
| `ops/nanobrain-superset/README.md` | start, stop, URL, where the login is, how to add a chart |
| `tests/test_nanobrain_superset.py`, `tests/fixtures/nanobrain_superset/` | hermetic static tests, run by the existing gate |
| `docs/design/nanobrain-superset.md` | this document |

Planned commits, each short: ignore file; failing static tests; compose and
config; ctl and bootstrap; role SQL and checks; datasets; export; E2E; README.

## 7. Schema assumptions

From `nano-brain-go` at `49e058f`. The live database may be ahead or behind.
The approved implementer confirms each line with catalog-only queries
(`information_schema.columns`, `pg_indexes`, `pg_trigger`, `pg_database`,
`pg_class`), which read no table rows. A mismatch stops the affected chart.

| Assumption | Used by |
| --- | --- |
| Tables live in schema `public` | all grants |
| `documents(workspace_hash text not null, collection text not null default 'default', created_at timestamptz not null, source_path text not null default '', tags text[] nullable)` | C1, C5, C6, C8 |
| `chunks(embed_status text not null, check in 'pending','embedded','embed_failed'; created_at timestamptz not null)` | C2, C3 |
| `workspaces(hash text unique not null, name text not null)`; `documents.workspace_hash` has a foreign key to it | C1, C6 |
| Index `idx_chunks_embed_status (embed_status, created_at) WHERE embed_status IN ('pending','embed_failed')` exists | C2, C3 |
| Indexes `idx_documents_created_at`, `idx_documents_workspace_hash`, unique `uq_documents_source_path_workspace (source_path, workspace_hash) WHERE source_path != ''` exist | C1, C5, C6, C8 |
| `workspaces` has no trigger (`documents` and `chunks` do) | A11 uses `workspaces` |
| Database collation: if it is not `C`, a range on `source_path` is not a safe prefix test, and C6 must use the scan path | C6 |
| Size functions (`pg_total_relation_size` and related) need no privilege on the relation; `pg_database_size` needs `CONNECT` | C7 |
| `pg_class.reltuples` is maintained by autovacuum for `chunks` and `embeddings` | C2, C4 |
| Session id forms: UUID for codex and claude; `ses_…` for legacy; **omp form unknown** | C6 |

## 8. Risks

| Risk | Effect | Mitigation |
| --- | --- | --- |
| Dashboard queries compete with the drain or the dump | failed reads, slower backup | quiet window, plan gate, two-query ceiling, one-hour cache, no auto-refresh |
| Parallel query exhausts 64 MB shared memory | errors for nano-brain itself | parallel workers 0 on the role and again in connection options; plan gate rejects parallel nodes |
| A new password login on a port published to the network | brute force from the LAN | 48-byte random password, SCRAM, three-connection limit, ten readable columns; loopback binding stays Nho's follow-up |
| `source_path` readable by the role | file paths visible to whoever holds the role password | no dataset outputs it; SQL Lab off; A17 payload check; password only in mode 0600 files |
| A secret lands in git, a log, an export or a screenshot | credential leak | ignore-before-generate, file secrets, no secret arguments, A5 and A6 scans, banned commands |
| `superset_ro` can open other databases via `PUBLIC` | reads whatever `PUBLIC` may read there | measured and reported in A8; D1 |
| Live schema differs from the source checkout | wrong or failing charts | section 7 checks; chart blocked, not guessed |
| Stale planner statistics | wrong estimates | label; `-1` shows unavailable; A14 compares two catalog sources |
| Superset version drift or a bad upstream image | breakage, supply chain | digest pin; dependency review in A21 |
| Worktree deleted with `.env` inside | metadata unreadable, admin login lost | D4; README recovery: new volume, re-import from `export/` |
| CloakBrowser not installed as documented | A17 cannot run | reported as a missing prerequisite (section 13); no substitute browser |
| The probe statement in A11 takes a row-exclusive lock for an instant | would wait behind a schema migration | `lock_timeout` 1s, quiet window, rollback |

## 9. Acceptance criteria

Levels: **L0** static, hermetic; **L1** this stack's own containers only;
**L2** `nanobrain-pg` as `superset_ro`; **L3** `nanobrain-pg` as admin
(owner-approved); **L4** headless browser; **L5** review.

| # | Criterion | Level |
| --- | --- | --- |
| A1 | Own compose project, labels, network, two named volumes, own metadata DB; shares nothing | L0, L1 |
| A2 | Every image pinned by digest; no `latest` | L0 |
| A3 | Only Superset publishes a port, on `127.0.0.1`, chosen at run time | L0, L1 |
| A4 | Both services healthy; `/health` returns 200 | L1 |
| A5 | `.env` ignored before generation; four distinct strong secrets; none in arguments, logs or container environment | L0, L1 |
| A6 | Every commit and the unpacked export are free of secrets before any push | L0 |
| A7 | Role creation fails closed on an existing role; role has no elevated attribute | L1, L3 |
| A8 | Only `CONNECT`, schema `USAGE` and the ten column grants; no content, no default or blanket grant; `PUBLIC` access inspected and reported | L3 |
| A9 | No existing role, ACL, schema object or setting changed | L3 |
| A10 | Role session: parallel 0, statement timeout ≤ 30s, lock timeout 2s, read-only default | L2 |
| A11 | A write is refused by ACL, content is refused, an allowed read works | L1, L2 |
| A12 | Quiet window held; every dataset passes the plan gate | L3, L2 |
| A13 | Dashboard `nano-brain` has ≥ 5 charts on real data; estimates and unavailable metrics labelled; no invented numbers | L0, L4 |
| A14 | Each chart equals an independent aggregate taken in the same snapshot | L2 |
| A15 | Day buckets are Asia/Ho_Chi_Minh | L0, L2 |
| A16 | Transcript count is distinct validated ids, apart from parts and other session documents | L0, L2 |
| A17 | Headless CloakBrowser: login, dashboard renders, payloads carry no path or secret, owner-only screenshot | L4 |
| A18 | Scrubbed YAML export committed and reimported into an isolated Superset | L0, L1 |
| A19 | README covers start, stop, URL, where the login is, adding a chart | L0 |
| A20 | Teardown stops only this stack, removes the role, leaves ACLs as before, keeps volumes | L1, L3 |
| A21 | Red then green per criterion; full suite; mutants killed; dependency, other-vendor and security review; one PR, no merge | L0, L5 |
| A22 | Only `nanobrain_personal`; no Playpark, Azur, LinguaLive, team, dev or external data or service | L0, L1 |

## 10. Test plan

Shell setup used by every command below. No command takes a secret as an
argument, and none prints one.

```sh
R="$(git rev-parse --show-toplevel)"; S="$R/ops/nanobrain-superset"; P=nanobrain-superset
DC()    { docker compose -p "$P" -f "$S/docker-compose.yml" --env-file "$S/.env" "$@"; }
RO()    { PGPASSFILE="$S/.pgpass" PGCONNECT_TIMEOUT=5 PGAPPNAME=nanobrain-superset-check \
          psql -X -q -At -v ON_ERROR_STOP=1 "host=127.0.0.1 port=5432 dbname=nanobrain_personal user=superset_ro" "$@"; }
ADMIN() { docker exec -i nanobrain-pg psql -X -q -At -v ON_ERROR_STOP=1 -U "$NB_ADMIN_USER" -d nanobrain_personal "$@"; }
REH()   { docker compose -p nanobrain-superset-verify -f "$S/docker-compose.yml" --profile rehearsal \
          exec -T rehearsal-pg psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d rehearsal "$@"; }
UT()    { python3 -I -B -m unittest "$@"; }
```

"Red" is the same command run before the implementing commit; it must fail for
the stated reason, and that output is kept as evidence. Tests are never relaxed
to get green.

### A1 Isolation

* Red: `UT tests.test_nanobrain_superset.ComposeTests` fails, compose file absent.
* Green (L0): same command. Asserts `name: nanobrain-superset`, the stack label
  on every service, network and volume, no `external:` resource, no
  `network_mode: host`, no `container_name` equal to an existing container.
* Green (L1): `docker ps --filter label=io.conductor-orca.stack=nanobrain-superset --format '{{.Names}}' | wc -l` prints `2`;
  `docker network inspect nanobrain-superset-net --format '{{len .Containers}}'` prints `2`.
* Diagnostic: test names the offending key; a count other than 2 means a stray or missing container.
* Mitigation: fix the compose file; never attach to another project's network.

### A2 Pinned versions

* Red/Green (L0): `UT tests.test_nanobrain_superset.ComposeTests.test_images_pinned_by_digest`.
  Every `image:` matches `^[^:@]+:[^:@]+@sha256:[0-9a-f]{64}$`.
* Diagnostic: `image not pinned: <service>`.
* Mitigation: resolve the digest with `docker buildx imagetools inspect <image>:<tag>` and record it.

### A3 Loopback only, port chosen at run time

* Green (L0): `UT tests.test_nanobrain_superset.ComposeTests.test_only_superset_publishes_loopback`.
  Exactly one `ports` entry, `127.0.0.1:${SUPERSET_PORT}:8088`.
* Green (L1): `docker ps --filter label=com.docker.compose.project=nanobrain-superset --format '{{.Names}} {{.Ports}}'`.
  The `superset` line contains `127.0.0.1:`; no line contains `0.0.0.0:` or `:::`.
* Green (L1): `python3 -I -B "$S/ctl.py" up` twice with the port held by a
  listener in between: second start exits non-zero with `port <n> is in use`.
* Mitigation: stop the stack; correct the binding; nothing else on the host is stopped.

### A4 Health

* Green (L1): `DC ps --format '{{.Service}} {{.Health}}'` prints `metadata healthy` and `superset healthy`.
* Green (L1): `curl -s -o /dev/null -w '%{http_code}\n' "$(python3 -I -B "$S/ctl.py" url)/health"` prints `200`.
* Red: both fail before `up`: no containers, `000`.
* Diagnostic: `unhealthy` or `starting` after 180s. Logs go through A5's runtime scan before anyone reads or pastes them.
* Mitigation: `DC down` (no `-v`), fix, `up` again.

### A5 Secrets

* Red: `python3 -I -B "$S/ctl.py" init-env` in a tree where the ignore rule is
  removed exits 2 with `refusing: .env is not ignored`.
* Green (L0): `git check-ignore -q "$S/.env" "$S/.pgpass" && echo ignored` prints `ignored`.
* Green (L0): `python3 -I -B "$S/checks/scan_secrets.py" --env-shape` prints
  `4 keys, distinct, each >= 48 chars, mode 0600`. It reads the file and prints counts only.
* Green (L1): `python3 -I -B "$S/checks/scan_secrets.py" --runtime` reads
  `docker inspect` and `DC logs` in memory and prints `0 hits` or `rule, source, line number`; never the value.
* Green (L0): `UT tests.test_nanobrain_superset.SecretHandlingTests` asserts no
  script builds an argument list from a secret, and compose uses `secrets:`
  rather than `environment:` for the four keys.
* Mitigation on any hit: rotate that secret, purge the source (log, file), rerun. A leaked role password is rotated with a new verifier through `role-sql`.

### A6 History and export scan

* Green (L0): `python3 -I -B "$S/checks/scan_secrets.py" --range origin/main..HEAD --tree "$S/export"`.
  For every commit in the range it scans the full patch and message, and every
  file under `export/`, for the four exact values, any password in a URI other
  than the mask, SCRAM verifiers, private keys, home-directory paths
  (`/Users/<name>/…`) and `session://` URIs that carry an id. Prints `commits=<n> files=<m> hits=0`, exit 0.
* Red: the same command on a fixture commit carrying a planted dummy secret exits 1.
* Mitigation: a hit before push means rewriting the local commit, which is safe because nothing was pushed. A hit after push is an incident: rotate first, then tell the owner.

### A7 Role creation fails closed

* Green (L1, rehearsal DB): run `python3 -I -B "$S/ctl.py" role-sql | REH -f -`
  twice. First run exits 0. Second run exits 3 with `ERROR:  role "superset_ro" already exists`
  (SQLSTATE `42710`), and the snapshot of A9 is unchanged.
* Green (L3): `ADMIN -c "SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit, rolreplication, rolbypassrls, rolconnlimit FROM pg_roles WHERE rolname='superset_ro'"`
  prints `f|f|f|f|f|f|3`.
* Green (L3): `ADMIN -c "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid IN (m.member, m.roleid) WHERE r.rolname='superset_ro'"` prints `0`.
* Pre-check (L3, before creation): `ADMIN -c "SELECT count(*) FROM pg_roles WHERE rolname='superset_ro'"` must print `0`. If it prints `1`, stop: the role is not ours to reuse or drop.
* Mitigation: none automated. A pre-existing role goes to the owner.

### A8 Least privilege and PUBLIC

`ADMIN -f - < "$S/role/inspect.sql"` (L3) runs catalog-only queries and prints one line each:

| Check | Expected |
| --- | --- |
| relations where `has_table_privilege('superset_ro', oid, 'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')` | `0` |
| columns where `has_column_privilege('superset_ro', …, 'SELECT')` outside the ten granted | `0` unless `PUBLIC` grants exist; each such column is listed |
| columns with `INSERT` or `UPDATE` for the role | `0` |
| `has_column_privilege` on `documents.content`, `documents.title`, `documents.metadata`, `chunks.content`, `chunks.summary`, `workspaces.path`; `has_table_privilege` on `embeddings` | all `f` |
| `pg_default_acl` rows naming the role | `0` |
| `has_schema_privilege('superset_ro','public','CREATE')` | `f` |
| `has_database_privilege('superset_ro', datname, 'CONNECT')` per database | `t` for `nanobrain_personal`; others reported for D1 |
| `has_database_privilege('superset_ro','nanobrain_personal','CREATE')` and `'TEMP'` | `f`; `TEMP` reported if `PUBLIC` holds it |
| `SECURITY DEFINER` functions executable by the role in `public` | listed; expected none |
| table and column grants to `PUBLIC` outside system schemas | listed |

* Red: before the role exists the script exits 3 with `role "superset_ro" does not exist`.
* Diagnostic: any unexpected `t` or non-zero count, with the object name.
* Mitigation: an excess that comes from our grants is revoked and the SQL fixed. An excess that comes from `PUBLIC` is reported to the owner and left as it is.

### A9 Nothing else changed

* Green (L3): `ADMIN -f - < "$S/role/snapshot.sql" | shasum -a 256` before
  install and after install. The snapshot lists, excluding `superset_ro`
  itself: roles with attributes and settings (never password hashes),
  memberships, `datacl`, `nspacl`, `relacl` and `attacl` with the role's own
  entries filtered out, relation and column inventory, triggers, and
  `pg_db_role_setting` for other roles. The two digests are equal.
* Red: on the rehearsal DB, a deliberately wide grant (`GRANT SELECT ON ALL TABLES … TO PUBLIC`) changes the digest.
* Diagnostic: `diff` of the two snapshots kept under ignored `evidence/`; only the digest is reported.
* Mitigation: teardown (section 11), then find the statement that touched something else.

### A10 Role guardrails

* Green (L2): `RO -c "SELECT current_setting('max_parallel_workers_per_gather'), current_setting('statement_timeout'), current_setting('lock_timeout'), current_setting('default_transaction_read_only'), current_setting('jit')"`
  prints `0|30s|2s|on|off`.
* Green (L1, rehearsal): `SELECT pg_sleep(31)` as the role ends with `canceling statement due to statement timeout` (SQLSTATE `57014`). Not run against `nanobrain-pg`.
* Red: on a rehearsal role created without the `ALTER ROLE` lines the first command prints server defaults.
* Mitigation: re-apply the settings; connection options in Superset carry the same values.

### A11 ACL denial proof

L1 on the rehearsal DB first, then L2 once:
`RO -f "$S/checks/acl_proof.sql" 2>&1 | grep -v 'LOCATION:' | diff - "$S/checks/acl_proof.expected"`
prints nothing and exits 0.

```sql
\set ON_ERROR_STOP off
\set VERBOSITY verbose
BEGIN READ WRITE;
SET LOCAL lock_timeout = '1s';
UPDATE public.workspaces SET name = name WHERE false;   -- no trigger, no row
ROLLBACK;
SELECT content FROM public.documents LIMIT 0;
SELECT path FROM public.workspaces LIMIT 0;
SELECT count(*) >= 0 FROM public.workspaces;
```

* Expected, in order: `ERROR:  42501: permission denied for table workspaces`;
  `ROLLBACK`; two more `42501` errors (`documents`, `workspaces`); then `t`.
* Why this is a real ACL test: `WHERE false` touches no row and fires no
  trigger, and the privilege check happens when the statement starts. The
  transaction is opened `READ WRITE` on purpose: the role's default is
  read-only, and PostgreSQL tests read-only mode before privileges, so without
  it the refusal would be `25006` and would say nothing about the ACL. A
  `25006` in the output is therefore an invalid proof, not a pass.
* Red: on the rehearsal DB, as a role that was granted `UPDATE`, the first statement prints `UPDATE 0`.
* Diagnostic: the `diff` shows the line. `UPDATE 0` or a returned column means the role can write or read content. `55P03` means the lock wait hit one second: retry later, do not raise the timeout.
* Mitigation: stop Superset, run teardown, report.

### A12 Load safety

* Quiet window (L3): `ADMIN -c "SELECT count(*) FILTER (WHERE application_name = 'pg_dump'), count(*) FILTER (WHERE state = 'active' AND now() - query_start > interval '60 seconds') FROM pg_stat_activity WHERE datname = 'nanobrain_personal' AND pid <> pg_backend_pid()"`
  prints `0|0`, and Nho's confirmation on #349 is quoted in the evidence. Either one missing: stop.
* Plan gate (L2): `python3 -I -B "$S/checks/explain_gate.py"` runs
  `EXPLAIN (FORMAT JSON)` for each file in `datasets/` and prints one line per
  dataset: `c2 ok cost=<n> nodes=<types>`. Exit 1 on a sequential scan of
  `chunks` or `embeddings`, on any `Gather` node, or on cost above budget.
* Red: a fixture dataset `SELECT count(*) FROM chunks` makes the gate exit 1 with `seq scan on chunks`.
* Static (L0): `UT tests.test_nanobrain_superset.DatasetLintTests` asserts no
  dataset mentions `embeddings`, `content`, `title`, `metadata`, `summary` or
  `path`, none selects `source_path` into its output, and the exported
  dashboard has `refresh_frequency: 0` and cache timeouts ≥ 3600.
* Mitigation: rewrite the query to use an index, narrow the window, or mark the chart unavailable.

### A13 Dashboard on real data

* Green (L0): `UT tests.test_nanobrain_superset.ExportTests.test_dashboard_has_five_charts`:
  one dashboard titled `nano-brain`, ≥ 5 charts, each bound to a dataset whose
  SQL is byte-identical to its file in `datasets/`; charts C2 and C4 carry the
  word "estimate" in title or description; no dataset contains a literal row
  (`VALUES`, `generate_series`, `UNION ALL SELECT <constant>`).
* Green (L4): covered by A17, which requires five charts with rows and no error state.
* Red: before the export exists the test fails with `export/ missing`.
* Mitigation: a chart that cannot be backed by real data is removed or shown as unavailable.

### A14 Chart values against independent aggregates

`python3 -I -B "$S/checks/verify_aggregates.py"` (L2) opens one
`REPEATABLE READ, READ ONLY` transaction per chart, runs the dataset query and a
differently shaped reference query in that same snapshot, and compares:

| Chart | Reference | Rule |
| --- | --- | --- |
| C1 | `count(*)` of `documents` grouped by `workspace_hash` only (index-only) | per-workspace sums equal; unknown-workspace bucket present if any |
| C2 | pending and failed via two separate `count(*)` with equality filters | equal |
| C3 | total of the daily series vs the C2 pending count | equal |
| C4 | `pg_stat_user_tables.n_live_tup` vs `pg_class.reltuples` | both printed; flagged if they differ by more than 10 % |
| C5 | per-day `count(*)` using half-open `+07` timestamp ranges | equal for every day |
| C6 | distinct ids recomputed in Python from `(source, id)` pairs fetched without paths | equal |
| C7 | sum of table sizes plus indexes vs `pg_database_size` | sum ≤ database size |
| C8 | documents in the window counted with and without tags | their sum equals the C5 total; the untagged bucket equals the reference |

* Output: `c1 ok`, … and exit 0. Values are compared in memory; the log shows the chart id and `ok` or `mismatch`, never a value or a label.
* Red: a dataset with the join condition removed makes C1 report `mismatch`.
* Mitigation: fix the dataset. A test that passes only with a tolerance on an exact chart is a failed test.

### A15 Timezone

* Green (L0): `UT tests.test_nanobrain_superset.DatasetLintTests.test_day_buckets_use_ict`:
  every dataset that buckets by day contains `AT TIME ZONE 'Asia/Ho_Chi_Minh'`, and none casts a bare `timestamptz` to `date`.
* Green (L2): the C5 row of A14, whose reference uses explicit `+07` boundaries.
* Red: a fixture dataset bucketing in UTC fails the lint.
* Mitigation: fix the SQL; do not rely on the session or Superset time zone.

### A16 Transcript semantics

* Green (L0): `UT tests.test_nanobrain_superset.TranscriptParseTests` feeds the
  C6 expressions' Python twin with fixture paths: two parts of one session
  count as one transcript and two parts; a malformed id lands in "unparsed"; a
  non-part session document is counted apart; the same id under two sources is two transcripts.
* Green (L2): the C6 row of A14.
* Red: a fixture that counts parts as transcripts fails the first case.
* Mitigation: if the omp path form differs from the assumption, the omp bar is marked unavailable until the form is confirmed.

### A17 Headless browser

Prerequisite: CloakBrowser installed as the owner's global instructions
describe. Today it is not (section 13). The test is not run with another
browser in its place.

* Green (L4): `node "$S/e2e/dashboard.mjs"` with the admin password read from
  `.env` inside the script. Headless. It logs in, opens `nano-brain`, waits for
  every chart, and asserts: ≥ 5 charts rendered with ≥ 1 row; no chart in an
  error state; no browser console error; every `/api/v1/chart/data` response
  has only allowlisted columns and no value matching an absolute path,
  `session://`, an email address, or any of the four secrets. It writes
  `evidence/nano-brain.png` with the tags chart masked and the login page never captured.
  Prints `charts=<n> payload_hits=0 screenshot=written`.
* Red: against a dashboard with a chart whose dataset is broken, it exits 1 with `chart <id>: error state`.
* Mitigation: fix the chart. The screenshot is attached to the item for the owner and is not committed or put in the PR.

### A18 Export and reimport

* Green (L0): `UT tests.test_nanobrain_superset.ExportTests`: the database
  file's URI password is the mask, host is `host.docker.internal`, user is
  `superset_ro`, `allow_dml`, `allow_ctas`, `allow_cvas`, `allow_file_upload`
  and `expose_in_sqllab` are false; no file holds an absolute path.
* Green (L1): `python3 -I -B "$S/ctl.py" verify-reimport` starts project
  `nanobrain-superset-verify` on a fresh volume with no route to
  `nanobrain-pg`, imports `export/`, lists dashboards, charts and datasets
  through the API, prints `dashboard=nano-brain charts=<n> uuids=match`, then
  removes that project's own containers, network and volume by project label.
* Red: with one chart file deleted from a copy of the export, it prints `uuids=mismatch` and exits 1.
* Mitigation: re-export from the working instance and scan again (A6).

### A19 README

* Green (L0): `UT tests.test_nanobrain_superset.ReadmeTests`: sections Start,
  Stop, URL, Login, Add a chart exist; the commands shown are the `ctl.py` ones;
  the Login section names `.env` and contains no password-like token.
* Red: fails before the file exists.

### A20 Teardown

* Green (L1): `python3 -I -B "$S/ctl.py" down` runs `DC down` without `-v`.
  Then `docker ps -a --filter label=com.docker.compose.project=nanobrain-superset -q | wc -l` prints `0`,
  `docker volume ls --filter label=com.docker.compose.project=nanobrain-superset -q | wc -l` prints `2`,
  and `docker inspect -f '{{.State.StartedAt}} {{.RestartCount}}' nanobrain-pg` prints the same line as before the stack was first started.
* Green (L1 rehearsal, then L3 when rollback is ordered): section 11, ending with the A9 digest equal to the pre-install digest.
* Static (L0): `UT tests.test_nanobrain_superset.SafetyLintTests` asserts no
  script contains `prune`, `down -v`, `volume rm`, `pg_terminate_backend`,
  `restart` or `DROP OWNED`. Volume removal exists only as the manual step 3 of section 11.
* Mitigation: if teardown stops part-way, rerun it; each step is a no-op when already done.

### A21 Process

* Full suite, before and after every commit: `UT discover -s tests -t .` exits 0 with no fewer tests than the base (195).
* Mutants (L0): `python3 -I -B "$S/checks/mutants.py"` applies each named
  mutant to a temporary copy and reruns the static tests against it:
  loopback → all interfaces; digest removed; secret moved to `environment:`;
  a content column added to a dataset; UTC day bucket; `allow_dml: true`;
  unmasked URI password; `refresh_frequency` 30. Prints `killed 8/8`. A
  surviving mutant is a missing test and blocks the PR.
* Dependencies: Superset and Postgres image digests and the CloakBrowser
  version are listed in the PR with release dates and known advisories; no new
  Python package enters this repo.
* Review (L5): code review by a different vendor's model, a separate security
  review of role SQL, secret handling and export, then the owner. CI: this
  repo has none today; if one appears it must be green.
* One feature PR, short commits, no merge. No trailer naming an assistant.

### A22 Scope

* Green (L0): `UT tests.test_nanobrain_superset.ScopeLintTests`: the only
  database name in the tree is `nanobrain_personal`; the strings `maus_team`,
  `nanobrain_dev`, `lingualive`, `playpark`, `azur` appear nowhere under
  `ops/nanobrain-superset/` or its tests.
* Green (L1): `python3 -I -B "$S/ctl.py" status` lists the databases registered
  in the live instance through the API and prints `databases=1 name=nanobrain_personal`.
* Mitigation: remove the reference; adding a second database is a new item.

## 11. Teardown and rollback

Ordered from least to most intrusive. Each step names only resources this
project created.

1. **Stop** (reversible, data kept): `python3 -I -B "$S/ctl.py" down`.
2. **Remove the role** (owner-ordered, quiet window, L3). First
   `ADMIN -c "SELECT count(*) FROM pg_stat_activity WHERE usename='superset_ro'"`
   must print `0`; if not, wait, do not terminate sessions. Then
   `ADMIN -f - < "$S/role/teardown.sql"`:

   ```sql
   BEGIN;
   SET LOCAL lock_timeout = '2s';
   REVOKE SELECT (workspace_hash, collection, created_at, source_path, tags) ON public.documents FROM superset_ro;
   REVOKE SELECT (embed_status, created_at) ON public.chunks FROM superset_ro;
   REVOKE SELECT (hash, name) ON public.workspaces FROM superset_ro;
   REVOKE USAGE ON SCHEMA public FROM superset_ro;
   REVOKE CONNECT ON DATABASE nanobrain_personal FROM superset_ro;
   DROP ROLE superset_ro;
   COMMIT;
   ```

   The revokes mirror the grants one for one. `DROP ROLE` refuses (SQLSTATE
   `2BP01`) if the role still owns or is granted anything, and then the whole
   transaction rolls back, so a surprise is reported instead of being swept
   away. `DROP OWNED` is not used. Per-database settings go with the role.
   Proof: `SELECT count(*) FROM pg_roles WHERE rolname='superset_ro'` prints
   `0`, and the A9 digest equals the pre-install digest.
3. **Delete local state** (destructive, owner approval each time): remove the
   two volumes by exact name
   (`docker volume rm nanobrain-superset_metadata-db nanobrain-superset_superset-home`)
   and delete `.env` and `.pgpass`. Never `prune`.
4. **Code**: before merge, close the PR and delete the branch; after merge, a revert PR.

A failed install is rolled back with steps 1 and 2 and started again; there is
no in-place repair of a half-created role.

## 12. Build order and gates

1. Other-vendor review of this document, then the owner's approval, with D1 to D5 answered.
2. L0: ignore file, then failing static tests, then code until green.
3. L1: stack up, health, rehearsal of role SQL, ACL proof and teardown.
4. Owner approval for the role DDL; quiet window confirmed; A9 pre-snapshot; create role; A7 to A9.
5. L2: A10, A11, plan gate, aggregates.
6. Author charts, export, scrub, reimport check; L4 once CloakBrowser is available.
7. History scan (A6), then push, one PR, reviews. No merge by the worker.

## 13. Unverified facts and missing prerequisites

Reported, not worked around.

* **CloakBrowser** is not installed where the owner's instructions say:
  `/opt/homebrew/bin/cloakbrowser` and `~/cloakbrowser-e2e/` are absent; only
  `~/.cloakbrowser/` exists. A17 is blocked until this is restored.
* **`ctx7`** is not installed; it was run through `npx`. The docs it returned
  describe the master branch and mention 7.0.0; the newest version in its index
  is 6.1.0. The tag and digest to pin are not chosen yet.
* **`nanobrain-pg` details** (image, published interface, database sizes,
  shared memory) come from Nho's handoff and were not re-checked here, because
  this phase runs no container or database command. Unknown: superuser name,
  `pg_hba` rules for connections arriving through the host gateway, database
  collation, deployed migration level, and which Docker runtime provides
  `host.docker.internal`.
* **Live schema** was not inspected. Section 7 is read from a September checkout.
* **omp transcript path form** and whether session summaries exist as documents are assumptions.
* **Compose secrets sourced from the environment**, the in-container import
  call used by `bootstrap.py`, the gunicorn worker settings of the pinned image,
  and whether import contacts the data source are to be confirmed on the pinned versions.
* **Host `psql`** exists at `/opt/homebrew/bin/psql`; its version was not checked.
* **NanoBrain `memory_query`** in workspace Personal did not answer and was not retried during the drain.
