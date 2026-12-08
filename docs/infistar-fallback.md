# Infistar: the last tier after native and Devin (item 237)

Scope set by the owner in `e5021`: no spending cap, use Infistar like Devin (about 200 CNY of credit a month; a plan
figure, **not a measured balance**), no broker and no billing subsystem. This replaces the brokered pilot designed on
`hoainho/infistar-design` (`86e8529`). Everything below was built and tested **offline**; nothing has been sent to
Infistar and no real key was read.

## Order and evidence

`native -> Devin (same model) -> Infistar (same model)`. Decided in `conductor_orca/quota.py`, only when neither native
nor Devin can run.

Infistar is chosen only if **all** of these hold:

| Condition | Otherwise |
| --- | --- |
| profile is `personal`, and its `providers_allowed` and `providers.json` list `infistar` for the role | wait (a request that names Infistar from another profile: exit 10) |
| this `omp usage` reading shows every Devin account at the weekly reserve (or `limitReached`) or over the 5h window | wait |
| that reading is complete and fresh: no Devin account without usage or missing, fetched within 15 minutes, no window past its reset | wait |
| family is `claude` or `gpt`, the model is in `config/infistar-models.json`, and the context fits both Devin and the mapped Infistar limit | wait; `needs_split` over the Infistar limit |
| not parked, and this task is not held | wait |

Not evidence: a daily pacing threshold, `--rate-limited` or `--model-error`, an auth refusal (`allowed: false` with no
quota number), a 5xx, a context too big for Devin.

A task that is on Infistar stays there until it ends (or waits). The next task starts on native again.

## Model map

`config/infistar-models.json` ships **empty**, so the tier parks. One entry per model that `GET /v1/models` returned:

```json
{"schema_version": 1, "models": {"gpt-6.2-sol": {"id": "gpt-6.2-sol", "context_tokens": 200000, "max_output_tokens": 8000}}}
```

(The numbers are an example, not Infistar's.) The id must spell the same model as the key (dots/dashes and a
`-YYYYMMDD` suffix aside), so an entry can never swap in another or a smaller model. An id with a `vendor/` prefix is
ignored; if Infistar only offers such ids, that needs a code change, not a map edit.

## Isolated OMP agent directory

Each attempt gets `~/.conductor/infistar/dispatch/<checkpoint>-<attempt>-<random>/agent` (0700) holding `models.yml`
(one provider `infistar`, `https://infistar.ai/v1`, one model), `config.yml` and `infistar-guard.ts`. `~/.omp` config,
credentials, `fallbackChains` and extensions are not used; the owner's `APPEND_SYSTEM.md` and `rules/` are linked
read-only, and Orca's status extension is loaded so Orca can see the turn. Reference copy:
`proposals/infistar/omp-agent/`.

Format source: the documentation bundled in **omp 19.4.7** (`omp read omp://<file>`): `models.md` (models.yml shape,
provider fields, `apiKey: "!command"`, probed thinking controls), `config-usage.md` and `environment-variables.md`
(`PI_CODING_AGENT_DIR`, ignored by named profiles, hence `OMP_PROFILE=`), `settings.md` (a `--config` overlay beats
project settings), `non-compaction-retry-policy.md` and `provider-streaming-internals.md` (retries).

Orca's `worker-start` takes no environment or command for the agent, so `bin/dispatch` runs `terminal create` with the
launch command, waits for `tui-idle`, then `worker-start --terminal`. Orca therefore does not confirm the model; the
ledger says `model_evidence: launch_command`.

## Errors: one request, then stop

Measured on omp 19.4.7 against a loopback fake: **a 429 or 500 is sent six times, and no setting changes that**
(`retry.enabled: false` does not reach the transport). Untyped custom providers also send extra "probe" completions.
In TUI mode (how an Orca worker runs) one prompt sent four completions by default (title twice, composer prediction);
the isolated config and `--no-title` bring that to one. So the attempt also loads a small in-process guard that forwards each completion once. After a 402, 429, 5xx, network error
or cut stream it writes `infistar-latch.json` and answers locally with 422.

| Latched | Effect | Cleared by |
| --- | --- | --- |
| 402, or an unreadable latch | **parked**: no task goes to Infistar | `bin/infistar-check release` |
| 429, 5xx, network, truncated | that task is **held** (its request may have been charged) | `bin/infistar-check release --task <id>` |

The guard is verified on 19.4.7 only. On another version `dispatch` parks, and `InstalledOmpTest` in
`tests/test_infistar.py` fails until it is re-verified and `OMP_VERSION` is updated.

## Ledger and OTel

The dispatch row carries `provider: infistar` and the selector. `bin/infistar-check settle [--dispatch <ctx>]` after the
worker ends appends `tokens`, `usage: reported|unknown`, `requests` and `flags`, and emits one `conductor.ledger` span.
If any answer lacks usage the total is `unknown`; that never blocks a later run. Settling is not automatic.

## Going live (owner)

1. Create a **new** key at Infistar. Do not reuse one that has appeared in a chat.
2. Store it in the login Keychain. `-w` last makes `security` prompt, so the key is not in the shell history:
   `security add-generic-password -U -s conductor-infistar -a api-key -w`
3. List the models, keeping the key off the command line:
   ```sh
   security find-generic-password -s conductor-infistar -a api-key -w |
     { IFS= read -r key; printf 'header = "Authorization: Bearer %s"\n' "$key"; } |
     curl -sS -K - https://infistar.ai/v1/models
   ```
4. Put the returned ids, with the limits Infistar states for them, in `config/infistar-models.json`.
5. In the policy directory add `"infistar"` to the `personal` profile's `providers_allowed`, and to `providers.json`:
   `"infistar": {"allowed_roles": ["implement", ...]}`. Run `bin/policy-check`.
6. `bin/infistar-check status` must print `"ready": true`.
7. One supervised smoke on a throw-away task with no private data: check that Orca accepts the OMP terminal in
   `worker-start`, that one answer arrives, the model it reports, and what Infistar billed. Then `settle`.

To turn the tier off: remove `overflow_pool` from `config/routing-rules.json`, or empty the model map.

## Limits

* **Not verified live:** the Infistar API (endpoints, ids, limits, error codes, usage fields, `reasoning_effort`), and
  Orca `worker-start --terminal` with an OMP terminal. The tests use a fake transport and a fake Orca.
* The worker runs as the same macOS user, so it could run the same `security` command and read the key. Without a
  broker (dropped in `e5021`) nothing prevents that; revoke the key at Infistar if in doubt.
* There is no spending limit in this toolkit. The wallet balance is whatever Infistar enforces.
* The guard covers requests OMP sends through `fetch` to the provider URL. A program the worker runs is not covered.
* A 200 answer that is complete but empty may still be retried by OMP.
* A hold follows the task id. The same work under a new task id is not held.
