# Interleaved wall times in milliseconds

Lower is faster. Delta is candidate minus v9. Each measured sample starts a new process. These are synthetic comparisons, including validation and rejection cases. `gate-preview` still requires Python. The service row for `model-route` uses the temporary account build. See [method, environment and limits](README.md). Raw samples, nearest ranks and executable hashes are in this directory. The last two columns for each percentile are the candidate time and absolute change in milliseconds.

| Fixture | Pairs | v9 p50 | Candidate p50 | Δ ms | v9 p95 | Candidate p95 | Δ ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| Public pick | 201 | 114.21 | 64.69 | -49.52 | 136.28 | 80.04 | -56.24 |
| Public quota-alert stub | 201 | 66.05 | 24.05 | -42.00 | 80.39 | 31.40 | -48.99 |
| Public report-check | 201 | 36.04 | 5.46 | -30.57 | 38.29 | 6.20 | -32.09 |
| Public report-check with 32 Git paths | 31 | 342.89 | 53.64 | -289.25 | 354.56 | 59.09 | -295.46 |
| Public `install-claude-hooks trial --remove` | 31 | 44.73 | 14.96 | -29.77 | 59.96 | 25.57 | -34.39 |
| Public `observer-check --bot-root bad` | 31 | 61.51 | 5.49 | -56.02 | 64.23 | 6.46 | -57.77 |
| Public `session-report --ledger empty.jsonl --omp-sessions empty --claude-projects empty --as-of 2026-11-24T00:00:00Z` | 31 | 39.90 | 5.46 | -34.44 | 41.22 | 6.44 | -34.77 |
| Public `context-pack personal missing --task task.yaml` | 31 | 36.82 | 5.37 | -31.45 | 38.54 | 5.92 | -32.62 |
| Public `policy-check --json` | 31 | 38.13 | 5.61 | -32.52 | 41.97 | 6.63 | -35.34 |
| Public `observer-scan --seen absent --ledger absent --omp-sessions empty --claude-projects empty` | 31 | 60.12 | 5.43 | -54.69 | 62.25 | 6.48 | -55.76 |
| Public `new-profile trial --bot Example --root ./other` | 31 | 26.35 | 5.14 | -21.21 | 26.76 | 5.48 | -21.28 |
| Public `alias-guard absent trial` | 31 | 28.23 | 5.21 | -23.02 | 29.86 | 5.93 | -23.93 |
| Public `install-pre-push trial --profile example` | 31 | 36.67 | 12.96 | -23.71 | 38.10 | 13.35 | -24.75 |
| Public `ledger-append record.json` | 31 | 55.52 | 26.74 | -28.78 | 58.52 | 28.68 | -29.84 |
| Public `reserve-override list` | 31 | 54.10 | 5.33 | -48.77 | 57.26 | 6.20 | -51.05 |
| Public `ledger-span --ledger absent --results absent --state export.json --endpoint invalid` | 31 | 44.07 | 8.85 | -35.21 | 45.91 | 10.94 | -34.96 |
| Public `jev-ask --questions missing` | 31 | 39.41 | 5.37 | -34.04 | 40.92 | 6.22 | -34.71 |
| Installed `report-check --help` | 31 | 39.01 | 9.98 | -29.04 | 39.93 | 10.39 | -29.54 |
| Installed `report-check worker-report.json task-spec.yaml` | 31 | 45.05 | 10.06 | -35.00 | 48.44 | 11.16 | -37.28 |
| Installed `policy-check --json` | 31 | 45.56 | 10.41 | -35.15 | 47.47 | 11.09 | -36.38 |
| Installed `pick personal implement --json` | 31 | 83.45 | 21.25 | -62.21 | 88.45 | 23.02 | -65.43 |
| Installed `ledger-append ledger-record.json` | 31 | 54.73 | 21.69 | -33.04 | 58.02 | 23.00 | -35.03 |
| Installed `jev-ask --questions {}` | 31 | 66.01 | 17.00 | -49.01 | 69.12 | 17.78 | -51.33 |
| Installed `context-pack recall unit --task spec --item 42` | 31 | 90.00 | 24.98 | -65.02 | 94.86 | 26.04 | -68.83 |
| Rotation `alert-stub` | 31 | 65.25 | 24.12 | -41.12 | 68.00 | 26.77 | -41.22 |
| Rotation `alert-file` | 31 | 44.43 | 5.74 | -38.69 | 46.08 | 6.34 | -39.74 |
| Rotation `gate-preview` | 31 | 55.39 | 43.86 | -11.53 | 56.76 | 46.24 | -10.52 |
| Rotation `pick` | 31 | 105.77 | 60.53 | -45.24 | 108.25 | 61.67 | -46.57 |
| Rotation `report` | 31 | 36.41 | 5.83 | -30.59 | 38.47 | 6.71 | -31.77 |
| Rotation `report-wide` | 31 | 37.97 | 5.84 | -32.12 | 42.69 | 6.03 | -36.66 |
| Rotation `report-many` | 31 | 89.32 | 6.04 | -83.28 | 90.36 | 6.52 | -83.85 |
| Service `report-glue` | 31 | 30.64 | 5.74 | -24.90 | 31.41 | 6.88 | -24.52 |
| Service `observer-run` | 31 | 77.86 | 21.69 | -56.17 | 81.30 | 23.00 | -58.31 |
| Service `conductor-install` | 31 | 88.66 | 38.32 | -50.34 | 95.54 | 44.61 | -50.93 |
| Service `model-route` | 31 | 67.29 | 14.72 | -52.58 | 69.46 | 15.08 | -54.38 |
