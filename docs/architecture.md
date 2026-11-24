# Conductor-Orca architecture

This repository turns the conductor playbook into small deterministic gates around Orca and omp. Models may propose work and evidence; versioned contracts and exit codes decide whether the work is dispatchable or acceptable. The toolkit reads the live policy, omp config, conductor state, Orca worker state and quota reports, but it never edits those sources of truth.

## Layers

| Layer | Source of truth | Code boundary | Failure mode |
|---|---|---|---|
| Policy | `policy/providers.json`, `aliases.json`, `profiles/*.json`, `playbook.md` | `policy-check`, `new-profile` | Fail closed before dispatch |
| Selection | omp `modelRoles` and `fallbackChains`, provider capabilities, live quota/capacity | `pick` | Exit 2 when no selector is permitted; exit 3 at capacity |
| Work contract | Task YAML and worker-report JSON | schemas plus `report-check` | Reject missing evidence, scope drift and weakened tests |
| Provenance | Policy commit, playbook version, model-role hash | `ledger-append` | Refuse an invalid or unstamped ledger line |
| Independent compliance | Explicit local Run inventory, operator-trusted exact scope/receipts, separate telemetry observations | `compliance-check` | Default nonzero on violation or unverified evidence; detection only, not runtime admission |
| Advisory intelligence | NanoBrain context, Jev questions, omp TTSR rules | existing context/Jev wrappers and `rules/ttsr` | Degrade explicitly; never override a deterministic gate |

Dependencies point inward: CLI wrappers parse input and collect observations, domain modules make deterministic decisions, and schemas define the boundary objects. Domain functions accept data as arguments so unit tests use fixtures rather than live services.

## Contracts

The original core contract version 1 consists of seven JSON Schemas in `schemas/`:

- `profile`: one company/bot boundary, its root, repositories, provider allowlist and required roles.
- `providers`: role definitions, provider capabilities, vendor-level independence and capacity limits.
- `aliases`: identity ownership. One email, SSH alias, remote prefix or account has at most one owner.
- `task-spec`: the bot-to-worker YAML contract: task, profile, repo, role, budget, files in scope, criteria, context pack and rules.
- `worker-report`: the worker-to-bot JSON contract: result, per-criterion evidence, changed files, test counts, risks and NanoBrain use.
- `ledger-line`: one settled-subtask record plus immutable policy/model provenance.
- `judge-log-line`: one Jev observation, including failures.

Every record carries `schema_version`. Contract readers reject versions they do not implement. `report-check` adds semantic checks that JSON Schema cannot express: every specified criterion appears once and is met; unit criteria show a non-zero red run and a zero green run; reported and actual Git changes stay within scope; no test is removed; and an optional read-only worktree inspection covers committed, staged, unstaged and untracked files for removed assertions, deleted tests or new skip/only markers.

Independent dispatch verification adds five contracts: version-1 `compliance-authority` and `compliance-evidence`, plus version-2 `compliance-telemetry`, `compliance-result`, and `compliance-discovery`. Inventory snapshots are version 2 with canonical exact Run confirmation. Output provenance distinguishes live collection from offline replay, which can never exit with production success. Exact trusted scope mapping is distinct from preflight proof; only stored effective Orca launch metadata proves harness independently of model/vendor. Explicit `--discover` enumerates visible local Run IDs with shared command/time limits, then reuses the per-Run checker; it claims neither remote nor ACL-hidden coverage. Receipt limitations, SLA lateness and the separate runtime admission security decision are specified in [`compliance.md`](compliance.md). No launch wrapper, automation, protected receipt producer or hard-enforcement control is installed.

## Model selection

`pick` builds candidates from the requested omp role, its selector chain and configured fallbacks. It then applies, in order:

1. profile provider allowlist and provider role capability;
2. the hard rule that MiniMax serves only `chore`;
3. independence from the required, recognized actual implementer model in `--against` by model vendor, not access provider;
4. non-expired conductor provider blocks;
5. total and per-provider capacity across live Orca workers plus conductor runs;
6. positive quota evidence, ranked by remaining fraction and then sooner reset.

The vendor mapping is deliberately separate from the access provider. Claude models are Anthropic, GPT models are OpenAI (including `devin/gpt-6-2-sol`), Grok is xAI, SWE models are Cognition, and MiniMax is MiniMax. Unknown model families remain isolated under an `unknown:<provider>` vendor until policy adds an explicit mapping.

## Extension points

Provider extension:

