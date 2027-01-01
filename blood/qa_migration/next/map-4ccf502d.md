# Original slots and independent evidence for 4ccf502d

All paths below are relative to the parent QA folder. After #, use the cases object and the exact remaining key, including slashes. A blank second receipt means the first one is sufficient. All six query parents stopped before recall in this frozen run. The query column reports the separate probes. On 61b118af all six missed. The revised column combines independent receipts. It does not override the original results.

| Slot | Frozen | Source | Explanation | Revised contract | Supplemental source | Query |
|---|---|---|---|---|---|---|
| queue/main/normal | fail | queue-4ccf502d.json#cases/main/normal | witness counted as vector | pass | history-final-4ccf502d.json#cases/main/normal | pending task HIT, unique outcome |
| queue/main/normal/verify_no_python | blocked | queue-4ccf502d.json#cases/main/normal (child absent) | unreached child, separately executed | pass | history-final-4ccf502d.json#cases/main/normal/no_python_verify_rc |  |
| queue/main/rules | fail | queue-4ccf502d.json#cases/main/rules | witness counted as vector | pass | history-final-4ccf502d.json#cases/main/rules | pending task HIT, unique outcome |
| queue/main/rules/verify_no_python | blocked | queue-4ccf502d.json#cases/main/rules (child absent) | unreached child, separately executed | pass | history-final-4ccf502d.json#cases/main/rules/no_python_verify_rc |  |
| queue/main/in_place | fail | queue-4ccf502d.json#cases/main/in_place | witness counted as vector | pass | history-final-4ccf502d.json#cases/main/in_place |  |
| queue/main/in_place/verify_no_python | blocked | queue-4ccf502d.json#cases/main/in_place (child absent) | unreached child, separately executed | pass | history-final-4ccf502d.json#cases/main/in_place/no_python_verify_rc |  |
| queue/main/rollback_conflicts | fail | queue-4ccf502d.json#cases/main/rollback_conflicts | premature status during refresh | pass | history-final-4ccf502d.json#cases/main/rollback_conflicts |  |
| queue/main/resume | fail | queue-4ccf502d.json#cases/main/resume | witness counted as vector | pass | history-final-4ccf502d.json#cases/main/resume |  |
| queue/main/reverse | fail | queue-4ccf502d.json#cases/main/reverse | retained source receipt | pass | history-final-4ccf502d.json#cases/main/reverse |  |
| queue/main/historical_id | fail | queue-4ccf502d.json#cases/main/historical_id | witness counted as vector | pass | history-final-4ccf502d.json#cases/main/historical_id |  |
| queue/main/historical_id/verify_no_python | blocked | queue-4ccf502d.json#cases/main/historical_id (child absent) | unreached child, separately executed | pass | history-final-4ccf502d.json#cases/main/historical_id/no_python_verify_rc |  |
| queue/main/conflicts | pass | queue-4ccf502d.json#cases/main/conflicts | original check passed | pass |  |  |
| queue/main/missing_service | pass | queue-4ccf502d.json#cases/main/missing_service | original check passed | pass |  |  |
| negative/main/missing_service | pass | negative-4ccf502d.json#cases/main/missing_service | original check passed | pass |  |  |
| negative/main/queue_required | pass | negative-4ccf502d.json#cases/main/queue_required | original check passed | pass |  |  |
| guide/main | fail | guide-4ccf502d.json#cases/main | witness counted as vector | pass | witness-guide-4ccf502d.json#cases/main/guide | project recovery MISS, no topic, old hit assertion fails |
| reinstall/main/legacy | fail | reinstall-4ccf502d.json#cases/main-legacy | witness counted as vector | pass | witness-guide-4ccf502d.json#cases/main/legacy |  |
| reinstall/main/fresh | fail | reinstall-4ccf502d.json#cases/main-fresh | witness counted as vector | pass | witness-guide-4ccf502d.json#cases/main/fresh |  |
| sources/main/moved | pass | sources-4ccf502d.json#cases/main-moved | original check passed | pass |  |  |
| sources/main/missing | pass | sources-4ccf502d.json#cases/main-missing | original check passed | pass |  |  |
| sources/main/tracked_edit | pass | sources-4ccf502d.json#cases/main-tracked_edit | original check passed | pass |  |  |
| sources/main/untracked_file | pass | sources-4ccf502d.json#cases/main-untracked_file | original check passed | pass |  |  |
| sources/main/broken_git | pass | sources-4ccf502d.json#cases/main-broken_git | original check passed | pass |  |  |
| sources/main/missing_launcher | pass | sources-4ccf502d.json#cases/main-missing_launcher | original check passed | pass |  |  |
| sources/main/different_clean_pin | pass | sources-4ccf502d.json#cases/main-different_clean_pin | original check passed | pass |  |  |
| sources/main/malformed_manifest | pass | sources-4ccf502d.json#cases/main-malformed_manifest | original check passed | pass |  |  |
| sources/main/incomplete_manifest | pass | sources-4ccf502d.json#cases/main-incomplete_manifest | original check passed | pass |  |  |
| queue/v9/normal | fail | queue-4ccf502d.json#cases/v9/normal | witness counted as vector | pass | history-final-4ccf502d.json#cases/v9/normal | pending task HIT, unique outcome |
| queue/v9/normal/verify_no_python | blocked | queue-4ccf502d.json#cases/v9/normal (child absent) | unreached child, separately executed | pass | history-final-4ccf502d.json#cases/v9/normal/no_python_verify_rc |  |
| queue/v9/rules | fail | queue-4ccf502d.json#cases/v9/rules | witness counted as vector | pass | history-final-4ccf502d.json#cases/v9/rules | pending task HIT, unique outcome |
| queue/v9/rules/verify_no_python | blocked | queue-4ccf502d.json#cases/v9/rules (child absent) | unreached child, separately executed | pass | history-final-4ccf502d.json#cases/v9/rules/no_python_verify_rc |  |
| queue/v9/in_place | fail | queue-4ccf502d.json#cases/v9/in_place | witness counted as vector | pass | history-final-4ccf502d.json#cases/v9/in_place |  |
| queue/v9/in_place/verify_no_python | blocked | queue-4ccf502d.json#cases/v9/in_place (child absent) | unreached child, separately executed | pass | history-final-4ccf502d.json#cases/v9/in_place/no_python_verify_rc |  |
| queue/v9/rollback_conflicts | fail | queue-4ccf502d.json#cases/v9/rollback_conflicts | premature status during refresh | pass | history-final-4ccf502d.json#cases/v9/rollback_conflicts |  |
| queue/v9/resume | fail | queue-4ccf502d.json#cases/v9/resume | witness counted as vector | pass | history-final-4ccf502d.json#cases/v9/resume |  |
| queue/v9/reverse | fail | queue-4ccf502d.json#cases/v9/reverse | retained source receipt | pass | history-final-4ccf502d.json#cases/v9/reverse |  |
| queue/v9/historical_id | fail | queue-4ccf502d.json#cases/v9/historical_id | witness counted as vector | pass | history-final-4ccf502d.json#cases/v9/historical_id |  |
| queue/v9/historical_id/verify_no_python | blocked | queue-4ccf502d.json#cases/v9/historical_id (child absent) | unreached child, separately executed | pass | history-final-4ccf502d.json#cases/v9/historical_id/no_python_verify_rc |  |
| queue/v9/conflicts | pass | queue-4ccf502d.json#cases/v9/conflicts | original check passed | pass |  |  |
| queue/v9/missing_service | pass | queue-4ccf502d.json#cases/v9/missing_service | original check passed | pass |  |  |
| negative/v9/missing_service | pass | negative-4ccf502d.json#cases/v9/missing_service | original check passed | pass |  |  |
| negative/v9/queue_required | pass | negative-4ccf502d.json#cases/v9/queue_required | original check passed | pass |  |  |
| guide/v9 | fail | guide-4ccf502d.json#cases/v9 | witness counted as vector | pass | witness-guide-4ccf502d.json#cases/v9/guide | project recovery MISS, no topic, old hit assertion fails |
| reinstall/v9/legacy | fail | reinstall-4ccf502d.json#cases/v9-legacy | witness counted as vector | pass | witness-guide-4ccf502d.json#cases/v9/legacy |  |
| reinstall/v9/fresh | fail | reinstall-4ccf502d.json#cases/v9-fresh | witness counted as vector | pass | witness-guide-4ccf502d.json#cases/v9/fresh |  |
| sources/v9/moved | pass | sources-4ccf502d.json#cases/v9-moved | original check passed | pass |  |  |
| sources/v9/missing | pass | sources-4ccf502d.json#cases/v9-missing | original check passed | pass |  |  |
| sources/v9/tracked_edit | pass | sources-4ccf502d.json#cases/v9-tracked_edit | original check passed | pass |  |  |
| sources/v9/untracked_file | pass | sources-4ccf502d.json#cases/v9-untracked_file | original check passed | pass |  |  |
| sources/v9/broken_git | pass | sources-4ccf502d.json#cases/v9-broken_git | original check passed | pass |  |  |
| sources/v9/missing_launcher | pass | sources-4ccf502d.json#cases/v9-missing_launcher | original check passed | pass |  |  |
| sources/v9/different_clean_pin | pass | sources-4ccf502d.json#cases/v9-different_clean_pin | original check passed | pass |  |  |
| sources/v9/malformed_manifest | pass | sources-4ccf502d.json#cases/v9-malformed_manifest | original check passed | pass |  |  |
| sources/v9/incomplete_manifest | pass | sources-4ccf502d.json#cases/v9-incomplete_manifest | original check passed | pass |  |  |
| public/original | pass | public-4ccf502d.json# | original check passed | pass |  |  |
| public/different_path | pass | public-4ccf502d.json#extra_controls/different_path | original check passed | pass |  |  |
| public/missing | pass | public-4ccf502d.json#extra_controls/missing | original check passed | pass |  |  |
| public/substituted_v9 | pass | public-4ccf502d.json#extra_controls/substituted_v9 | original check passed | pass |  |  |
