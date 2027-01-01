# Migration scores on 9d712b80

* [frozen](frozen-9d712b80.json) recorded 30 passed, 20 failed, 8 blocked.
* [adjudicated](adjudicated-9d712b80.json) recorded 54 passed, 2 failed, 2 blocked.

Each key is under `cases` in both receipts. The right column describes the additional evidence and never changes a frozen score.

| Key | Frozen | Separate | Observation |
| --- | --- | --- | --- |
| queue/main/normal | fail | pass | 3 counted, 2 vectors + 1 witness |
| queue/main/normal/verify_no_python | blocked | pass | Parent stopped before Python denial, separate verify exit 0 |
| queue/main/rules | fail | pass | 3 counted, 2 vectors + 1 witness |
| queue/main/rules/verify_no_python | blocked | pass | Parent stopped before Python denial, separate verify exit 0 |
| queue/main/in_place | fail | fail | 4 counted, 3 vectors + 1 witness. Supplemental [Errno 2] No such file or directory: '$TMP/main-in_place/project with spaces/.conductor-orca/.blood- |
| queue/main/in_place/verify_no_python | blocked | blocked | Parent stopped before Python denial. Supplemental blocked |
| queue/main/rollback_conflicts | fail | pass | 3 counted, 2 vectors + 1 witness during refresh, status exit 2 |
| queue/main/resume | fail | pass | 3 counted, 2 vectors + 1 witness |
| queue/main/reverse | fail | pass | .blood-main-origin, rollback archive, .blood-sources, old executable confirmed |
| queue/main/historical_id | fail | pass | 2 counted, 1 vectors + 1 witness |
| queue/main/historical_id/verify_no_python | blocked | pass | Parent stopped before Python denial, separate verify exit 0 |
| queue/main/conflicts | pass | pass | As asserted |
| queue/main/missing_service | pass | pass | As asserted |
| negative/main/missing_service | pass | pass | As asserted |
| negative/main/queue_required | pass | pass | As asserted |
| guide/main | fail | pass | 3 counted, 2 vectors + 1 witness |
| reinstall/main/legacy | fail | pass | 3 counted, 2 vectors + 1 witness |
| reinstall/main/fresh | fail | pass | 2 counted, 1 vectors + 1 witness |
| sources/main/moved | pass | pass | As asserted |
| sources/main/missing | pass | pass | As asserted |
| sources/main/tracked_edit | pass | pass | As asserted |
| sources/main/untracked_file | pass | pass | As asserted |
| sources/main/broken_git | pass | pass | As asserted |
| sources/main/missing_launcher | pass | pass | As asserted |
| sources/main/different_clean_pin | pass | pass | As asserted |
| sources/main/malformed_manifest | pass | pass | As asserted |
| sources/main/incomplete_manifest | pass | pass | As asserted |
| queue/v9/normal | fail | pass | 3 counted, 2 vectors + 1 witness |
| queue/v9/normal/verify_no_python | blocked | pass | Parent stopped before Python denial, separate verify exit 0 |
| queue/v9/rules | fail | pass | 3 counted, 2 vectors + 1 witness |
| queue/v9/rules/verify_no_python | blocked | pass | Parent stopped before Python denial, separate verify exit 0 |
| queue/v9/in_place | fail | fail | 4 counted, 3 vectors + 1 witness. Supplemental [Errno 2] No such file or directory: '$TMP/v9-in_place/project with spaces/.conductor-orca/.blood-in |
| queue/v9/in_place/verify_no_python | blocked | blocked | Parent stopped before Python denial. Supplemental blocked |
| queue/v9/rollback_conflicts | fail | pass | 3 counted, 2 vectors + 1 witness during refresh, status exit 2 |
| queue/v9/resume | fail | pass | 3 counted, 2 vectors + 1 witness |
| queue/v9/reverse | fail | pass | rollback archive, .blood-sources, old executable confirmed |
| queue/v9/historical_id | fail | pass | 2 counted, 1 vectors + 1 witness |
| queue/v9/historical_id/verify_no_python | blocked | pass | Parent stopped before Python denial, separate verify exit 0 |
| queue/v9/conflicts | pass | pass | As asserted |
| queue/v9/missing_service | pass | pass | As asserted |
| negative/v9/missing_service | pass | pass | As asserted |
| negative/v9/queue_required | pass | pass | As asserted |
| guide/v9 | fail | pass | 3 counted, 2 vectors + 1 witness |
| reinstall/v9/legacy | fail | pass | 3 counted, 2 vectors + 1 witness |
| reinstall/v9/fresh | fail | pass | 2 counted, 1 vectors + 1 witness |
| sources/v9/moved | pass | pass | As asserted |
| sources/v9/missing | pass | pass | As asserted |
| sources/v9/tracked_edit | pass | pass | As asserted |
| sources/v9/untracked_file | pass | pass | As asserted |
| sources/v9/broken_git | pass | pass | As asserted |
| sources/v9/missing_launcher | pass | pass | As asserted |
| sources/v9/different_clean_pin | pass | pass | As asserted |
| sources/v9/malformed_manifest | pass | pass | As asserted |
| sources/v9/incomplete_manifest | pass | pass | As asserted |
| public/original | pass | pass | Genuine recorded PR 10, both commands refused without writes |
| public/different_path | pass | pass | Genuine recorded PR 10, both commands refused without writes |
| public/missing | pass | pass | Genuine recorded PR 10, both commands refused without writes |
| public/substituted_v9 | pass | pass | Genuine recorded PR 10, both commands refused without writes |

## Original hit requirement

| Key | Request | Frozen hit | Separate response | Hit under original requirement |
| --- | --- | --- | --- | --- |
| queue/main/normal | pending task | blocked | matched | pass |
| queue/main/rules | pending task | blocked | matched | pass |
| guide/main | project recovery | blocked | no_informative_match | fail |
| queue/v9/normal | pending task | blocked | matched | pass |
| queue/v9/rules | pending task | blocked | matched | pass |
| guide/v9 | project recovery | blocked | no_informative_match | fail |
