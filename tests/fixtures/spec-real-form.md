# Item 24: retire the per-provider count cap on the parent-only lane

You are the `@implement` worker. Work in this worktree only and report to the coordinator when done.

## Scope
- Files: `conductor_orca/picker.py`, `tests/test_pick.py`
- Do not touch the live policy checkout.

## Acceptance
1. A third same-provider worker is admitted while the host total is below 8.
2. Show the failing test output first, then the passing output.

## Budget
Budget: 35 minutes / $5 API-equivalent. This is a declared bound, not a runtime cutoff.
