# Item 366: LinguaLive Memory embeddings

Enabled local Ollama `nomic-embed-text` (768 dimensions, `http://localhost:11434`) on nano-brain v2026.12.1504. `server.serve_only` remains `true`: the provider serves requests, but the embed queue, watcher and harvester do not run. New chunks stay pending until an operator calls `POST /api/v1/embed` for their registered workspace, without `force`, until `remaining` is zero.

## Backup and verification

`~/Library/Application Support/LinguaLive Memory/backups/lingualive_memory-pre-embed-20261216.dump`: custom dump, `pg_restore --file=/dev/null` exit 0 before promotion, SHA-256 `8126d0220f7944a4c0e850fa19b0d1ff74778469eb935caa12c6f143402ef80d`.

Restored the dump into an isolated PostgreSQL container using the production image. Drained the four registered workspaces via the installed binary's `POST /api/v1/embed` in serve-only mode, then applied the same method live after a launchd restart. Before, scratch after, and live after had these same counts:

| Workspace (alphabetical order) | Documents | Chunks |
|---|---:|---:|
| 1 | 203 | 203 |
| 2 | 228 | 231 |
| 3 | 364 | 563 |
| 4 | 718 | 1,166 |
| **Total** | **1,513** | **2,163** |

Both drains moved 2,163 pending chunks to embedded, with zero pending, failed, or null blob IDs. All 2,163 chunks linked to the requested model through 2,163 `embeddings` rows and 1,675 distinct `halfvec(768)` vector rows. Document and chunk fingerprints and document insert/update/delete counters were unchanged. Scratch logs explicitly disabled watcher, queue, and harvester; live retained warn-level logging with no worker-start evidence. Scratch and live `/health` returned `ok`; `POST /api/v1/vsearch` and `POST /api/v1/query` each returned three Keyloop Interview results. Removed the owned scratch container and volume.

## Why this mode works

Reference checkout `49e058f3869df010f512a516a1bbab540804ff89`: `cmd/nano-brain/main.go:473–488,499–552,551–629` constructs the provider while disabling the queue, watcher and harvester under `serve_only`; `internal/server/routes.go:69` wires the explicit embed endpoint; `internal/server/handlers/embed.go:16–117` bounds requests and drains pending chunks without a reset unless `force` is supplied. Installed build revision `42ecd9978cc61bdc61c83e49d06fdd5ae9707c6d` is not in that checkout; the scratch run verifies its endpoint against the current blob/link schema.

Scratch SQL tracing and `EXPLAIN ANALYZE` showed that default HNSW candidate selection could yield zero rows after workspace filtering; an exact scan found three. Connection-local `options=-c hnsw.iterative_scan=strict_order` restored three while retaining the HNSW index. The live database URL carries that option; PostgreSQL-wide settings were not changed.

## Rollback

Restore only the config to disable embedding/search again (existing vectors remain stored):

```sh
ROOT="$HOME/Library/Application Support/LinguaLive Memory"
cp -p "$ROOT/config.yml.bak-20261216-pre-embed" "$ROOT/config.yml" &&
  launchctl kickstart -k "gui/$(id -u)/dev.lingualive.memory"
```

If data recovery is needed, verify the archive hash above and restore to a **fresh** local pgvector PG16 container with an empty `lingualive_memory` database. Validate the recovered counts and fingerprints before any live cutover; do not restore over the running database.

```sh
docker exec -i "$RESTORE_CONTAINER" pg_restore --exit-on-error --single-transaction \
  -U lingualive --dbname=lingualive_memory \
  < "$ROOT/backups/lingualive_memory-pre-embed-20261216.dump"
```
