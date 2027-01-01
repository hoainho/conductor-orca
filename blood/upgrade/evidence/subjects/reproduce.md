# Held query filter

Freeze the development source at f58a969eed66b2eb1bf3eaeb0593877a49ee8922. Use the build recipe in ../review/reproduce.md with that revision in place of c3d0f20e and a new private temporary directory. Keep the c3d0f20e baseline separately. Confirm package hashes against build.json. Use only isolated installations and the binary-only Postgres prefix listed in the previous report. No live account or service is needed.

```sh
python3 -IB blood/upgrade/relevance.py "$B" "$R4" --baseline
python3 -IB blood/upgrade/relevance.py "$B" "$R"
python3 -IB blood/upgrade/ambiguity.py "$B" "$R"
python3 -IB blood/upgrade/pack_checks.py "$N" "$R"
python3 -IB blood/upgrade/recall_cost.py "$N" "$R" "$B"
```

R4 denotes the previous release. R denotes the held build. N denotes a synthetic local instance of the matching provider. B denotes the private binary-only PostgreSQL prefix. The appendix in the later follow-up includes the same input-only public cases with both insertion orders and restart. The initial public comparison in this directory used the forward order only. The 24-case English topic stress group was exploratory. Its relevance labels were set before the paired comparison, after initial exploration. No blind inputs were used. The held filter discarded correct paraphrases. Do not promote or score it from the development set alone.
