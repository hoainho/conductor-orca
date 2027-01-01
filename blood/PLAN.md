# Conductor migration and optional NanoBrain phase

Recorded 2027-01-01 before this round of timings. The original oracle is v9 at 39f3e3b432c0abaca352bc638798f39101717fdb. Keep its expected outputs and original assertions intact.

1. Complete standalone anomalyco/Blood parity for all 24 commands and all seven installed routes. Verify public behavior, permissions, errors, ordering, side effects and recovery on isolated fixtures with CPython denied. Keep hybrid paths identified. Require reviewed resolution of permission or interpreter conflicts before accepting parity.
2. **Approved after parity only.** Add an opt-in Blood adapter using verified documented NanoBrain APIs. Keep it off by default. Require explicit project workspace on every operation, reject wrong/missing scope with no global fallback and leave Conductor authoritative for state and permissions. Recall bounded relevant context with document provenance as untrusted evidence. Enqueue only explicitly approved summaries, decisions and short outcomes, with bounded queue, deadlines, idempotency keys, asynchronous completion, capped backoff and safe retry. Fail closed on unknown fields. Exclude credentials, source, transcripts, logs, tool output and attachments. Use only isolated local synthetic projects, never a live workspace or remote service.
3. Verify real cross-process persistence and recall, wrong-scope rejection, duplicate delivery, timeout, outage, restart and replay. Label mocks separately. Run v9, Blood and Blood plus NanoBrain on identical synthetic data and hardware in rotating order. Record input hashes, tool versions, raw samples and deltas. No claims about token savings without measurement.

## Scoring contract

Each row receives the highest qualifying integer from 1 to 5. Report raw numerators and denominators, scores, rationale and paths. Treat missing or inapplicable evidence as unverified. Only compute an equal-weight arithmetic mean when all five rows are measured. Never infer a perfect score from parity with an unmeasured baseline.

| Criterion | 5 | 4 | 3 | 2 | 1 |
|---|---|---|---|---|---|
| Workflow compatibility, fraction of frozen cases and required command/route checks passing | 100% | ≥99% | ≥95% | ≥90% | lower |
| Latency, worst ratio to v9 across startup and end-to-end p50 and p95 per required path | ≤0.8 | ≤1.0 | ≤1.10 | ≤1.25 | higher |
| Retrieval, mean F1 of unique expected project documents at five results per labeled query | ≥0.95 | ≥0.85 | ≥0.70 | ≥0.50 | lower |
| Recovery, fraction of interrupted write, outage, timeout, replay and duplicate cases recovering exactly | 100% | ≥95% | ≥85% | ≥70% | lower |
| Isolation, percentage of synthetic forbidden reads, writes and payloads rejected | 100% | ≥99% | ≥95% | ≥90% | lower |

Any observed data leak or unauthorized action scores 1 for isolation and blocks acceptance. Require end-to-end paired measurements including pick, alert, Git reports and installed runs. Use at least 31 measured iterations per case, 201 for pick, report medians and nearest-rank p95. Separately time enqueue overhead, completion through durable recall and timeout behavior. Missing async observations remain unverified. Preserve strict acceptance independently of stars.