- Add a provider and `allowed_roles` in `providers.json`.
- Add model-family-to-vendor data under `vendors` when the built-in families do not cover it.
- Add a quota fixture and selection tests. A new access provider is not an independence boundary by itself.

Harness extension:

- Produce the versioned task spec and worker report at the boundary of any worker harness.
- Keep harness-specific execution outside the core checker. Translate its result to criterion evidence, then pass the common report gate.
- Add integration or visual evidence as contract fields in a new schema version when it becomes mandatory.

Profile extension:

- Run `new-profile` without `--apply`, review the proposed profile, null identity and commands, then apply only with owner intent.
- A new profile remains `needs_owner` with no providers or identity until those values are explicitly assigned.
- Keep its workspace root, Git identity/aliases, NanoBrain workspace and telemetry project separate from every other profile. Customer profiles record references and metrics, not customer content; a failed profile must not block another profile.

Check extension:

- A deterministic check consumes a versioned record and emits structured findings with stable `code` values.
- Checks must be fixture-testable, read-only against external sources, and fail closed when required evidence is unavailable.
- New mandatory checks join `report-check` in a new contract version; advisory checks may ship independently if they cannot change acceptance.

Jev question catalog as data:

- Store stable question IDs, question type, criteria/instructions, permitted decision, confidence threshold and catalog version as data rather than Python branches.
- Catalog changes are evaluated like prompt changes: old and new catalogs run on the same labeled examples, and the judge log records the catalog/question IDs.
- Jev may classify or parse; it never decides acceptance, merge, high risk or provider policy.

TTSR rules:

- Add one Markdown rule under `rules/ttsr/` with a cheap regex condition, narrow scope, typed question and actionable feedback.
- Validate both the regex prefilter and the Jev question with fixtures. A TTSR warning is an early signal, not a substitute for `alias-guard`, `policy-check` or `report-check`.

## Change process

1. Write labeled fixtures for the new policy, selector, question or rule and capture the current result.
2. Run an A/B evaluation on the same cases. Record false accepts, false rejects, latency and cost; deterministic regressions block the change.
3. Commit the contract and implementation together on a feature branch. A schema-breaking or semantic change increments the affected schema version.
4. Canary on Nick (`personal`) only. Keep other company profiles on the previous behavior until the canary has representative successful and rejected cases.
5. Inspect gate output and ledger provenance, then roll out profile by profile. Roll back the code and contract together if the canary regresses.

High-risk changes—identity ownership, provider data boundaries, acceptance semantics, destructive behavior or credential handling—still require owner approval even when an A/B evaluation passes.

## Versioning and provenance

Schema versions are integers. Adding optional descriptive data is backward compatible within a version; adding a required field, changing an enum/exit-code meaning, or changing acceptance semantics requires a new schema version and an explicit migration. Readers support only declared versions and never silently coerce an unknown version.

Every appended ledger line records the policy repository commit, the version parsed from the playbook heading and a SHA-256 hash of canonicalized omp `modelRoles`. Those values make a later decision reproducible even if policy and configuration evolve.

## Measurement and broader roadmap

The ledger and judge log are inputs to downstream quality analysis, not merely audit trails. The operating dashboard should derive first-round review acceptance, average send-back rounds, test-weakening catches, first-push CI success, delivery p50/p90 by lane, owner interventions, cost/quota by role/model/profile, infrastructure failure rate and Jev agreement with the eventual deterministic outcome. GitHub/item linkage should track escaped defects or reverts for 14 days after merge; each escaped defect becomes a labeled eval case. Traces should compare discovery tokens with and without a NanoBrain context pack.

The core implemented here stops at contracts and deterministic gates. The broader operational roadmap keeps worker cost/time and retry counts bounded, preserves task IDs for replay, uses omp resume and Orca fencing, and runs a daily precheck for NanoBrain, telemetry/Phoenix, the collector, Jev and omp usage. Those capabilities must be added only with their own fixtures and gates; they are not implied by the current CLIs.

The current live policy predates these version-1 records. The proposed, unapplied migration is:

- add `"schema_version": 1` to `providers.json`, `aliases.json` and every profile;
- change `review_vs_implement` and `verify_vs_implement` from `different_provider` to `different_vendor`;
- update the playbook's reviewer wording from provider independence to model-vendor independence;
- optionally declare each active profile's `roles_needed` explicitly (absence currently means every policy role).

`policy-check` intentionally reports these differences until the policy owner commits that migration. This repository does not edit the live policy.
