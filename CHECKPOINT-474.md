# Checkpoint: item 474, gate start check

Task `task_a5af7274ef64`, dispatch `ctx_440468af9d37`. Stopped on 2026-12-27 by the coordinator
(`msg_06901d2686fd`): BOSS requires this work to go through the dispatch gate, and this run was started outside it.
The task is **not finished**.

## State

- Branch `hoainho/gate-start-check-474`, HEAD `496f672f49a5c36d78fcb5d941df43f65695aee8` (same as the start).
- Files changed: none. No code, test or doc edit was made. This file is the only new file, and it is not committed.
- Pushed: nothing. The branch does not exist on `origin`, and there is no pull request.
- Running: nothing. My test run was interrupted.

## Done

Reading only: `conductor_orca/dispatch.py`, `tests/test_dispatch.py`, `tests/route_cli_fixture.py`, the README dispatch
section, `lane-started.py`, and read-only `orca orchestration worker-show` calls.

## Unfinished

Everything in the brief's "What to build", "Tests" and "Finish" sections.

## Test results

- Before: **no valid baseline**. `python3 -m unittest discover -s tests` (Python 3.12.0) was interrupted after about
  2 minutes, inside `tests/test_dispatch.py`. The visible progress had one skip and no `F` or `E`, but only the last 80
  lines were kept and the run never reached a summary. Partial output: `/tmp/gate474-before.txt`.
- After: not run, there is no change.

## Learned, not in the brief

1. **A failed check would write a false ledger row.** `_dispatch` wraps `_start` in `except (DispatchError, OSError)`.
   For the native plan and owner review lanes it then appends a `dispatch_refused` row with `outcome: failed` and reason
   `launch_unconfirmed`. A plain `DispatchError` from the new check would add that row after the good `pending` one,
   although the worker was started. The exact lane and handoff have no such wrapper.
2. **The 90-second limit may not keep the command inside 120 seconds.** It counts only the check. Before it, a terminal
   lane runs routing, quota, the OMP catalog and config calls (up to 15 s each), a `tui-idle` wait of up to 30 s, and
   `worker-start` itself. I did not measure a real total.
3. `_run` has no timeout, so one hanging `worker-show` would block past the limit.
4. `_orca_result` prints a failed reply to stderr. Polling through `_show` would repeat that on every failed poll.
5. `state` other than `ready` (`starting`, `outcome_unknown`) already exits 7 right after the ledger write, as does an
   unconfirmed launch model. Existing tests cover both exits.
6. Orca's app code also has `turnStart: "queued"` with `state: "ready"`, and `"unobserved"`. Deciding by
   `!= "observed"` covers both.
7. Real `worker-show --json --full`: this structured worker gave `live` / `working` / `in_progress`. The incident's
   dispatch `ctx_23ccebbbce31` now gives outcome `succeeded`, liveness `unverifiable`, activity `unknown`, so outcome has
   to be read first. An unknown dispatch gives `ok: false` and exit 1. A call took 0.13 to 0.20 s.
8. `worker.agentTerminalHandle` is `structworker_...` for structured workers. `orca terminal` verbs do not accept every
   worker handle, so the screen command only fits `term_...` handles. In the terminal lanes `_start` already has the
   handle from `with terminal as handle`.
9. Test fixtures: the fake `worker-start` receipts have no `turnStart`, so with the change every existing real-start test
   would begin to poll. Several of them assert the exact list of Orca calls, or that `worker-start` is the last call. The
   fake `worker-show` returns no `outcome` and no `activity`.
10. `child()` in `tests/route_cli_fixture.py` replaces `_run` and accepts only `cmd, spec, env`. The CLI tests run in a
    subprocess, so a fake clock has to be installed in that fixture; a patch in the test process does not reach it.
11. The repository has no `.github` folder, so I expect no CI checks on the pull request.

## Design I was about to write (a proposal, nothing is tested)

- `import time`, a constant `TURN_START_LIMIT = 90`, and a poll about every 5 s.
- A `DispatchError` subclass with code 7 for "start not confirmed". The `dispatch_refused` handler in `_dispatch` skips it.
- One read-only function called at the very end of `_start`, after the ledger write and the two existing exit-7 checks,
  when `receipt.get("turnStart") != "observed"`. The guards are already released there, dry runs have returned, and all
  lanes and handoff pass through it.
- It builds the command with `_local("orchestration", "worker-show", "--dispatch", id)`, gives each call a timeout, and
  leaves enough time for the last read, so a cut-off last read does not turn "not started" into "could not read".
- A missing `outcome` counts as unreadable. The message names the dispatch ID, what was last seen, the screen command,
  and that nobody may dispatch again, with separate wording for "not started" and "could not read".
- One stderr line before polling, so a command killed by its shell does not leave only a receipt that says `ready`.
- Fixtures: the default fake receipt returns `turnStart: "observed"`, which leaves existing assertions unchanged. New
  tests select `unsupported` or a missing field, and a sequence of `worker-show` replies.
- Docs: README lines 54 (exit codes), 56 and 63, and the exit-code epilog in `main()`.

## Next step

Start again through the dispatch gate from `496f672`. First run the full suite to the end, before any edit, and keep the
whole output. Then write the failing tests, then the change.
