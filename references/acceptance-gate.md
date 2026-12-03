# Acceptance gate (one bar, all lanes)

A task is accepted only when **both** hold:

1. **Tests with evidence.** The test command and its output are stored with the task.
   Pick the level by what changed: unit tests for logic; integration when several modules
   or an API are touched; end-to-end when a user flow changes. A claim without output is not evidence.
2. **Independent review.** A different provider than the implementer reviews the diff against
   each acceptance criterion and returns: criterion, verdict (met / not met / unverified),
   evidence (file:line or command output). "LGTM" alone does not count.

Deterministic results (exit codes, test output) override any model summary, Jev included.

Any `flags` in the worker's `result.json` (`assertions_removed`, `skip_or_only_added`,
`test_file_deleted`, `source_checkout_changed`, `readonly_violation`) must be explained in the
review before acceptance. Weakening a test is high-risk: revert it or ask the user.

High-risk items additionally need the user's explicit approval before any action
(see `policy.json: high_risk`).
