# Preserved offline exercise runs (synthetic, no credentials, no paid provider)

Provenance: regenerated with the item 24 second send-back follow-up code (`ops/omp-pilot/exercise.py <scenario> --out
docs/examples/omp-pilot`) against real `omp` 19.1.0 and the loopback mock provider in `ops/omp-pilot/mock_provider.py`; the
runner exports the checked fixture directory to the producer itself. `*-SHA256SUMS.json` hash the files beside it.

These replace the earlier examples, whose guard policies had no per-child `write` arrays and whose reports carried
`complete: true` stream totals and a `usd_api_equivalent`; neither loads or means anything under the current guard/runner.

How to read a report (`evidence.accounting`):

- `stream` is what the producer's own `--mode json` stream attributes to a parent message or child result.
- `catalog_estimate_usd` is omp catalog price x those stream tokens: an estimate, not a bill and not a whole-tree actual.
- `whole_tree` comes from the fixture endpoint's own request log. `requests` is what the endpoint received,
  `unattributed_requests` is what the stream does not attribute (tool-less auxiliary requests), `aborted`/`duplicates` are named
  separately. The request log itself is not preserved here, only its sha256 (`endpoint_log_sha256`) and the summary.
- `complete: false` with `actual_usd: null` is the normal result of these fixtures: auxiliary requests exist that the stream
  never prices, so the reservation is charged at its reserved worst case.
- `excluded_scope` lists what is never inside the producer tree (the enclosing outer Orca actor, provider billing/quota).

Request counts differ between runs of the same scenario (auxiliary requests are timing dependent); the per-run endpoint log is
the authority, not a number written here.
