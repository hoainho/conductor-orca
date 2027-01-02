# OMP AI Office — Conductor rehearsal

This opt-in extension brings the revision-bound AI Office workflow candidate
into Conductor-Orca as a **rehearsal**, not a second live worker runtime. It
uses the existing Conductor picker on committed synthetic inputs. The current
Conductor policy deliberately rejects the standalone candidate's MiniMax
implementation route; MiniMax remains allowed only for chore. No live provider
credentials, profile, customer repository, OMP config or Orca process is used
or modified. The extension does not launch workers, install itself or open PRs.

## Boundaries

- The TypeScript controller is the imported, revision-bound artifact workflow:
  deterministic routing for a single eligible candidate, typed decisions for
  ambiguity (mocked here), explicit DAG dependencies, non-overlapping file
  ownership, revision-bound dispatch/receipt, bounded repair, independent review
  against the exact artifact digest, and durable immutable-generation journals.
- In this extension the only allowed workflow is a fixed synthetic JSON task.
  The Python fixture asks the existing `conductor_orca.picker.choose` function for
  implementation, review and verification selectors with synthetic capacity/quota
  evidence. It verifies MiniMax is refused for implementation and the reviewer
  and verifier have a different model vendor. The fixture adapter accepts only
  the exact expected selectors and cannot authorize a live task.
- Worker and review calls are deterministic local doubles. A separate test
  drives the controller through an actual disposable Git worktree, independent
  reviewer process, failed review, bounded repair and final re-verification. Its
  `prReady` means an artifact can be exported, not that any real PR exists.
- The native SDK loopback adapter is under `tests/`, never imported by the
  extension. It refuses non-loopback URLs before credential access and uses only
  the fixture key. It is not a provider route or proof of live entitlement.
- A failed or stale digest, permission loss, unknown result, or unsupported
  contract blocks acceptance. The existing Conductor `policy-check`, `pick`,
  `alias-guard` and `report-check` remain authoritative. This extension changes
  neither their contracts nor the existing project installer, and it cannot
  authorize merge, deployment, arbitrary commands, provider usage or real
  code edits.

## Reproduce from a checked-out toolkit

Requirements: Node 24, Python 3, Git; npm for locked TypeScript/OMP SDK
dependencies. No live profile required.

```sh
# At the repository root:
python3 -I -m unittest discover -s tests -t .
cd extensions/omp-ai-office
npm ci --ignore-scripts
npm run check
npm test
python3 -I -B scripts/conductor-fixture.py
```

Optional SDK loopback tests require Bun. They exercise OMP 19.9.1 against a
synthetic local response server (not real providers):

```sh
bun tests/native-smoke.mjs
bun tests/native-smoke.mjs --slices
bun tests/native-smoke.mjs --m3
```

The first two reach pending approval; the standalone MiniMax transport fixture
must reject an unsupported serialized effort before worker HTTP. It is separate
from, and does not override, Conductor's MiniMax-only-for-chore rule.

To rehearse the extension in an existing compatible OMP checkout, load the
entry point explicitly using OMP's extension option. Do not install it into a
global/shared profile. Run `/team-doctor`, then `/team-run --rehearsal` and
`/team-report`. `/team-run` without that argument is blocked. `/team-status` and
`/team-explain` expose only the current session's synthetic state; the extension
drops the report on session shutdown. Runtime state is in-memory for this
command; journal restart and fencing are covered separately by isolated tests.

## Next canary gate and rollback

There is deliberately no live dispatch adapter here. The real rollout would
need explicit profile enrollment and compatibility with native Orca worker
dispatch, actual served-model identity, existing policy/picker and versioned
worker-report acceptance, durable native attempt reconciliation, current quota
and billing evidence, and supervised failure/rollback tests. Existing conductor
work on quota continuation, routing and dispatch must not acquire a second
lifecycle authority. Do not claim production readiness from this rehearsal.

No installer or policy migration is included. Stop the explicitly loaded
extension by exiting that OMP session or starting without its entry point. This
does not affect other sessions, existing worker state, config, or tooling.
