# Design: Infistar as the third fallback tier (item 237)

Status: **design only**. No code, no live config, no network call and no real key were used to write this.
Base: `hoainho/conductor-v9` @ `d5e163a`. Nothing here is applied until the rollout in section 12 is approved.

Order after this design: **Native → Devin (same model) → Infistar (same model)**. Infistar is paid credit, so it is
the only tier with a money guard, and it is the only tier limited to one profile.

## 1. What was read, and what is not known

| Source | What it settled |
| --- | --- |
| `conductor_orca/quota.py` (`_route`, `_cand_status`, `_acc_hard`, `_complete`, `_rotation_due`) | how "Devin cannot serve" is represented today: `known`, `hard`, `trigger` |
| `conductor_orca/routing.py` (`candidates`, `context_limit`, `family_of`) | one candidate builder shared by gate, table and `model-route`; lanes `native`, `devin` |
| `conductor_orca/dispatch.py` (`_harness`, `_require_provider`, `_quota`, `_handoff`, `_approved_route`) | the provider allowlist, the "target must be the same model on Devin" checks, exit codes |
| `conductor_orca/model_route.py`, `route_decision.py` | owner receipts bind a selector; `SELECTOR_PATTERN` |
| `config/routing-rules.json`, `README.md`, `proposals/omp-config-2026-12.md`, playbook v9 | pools, reserve 15%, 5h trigger 85%, Devin 272K, chains, v9 handoff |
| `docs/observability.md` | Collector allowlist; Orca `worker-start` takes no per-launch env or command override |
| OMP 19.4.7 bundled docs, read with `omp read omp://<file>` | see below |
| `~/.omp/agent/models.yml` (structure only, values redacted) | a working custom provider in the same shape (`baseUrl`, `api`, `apiKey: "!…"`, `compat`, `models[]`) |
| `omp config list --json` (read-only) | `session.maxCost`, `retry.modelFallback`, `retry.fallbackOn`, `disabledProviders` exist; live chain keys are `anthropic/*` models, `openai-codex/*` models, MiniMax and `devin/*`; every target is `devin` |

OMP facts used, with the bundled doc they come from:

- `omp://models.md`, "Config file location": custom providers live in `<agent dir>/models.yml`
  (`~/.omp/agent/models.yml`; `PI_CODING_AGENT_DIR` moves the agent dir).
- `omp://models.md`, "Provider-level fields" and "Validation rules": a full custom provider needs `baseUrl`, `apiKey`
  (unless `auth: none|oauth`) and `api`; each model needs `id`, and may set `contextWindow`, `maxTokens`, `cost`,
  `thinking`, `compat`.
- `omp://models.md`, "Allowed provider/model `api` values": `openai-completions`, `openai-responses`,
  `anthropic-messages`, and others. Custom `anthropic-messages` models use OAuth-style shaping unless `auth: apiKey`.
- `omp://models.md`, "Auth and API key resolution order": an `apiKey` value is first read as an environment variable
  name and, **if that variable is unset, the literal string is sent as the bearer token**.
- `omp://models.md`, "Command-resolved secrets": an `apiKey` starting with `!` is a command; a failing command or
  empty output resolves to **no value** (no literal fallback). Output is cached for the process lifetime.
- `omp://models.md`, "Compatibility and routing fields": `thinking: {mode, efforts, defaultLevel, effortMap}` and
  `compat.reasoningEffortMap` map OMP effort levels to provider strings.
- `omp://models.md`, "Runtime model resolution": an exact `provider/modelId` selector never runs a similarly named
  sibling; a miss fails with `Model "…" not found`.
- `omp://models.md`, "Usage costs": an explicit model `cost` is a flat price; generic discovery keeps prices at zero.
- `omp://non-compaction-retry-policy.md`: `retry.fallbackChains` are walked on provider errors and when the active
  model has no usable credential; `retry.modelFallback: false` stops model switching.
- `omp://cli-reference.md`: `--max-cost` / `session.maxCost` stops sending requests at a spend, a request in flight
  can pass it, print mode exits 3.
- `omp://config-usage.md`, "Layers": project settings (`<cwd>/.omp/config.yml`) sit above global settings and below
  `--config` overlays.
- `omp://environment-variables.md`: keys from `.env` files become part of the process environment (`OTEL_*` excepted).
- `omp://settings.md`: `disabledProviders` removes a provider before any credential check; arrays replace, not merge.

**Not known, and not guessed.** Nothing about Infistar's API was verified: which model ids it serves, their context
windows, whether it has an Anthropic-style endpoint, how reasoning effort is sent, how it bills, whether a key can
carry a hard limit, and whether it has a balance endpoint. The only given is the base URL `https://infistar.ai/v1`.
Every such value in this design is a named placeholder that the owner or the offline/live verification fills in
(section 13). A model without verified values is simply not a candidate.

## 2. Decision summary

1. Infistar is a third **lane** in `routing.candidates`, after `devin`, for the same model key only.
2. `quota-gate` returns an Infistar target only when it is given `--infistar-profile personal` by `bin/dispatch`,
   Devin is **proven** unable to serve by a hard limit, and a credit check passes. Everything else parks.
3. Infistar is a separate OMP provider `infistar` in `models.yml`. It appears in no `retry.fallbackChains` key or
   target, and `bin/policy-check` fails if it ever does.
4. The key lives in the macOS Keychain. OMP gets it from a command-resolved `apiKey` helper that answers only while
   a dispatch lease exists. It is never an environment variable.
5. Money is guarded in three layers: a provider-side hard limit (the only real guarantee), a local budget with
   reservations, and an in-run soft stop (`session.maxCost`).
6. Model family and vendor come from the model key, never from the provider name, so Infistar adds no independence.

## 3. Requirement 1: when Infistar may be chosen

### 3.1 Rule

For a request (role, model key `K`, context `C`, level `L`):

```
native can serve            -> native                       (unchanged)
else Devin can serve        -> Devin, same model            (unchanged)
else Devin state is UNKNOWN -> wait (checkpoint)            (unchanged; never Infistar)
else Devin is PROVEN OUT    -> Infistar, same model, if every gate in 3.3 passes; otherwise wait
```

Virtual-day rotation runs first, exactly as today. Infistar is not in `_rotation_due`, not in
`pacing.exhaustion_pools`, and never changes `exhaustion_mode`. So a soft daily threshold never reaches Infistar:
it rotates the virtual day or waits.

### 3.2 "Proven out" (the only triggers)

Devin is proven out for `K` when **all** of these hold in the reading of this gate run:

- the `devin` pool is present and `_complete("devin", …)` is true: no account the state knows is missing, and the
  credentials are not ambiguous;
- every Devin account is hard by `_acc_hard`: `weekly_reserve` (left under the effective reserve, or 0) or
  `window_5h` (5h window at or over 85%);
- or the task is currently running on Devin and `dispatch handoff --rate-limited` reports a 429 / usage limit from
  Devin, **and** the Devin pool is present and complete in the reading.

A 429 with missing or incomplete Devin telemetry is `wait`. A 429 that the telemetry contradicts (an account with
weekly quota and a free 5h window) is treated as transient: `wait` for one retry window first; a second
`--rate-limited` for the same task within the hour counts. This keeps one flaky 429 from spending money
(open question Q9).

### 3.3 Never a trigger

| Situation | Today's representation | Result |
| --- | --- | --- |
| Devin missing from `omp usage`, or an account missing, or ambiguous credentials | `known: False` / `_complete` false | `wait`, flag `devin_state_unknown` |
| `omp usage` unavailable | `UsageError`, exit 3 | exit 3 (unchanged) |
| Auth error, 401/403, expired login on Devin | not a quota signal | `wait`; never `--rate-limited` |
| 5xx, timeout, network error | not a quota signal | `wait` |
| Profile or policy does not allow Devin, or the role is not allowed | `_require_provider` | refused as today (exit 2 / 10) |
| Task context over Devin's 272K | `context_over_devin_limit` | stay native, `wait` or `needs_split` (unchanged). A context limit is not quota exhaustion |
| Devin over its **daily** threshold only | `trigger: daily_threshold`, `hard: False` | rotate or `wait` (unchanged) |
| Native usable | `nat_ok` | native |

The new decision fields make the reason auditable: `reason` is `devin_weekly_reserve`, `devin_window_5h` or
`devin_rate_limit_429`, and `detail.infistar` carries
`{considered, eligible, blocked_by:[…], devin_evidence:{complete, accounts:[{label,left,window_5h_used,hard}]}}`.

### 3.4 Mid-task behaviour

- On Devin, mid-task, Devin proven out: `handoff` to Infistar (today this is `wait`). The task never returns to
  native mid-task; this existing rule is kept (open question Q10 about its cost).
- On Infistar, mid-task: `continue` while the lease and budget hold; otherwise `wait` (checkpoint). Never back to
  Devin or native mid-task.
- At the next task boundary the whole order is evaluated again from native (requirement 7).

## 4. Requirement 2: the `infistar` provider, exact model and effort

### 4.1 `models.yml` (owner applies; this block is the whole example, no file ships a key)

```yaml
providers:
  infistar:
    baseUrl: https://infistar.ai/v1
    api: openai-completions            # per model below if Infistar has an Anthropic-style endpoint (Q2)
    auth: apiKey
    authHeader: true
    apiKey: "!/Users/<owner>/.conductor/bin/infistar-key"   # command-resolved; no env var, no literal
    models:
      - id: <EXACT_UPSTREAM_ID>        # verified, never guessed
        name: <display name> (Infistar)
        contextWindow: <VERIFIED_TOKENS>
        maxTokens: <VERIFIED_TOKENS>
        cost: { input: <USD_PER_1M>, output: <USD_PER_1M>, cacheRead: <…>, cacheWrite: <…> }
        thinking: { mode: effort, efforts: [<verified levels, lowest first>] }
        compat: { reasoningEffortMap: { <omp level>: <upstream string> } }
```

No `discovery` block: discovered rows would add models nobody verified, and discovery keeps prices at zero, which
would blind `session.maxCost`. Only hand-listed, verified models exist under `infistar`.

### 4.2 Routing table (`config/routing-rules.json`)

```json
"pools": { "infistar": { "families": ["claude", "gpt"], "harness": "omp", "context_limit": 0, "paid": true } },
"infistar": { "profiles_allowed": ["personal"], "roles_allowed": ["plan","implement","debug","research","mechanical"],
              "evidence_max_age_s": 900, "run_cap_usd": null, "total_cap_usd": null },
"models": { "gpt-6.2-sol": { "...": "...", "infistar": {
    "selector": "infistar/<EXACT_UPSTREAM_ID>", "context": 0, "levels": ["high"],
    "verified": { "date": null, "by": null, "how": null } } } }
```

`context_limit: 0`, `context: 0`, empty `levels`, a null cap or a null `verified.date` all mean "not a candidate".
The default state of the feature is off.

### 4.3 Exact-model rules (enforced in `routing.candidates`)

A model key gets an Infistar candidate only if:

- the key has an `infistar` entry with a verified date, and its upstream id is the **same model** as the route
  (`K` itself; the `alternates` list is never used on this lane, so no M3.1-style step and no smaller sibling);
- the route's level `L` is in `levels` (a level Infistar cannot run is a mismatch, not a reason to lower it);
- `C <= min(infistar model context, pools.infistar.context_limit)`;
- the family is `claude` or `gpt`. MiniMax and the chore chain never reach Infistar (`chore_chain` is unchanged).

If any of these fails the candidate does not exist, and the gate gives `wait`, or `needs_split` when no lane holds
the context. Nothing is substituted. Flags: `infistar_model_not_offered`, `infistar_level_not_offered`,
`context_over_infistar_limit`.

Runtime check: the response model id recorded in the OMP transcript (`gen_ai.response.model`) must equal the mapped
upstream id. A different id sets ledger flag `infistar_model_mismatch`, the task parks at its checkpoint, and the
model key is disabled (`verified.date` cleared) until the owner re-verifies. This detects a gateway that answers with
another model only when the gateway reports it honestly; a silent substitution cannot be detected from metadata
(residual risk, section 14).

### 4.4 Selector shape

`route_decision.SELECTOR_PATTERN` is `[a-z0-9-]+/[A-Za-z0-9._-]+:[a-z0-9-]+`. If an Infistar id contains `/` or `:`
it does not fit and `common.model_of` would split it wrongly. The id must be used exactly as Infistar names it
(`models.yml` has no alias field for `id`), so the implementation must extend selector parsing for provider
`infistar` and test it, rather than rename the model (Q3).

## 5. Requirement 3: not in OMP fallback chains; only the gate selects it

- `retry.fallbackChains` gets **no** `infistar/…` key and no `infistar` target. New `bin/policy-check` rule
  `infistar_fallback`: error if any chain key (exact or glob, including `*`) can match provider `infistar`, or any
  target names it. `proposals/omp_config_merge.py` gets the same refusal.
- The only code that can produce an `infistar/…` selector is `routing.candidates` → `quota.decide` →
  `dispatch._quota`. `dispatch` then checks that the target equals `rules.models[K].infistar.selector` plus the
  requested level and that `family_of(target) == family`.
- `model-route`, Jev, `task.json`, `bin/pick` and owner receipts cannot name it: `_approved_route` keeps accepting
  only the native or Devin selector of a table model, so an `infistar/…` receipt is refused (exit 9). A receipt for
  model `K` may still be moved by quota to the same model on Devin or Infistar, like today's Devin rule.
- `quota-gate` run by hand never returns Infistar: the lane is added only with `--infistar-profile`, which
  `dispatch` passes after its own profile check.
- The selector is pinned for the task: the ledger row stores `selected`, the lease stores it too, and the worker is
  started with `--agent omp --model infistar/<id>:<level> --effort <level>`.
- A worker that tries `infistar` outside a dispatch gets no credential: the key helper finds no lease and prints
  nothing (section 9). As an extra lock, global `disabledProviders` can list `infistar` and the per-dispatch project
  config can re-enable it; this needs an offline check of array replacement before it is relied on (T-42).
- While a worker runs on Infistar, OMP must not switch model on its own. No chain matches `infistar/*`, and the
  per-dispatch project config sets `retry.modelFallback: false`.

## 6. Requirement 4: credit and cost guard

### 6.1 Three layers

| Layer | What it guarantees | Limit |
| --- | --- | --- |
| A. Provider-side hard limit | No charge past the cap, whatever local code does | Exists only if Infistar offers it: prepaid balance with auto top-up off, or a key with its own quota (Q1, Q4) |
| B. Local budget with reservations (`conductor_orca/credit.py`, new) | The gate never starts a run the approved cap cannot cover | Depends on correct prices and on settle running |
| C. In-run soft stop (`session.maxCost`) | OMP stops sending requests at the run cap | Estimate based; one request in flight can pass it |

**Without layer A the feature stays off.** If Infistar is postpaid, or can go into overage, and offers no hard
limit, the gate refuses with `infistar_no_hard_cap`: layers B and C are estimates and cannot promise "no charge
beyond the cap".

### 6.2 Source of truth

Owner-owned file outside every repo: `~/.conductor/infistar-credit.json`, mode 0600, directory 0700, owned by the
user, one hard link (the same checks `dispatch._handoff_hook_flags` applies to the hook flags file).

```json
{ "schema": 1, "credit_type": "prepaid", "auto_topup": false, "hard_cap_source": "prepaid_balance",
  "currency": "USD", "total_cap": 0.0, "run_cap": 0.0,
  "balance": {"value": 0.0, "observed_at": "…", "source": "api|owner_attested"},
  "owner_ref": "<Orca item event id of the owner's approval>", "expires_at": "…" }
```

- `total_cap`, `run_cap`, `credit_type`, `auto_topup`, `hard_cap_source` and `owner_ref` are set by the owner only.
  The toolkit never writes them. `owner_ref` is checked the way `route_decision._owner_comment` checks an owner
  comment on the item.
- `balance` comes from Infistar's balance endpoint if one exists (`source: api`, refreshed by a new
  `bin/infistar-credit refresh`, the only command that calls it), otherwise from an owner attestation
  (`source: owner_attested`) that goes stale after `evidence_max_age_s`.
- Spend is the local sum in `~/.conductor/infistar-spend.jsonl` (append-only, 0600, same lock pattern as
  `quota-pacing.json`), reconciled against balance deltas when the API source exists.

### 6.3 Gate rule (pure function, tested offline)

```
available = min(total_cap - spent - open_reservations, balance.value - open_reservations)
need      = run_cap + overrun_margin(K)      # margin = one worst request: context*input price + maxTokens*output price
eligible  iff evidence is present, well-formed, not stale, not expired, credit_type/hard cap accepted,
              prices for K are set, and available >= need
```

| Condition | Result | Flag |
| --- | --- | --- |
| file missing, unreadable, wrong mode/owner, bad schema | `wait` | `infistar_credit_evidence_missing` |
| balance older than `evidence_max_age_s`, or `expires_at` passed | `wait` | `infistar_credit_evidence_stale` |
| no cap, cap 0, or no `owner_ref` | `wait` | `infistar_cap_missing` |
| postpaid / auto top-up on / no hard cap source | `wait` | `infistar_no_hard_cap` |
| balance 0 or below `need` | `wait` | `infistar_credit_exhausted` |
| `total_cap - spent - reservations < need` | `wait` | `infistar_cap_reached` |
| price for `K` missing in the table or `models.yml` | `wait` | `infistar_price_missing` |

All of these are `wait` (dispatch exit 5), never `exhausted` and never a silent fall-through. The bot parks the
task and the reason names what the owner must fix. One notice per reason and period goes to Nho, with the same
idempotent outbox as rotation notices.

### 6.4 Reservation, lease and settle

1. `dispatch` (under the credit lock) reserves `need` and writes a lease
   `~/.conductor/infistar-leases/<dispatch-checkpoint-id>.json` (0600):
   `{task, lineage, selector, worktree_path, reserved, run_cap, created, expires}`.
2. It writes the per-dispatch project config (`session.maxCost: <run_cap>`, `retry.modelFallback: false`) and starts
   the worker. Orca `worker-start` takes no per-launch env or flags (`docs/observability.md`), so the project layer
   `<worktree>/.omp/config.yml` is the only per-launch channel. If the worktree already has that file with other
   content, dispatch refuses (`infistar_project_config_conflict`, exit 2) instead of merging or overwriting.
3. At worker_done, handoff, stop or lease expiry, new `bin/infistar-settle --dispatch D` reads usage metadata from
   that run's OMP transcript (the reader `observer.usage_summary` already has), prices it, appends the spend row,
   emits the span, removes the lease and the project config, and frees the unused reservation.
4. If settle cannot read usage, the whole reservation counts as spent until a fresh `api` balance proves otherwise.
   Missing usage is unknown, not zero (same rule as `observer-run`).
5. A lease older than its expiry with a live worker: the gate answers `wait` at the next check and the bot stops the
   worker at its checkpoint.

### 6.5 Recording

- Ledger `update`/`run` row: `provider: "infistar"`, `model_requested`, `model_actual`, `tokens`, and a new optional
  object `spend: {currency, estimated, reported, source, run_cap, reservation, credit_ref}`
  (`schemas/ledger-line.schema.json` gains the field; additive).
- OTel: `gen_ai.provider.name=infistar`, `gen_ai.request.model`, `gen_ai.response.model`, token counts and
  `omp.gen_ai.cost.estimated_usd` already pass the Collector allowlist. One new number, `conductor.spend_usd`, is
  added to the generated field table (`ops/observability/render_collector_config.py`) for the settle span.
  `conductor.cost_api_equiv_usd` keeps meaning "API-equivalent cost of subscription usage" and is not reused.
- No balance, cap, key, account email or URL goes into a span.

## 7. Requirement 5: personal profile only

Two independent locks, either of which is enough to refuse:

1. Policy: only `profiles/personal.json` lists `infistar` in `providers_allowed`, and `providers.json` gains
   `infistar` with `allowed_roles` = the writer roles in 4.2. New `policy-check` rule `infistar_profile`: error if
   any other profile lists it.
2. Code: `rules.infistar.profiles_allowed` is compared with the profile name **and** `profile["company"]`, before
   quota is asked. The repo must be in that profile (`require_profile_repo`, existing) and the resolved worktree
   path must be under the profile's root (`~/Document/Personal`, playbook v9 §8).

Behaviour:

- A company profile (playpark, smartosc, pixelforge, studio, any PoC profile) with native or Devin available: runs
  exactly as today. Infistar is simply not a candidate, because `dispatch` does not pass `--infistar-profile`.
- A company profile when Devin is proven out: `wait` / `exhausted` as today (exit 5 / 6), with detail flag
  `infistar_not_permitted_profile`. No company prompt, file or path is sent to Infistar.
- Any explicit attempt to put a non-personal task on Infistar is a scope refusal, `common.ScopeError`, **exit 10**:
  a handoff whose ledger row belongs to another company, a receipt or task naming an Infistar selector, a worktree
  outside the personal root, or a lease whose profile is not `personal`. Exit 10 keeps its precedence over exit 4.
- Missing or conflicting attribution of the worktree means stop before sending content (playbook v9 §8).

## 8. Requirement 6: independence

- `routing.family_of("infistar/<id>")` resolves through the model table to `claude` or `gpt`. The implementation
  adds the `infistar` selector to the lookups in `model_key` / `family_of`; an unknown Infistar id has family
  `None`, which `review`/`verify` already treat as "cannot prove independence".
- `common.vendor_of` must map an Infistar selector to the vendor of its model (Anthropic or OpenAI), never to a
  vendor named `infistar`. Otherwise `bin/pick` would accept `infistar/gpt-…` as independent of a Codex GPT writer.
- A writer that ran on Infistar is recorded with its real provider and model (`model_actual`), and `writer_model`
  for the review task carries that selector, so the reviewer must still be the other family.
- Pilot: review, verify and security are **not** in `roles_allowed` for Infistar. A reviewer waits for a native or
  Devin model of the other family; quota never grants a waiver, and `pick` exit 4 / `escalate_to_nho` is unchanged.
  Allowing a cross-family reviewer on Infistar later is an owner decision (Q8), and it would still be the other
  family from the writer.
- `independence_waived_quota` rules, receipts and tests are untouched.

## 9. Requirement 8: secrets

**Storage.** The owner adds the key to the login Keychain, in their own terminal, so it never passes through a bot,
an agent transcript or Orca:

```sh
security add-generic-password -s conductor-infistar -a personal -U -w    # prompts; the key is never an argument
```

**How omp reads it.** `models.yml` has `apiKey: "!<absolute path>/infistar-key"`. The helper lives outside every
repo (`~/.conductor/bin/infistar-key`, 0700, installed by the owner from a reviewed template). It:

1. looks for a valid, unexpired lease whose `worktree_path` is the helper's working directory or an ancestor of it
   (whether OMP runs the command in the session cwd is verified offline, T-42; if not, "any valid lease");
2. only then runs `security find-generic-password -s conductor-infistar -a personal -w` and prints the result;
3. otherwise prints nothing and exits non-zero, which OMP treats as "no value" and sends no bearer header.

Why not an environment variable or `~/.omp/.env`: OMP uses the literal variable **name** as the token when the
variable is unset, and `.env` keys join the process environment, which the worker's shell tool inherits. A
command-resolved key is neither exported nor has a literal fallback. `--api-key` is not used (it would be in the
process list and in Orca's launch record).

**Never written.** The key is not in the repo, `models.yml`, `routing-rules.json`, the credit file, a lease, the
ledger, spans, checkpoints, `judge.log`, notices or debug dumps. Tests assert this with a canary (T-39 to T-41).
The examples in this document contain no key at all, only the helper path.

**Limits, stated plainly.** Any process running as the owner can call `security` or the helper while a lease is
open, including the worker itself. What bounds the damage is layer A (a leaked key cannot spend past the hard
limit), a dedicated key used for nothing else, and rotation. Additional scrubs: OMP `secrets.enabled: on` in the
per-dispatch project config (redacts credential-shaped text sent to the provider), the Collector's redaction
processor, and a `danger-guard` rule line for commands that read the Keychain item. A local proxy that holds the key
and meters every request would remove the key from the worker's reach and make the cap exact; it is the recommended
phase 2 (section 15) rather than part of the pilot.

**Rotation / revoke.** `security delete-generic-password -s conductor-infistar -a personal` plus revoking the key at
Infistar turns the tier off at once: the helper prints nothing and every Infistar candidate fails closed.

## 10. Requirement 7: what stays exactly as v9

| v9 behaviour | With Infistar |
| --- | --- |
| Every worker starts through `bin/dispatch`; follow-ups go through the gate again | unchanged; Infistar is reachable no other way |
| One writer per worktree; old writer fenced (`worker-stop`), exit proven by the execution host, latest-attempt check | unchanged, same code path |
| Checkpoint outside the repo, updated after every commit or test run; the retry re-runs the last test first | unchanged; the same `_checkpoint_spec` text |
| `worker-start --task … --retry-of …` on the same worktree, attempt + 1 | unchanged |
| Context limit = `min(pool, model)`; too big → native, wait or `needs_split` | adds the Infistar limit per model; never truncates or downgrades |
| Never back to native mid-task; native again at a task boundary | unchanged; applies to Infistar too |
| Ledger `dispatch` / `handoff` rows, `model_launched` confirmed by the Orca receipt | unchanged, plus `provider: infistar` and `spend` |
| Virtual day, sweep, exhaustion mode, notices | unchanged; Infistar takes no part in them |

Code touch points for the later implementation (not done here):

- `routing.candidates`: third lane `infistar`, built only when asked (`infistar=True`).
- `quota._route`: after the Devin branch, `if devin proven out and infistar candidate and credit ok`.
  `decide(..., infistar_profile=None, credit=None)` stays pure: the credit evidence is read by `run_gate` and passed in.
- `quota._resolve`: accept `current` on provider `infistar` for a model that has an Infistar entry.
- `dispatch._harness`: `infistar` → `omp`. `dispatch._dispatch`: accept a target that is the same model on Infistar.
- `dispatch._handoff`: allowed moves become native → Devin (unchanged), Devin → Infistar, native → Infistar (only
  when Devin is proven out at that moment; from Claude Code this is always a full handoff, playbook §4 case 2).
  Infistar → anything mid-task is refused (`wait`).
- New: `conductor_orca/credit.py`, `bin/infistar-credit`, `bin/infistar-settle`, helper template, policy-check rules.

Handoff sequence for both lanes:

```
GPT lane:    openai-codex/gpt-X (omp) --handoff--> devin/gpt-X (omp) --handoff--> infistar/<gpt-X id> (omp)
Claude lane: anthropic/claude-Y (Claude Code) --handoff--> devin/claude-Y (omp) --handoff--> infistar/<claude-Y id> (omp)

each arrow: gate decides -> reserve credit + lease (Infistar only) -> worker-stop old -> prove exit ->
            install checkpoint as resume brief -> worker-start --retry-of -> ledger handoff row (from, to, reason, sha)
```

If the reservation succeeds but the old worker cannot be proven stopped, no replacement starts (exit 7, as today)
and the reservation is released.

## 11. Requirement 9: test plan (offline, fake transport and fixtures only)

All tests run with `python3 -I -m unittest discover -s tests -t .`, use `QUOTA_NOW`, `--usage-file` fixtures, a fake
`ORCA`, a fake `OMP`, a throw-away `HOME`, and a fake credit file. No test opens a socket; a guard test fails the
suite if `infistar.ai` is resolved or connected to. Keys in fixtures are the literal `FAKE-INFISTAR-KEY-…`.

Devin state:

- **T-01** Devin available, native triggered → target is Devin; `detail.infistar.considered` is false.
- **T-02** Devin weekly under reserve on every account, complete telemetry, personal, credit ok → `handoff` to the
  Infistar selector of the same model and level; reason `devin_weekly_reserve`.
- **T-03** Devin 5h window ≥ 85% on every account → Infistar; reason `devin_window_5h`.
- **T-04** One Devin account hard, the other free → Devin (not Infistar).
- **T-05** Task on Devin, `--rate-limited`, complete telemetry, second 429 within the hour → Infistar; first 429
  with free telemetry → `wait`.
- **T-06** Devin missing from the usage file → `wait`, `devin_state_unknown`.
- **T-07** One known Devin account missing (state remembers it) → `wait`.
- **T-08** Two anonymous Devin credentials (ambiguous) → `wait`.
- **T-09** `omp usage` fails → exit 3, nothing reserved.
- **T-10** Devin auth error / 5xx reported without `--rate-limited` → `wait`; with a forged `--rate-limited` but
  incomplete telemetry → `wait`.
- **T-11** Devin only over its daily threshold → rotate or `wait`, never Infistar.
- **T-12** Native usable while Devin is out → native.

Credit:

- **T-13** Credit file missing; wrong mode (0644); wrong owner; two hard links; bad JSON → `wait`,
  `infistar_credit_evidence_missing`. One sub-test each.
- **T-14** Balance evidence stale, or `expires_at` passed → `wait`, `infistar_credit_evidence_stale`.
- **T-15** Balance 0, and balance below `run_cap + margin` → `wait`, `infistar_credit_exhausted`.
- **T-16** Spent + reservations reach `total_cap` → `wait`, `infistar_cap_reached`; two concurrent dispatches for
  the last slot: exactly one reserves (lock test).
- **T-17** `credit_type: postpaid`, or `auto_topup: true`, or no `hard_cap_source` → `wait`, `infistar_no_hard_cap`.
- **T-18** No cap, cap 0, missing or non-owner `owner_ref` → `wait`, `infistar_cap_missing`.
- **T-19** Settle: usage read → spend row equals tokens × fixture prices, reservation freed, lease and project config
  removed; usage unreadable → the full reservation counts as spent; settle twice → one row (idempotent).
- **T-20** Fake OMP exits 3 with the `cost-gate` notice → run recorded as stopped at the cap, task parks, no retry
  on another provider.

Model, level and context:

- **T-21** Model key without an Infistar entry, or `verified.date` null → `wait`, `infistar_model_not_offered`; the
  `alternates` of the key are never offered on this lane.
- **T-22** Level not in `levels` → `wait`, `infistar_level_not_offered` (not a lower level).
- **T-23** Context over the Infistar window but within native → stays native or waits; over every lane → exit 11.
- **T-24** Transcript reports a different response model → flag `infistar_model_mismatch`, task parks, key disabled.
- **T-25** An upstream id containing `/` round-trips through selector parsing, `model_of`, `family_of`, the ledger
  and the receipt binding.

Profile and policy:

- **T-26** playpark, smartosc, pixelforge, studio with Devin proven out → exit 5 / 6 as today, flag
  `infistar_not_permitted_profile`; the fake OMP and fake Orca record zero launches with an Infistar selector.
- **T-27** Handoff of a playpark ledger row toward Infistar; a receipt naming `infistar/…`; a worktree outside the
  personal root; `task.json` naming Infistar → exit 10 (receipt: 9), nothing started, nothing reserved.
- **T-28** `policy-check`: Infistar in another profile's `providers_allowed` → error `infistar_profile`; Infistar as
  a chain key (exact, `infistar/*`, `*`) or target → error `infistar_fallback`; `omp_config_merge.py` refuses too.
- **T-29** `quota-gate` without `--infistar-profile` never returns Infistar, for every fixture above.
- **T-30** Independence: `family_of` / `vendor_of` of an Infistar GPT selector is GPT/OpenAI; review of a Codex GPT
  writer by `infistar/<gpt>` is refused; review/verify/security roles on Infistar are refused by policy; `pick`
  never lists Infistar.

Handoff and boundaries:

- **T-31** GPT lane: Codex → Devin → Infistar with a fake Orca: each step fences the old writer, proves exit,
  installs the checkpoint, uses `--retry-of`, attempt increases, ledger rows carry from/to/reason/sha.
- **T-32** Claude lane: Claude Code → Devin Claude → Infistar Claude, same assertions, plus hook flags of the Claude
  attempt are carried on the first handoff row only.
- **T-33** Old writer not proven stopped → exit 7, no start, reservation released.
- **T-34** Two handoffs raced for one task → one writer (latest-attempt check), one lease.
- **T-35** Mid-task on Infistar with native recovered → `continue` on Infistar; with credit gone → `wait`.
- **T-36** Next task (new boundary) after an Infistar task, native recovered → native; `tasks` state shows the pool
  change; no lease is created.
- **T-37** `--dry-run`: no reservation, no lease, no project config, no state write, no notice.
- **T-38** Worktree already has `.omp/config.yml` → refused, `infistar_project_config_conflict`.

Secrets:

- **T-39** Canary key in a fake Keychain helper: after a full fake run (dispatch, handoff, settle, notices, glue,
  ledger-span) the canary is absent from stdout, stderr, the ledger, spend log, leases, credit file, checkpoints,
  state files, `otel.log`, the captured OTLP payload and every argv recorded by fake Orca/OMP.
- **T-40** Helper: no lease → empty output, non-zero exit; expired lease → same; lease for another worktree → same.
- **T-41** Every tracked file that mentions `infistar` (this document, fixtures, any later `proposals/infistar/`
  example) contains no value matching a key shape other than the `FAKE-INFISTAR-KEY-…` literal, and every `apiKey`
  for the provider is a `!` command (never an env-var name, never a literal).
- **T-42** Isolated OMP check (throw-away `HOME` and `PI_CODING_AGENT_DIR`, `--offline`, no credentials, as
  `apply-omp-config.sh` does): `omp models infistar --json` lists only the hand-written models with the configured
  window, levels and prices; the provider is absent from `retry.fallbackChains`; with a helper that prints nothing
  a request fails before any header is built; the helper's working directory is recorded (lease binding, section 9);
  and a project `disabledProviders` list replaces the global one as section 5 assumes. This loads config only; it
  sends nothing.
- **T-43** Collector probe: a span with `gen_ai.provider.name=infistar` and `conductor.spend_usd` is kept; a span
  carrying the canary in any string field is scrubbed or dropped.

## 12. Requirement 10: rollout

| Step | Who | What | Exit condition |
| --- | --- | --- | --- |
| 0 | reviewer (other family) | review this design | approved or sent back |
| 1 Offline | worker via `bin/dispatch` | implement behind the default-off table (4.2); all tests of section 11 green; no key, no network | cross-family review passed; PR not merged without the owner |
| 2 Owner input | owner | answer section 13; create a dedicated Infistar key with a hard limit; add it to the Keychain; write `infistar-credit.json` (type, caps, `owner_ref`); install the helper; add the `infistar` provider to `models.yml`; add `infistar` to `personal.json` and `providers.json` (policy commit) | `bin/policy-check` passes; `infistar-credit show` prints caps with the key absent |
| 3 Live smoke | owner, or a worker with the owner watching | one scripted run on a scratch repo with **synthetic** content only, `run_cap` set to the smallest useful amount: list models, one short turn per mapped model and level, record the reported model id, context acceptance and usage; compare the balance before and after with the local spend | every mapped model answers as itself; local spend matches the balance delta within the agreed tolerance; `verified` filled in per model |
| 4 Enable for personal | owner | set `total_cap`, `run_cap` and `profiles_allowed: ["personal"]` in the table; first real tasks are watched; Nho gets a notice on every Infistar start and every cap/credit park | one week without a mismatch, leak or cap overrun |
| Roll back | owner | clear `verified` or remove `infistar` from `personal.json`; delete the Keychain item; revoke the key | the gate returns `wait` exactly as before this design |

Step 3 is the first time any request reaches `infistar.ai`. Nothing before it needs the key.

## 13. Open questions for the owner

- **Q1. Billing model.** Is the Infistar credit prepaid (a balance that runs to zero), a subscription with a quota,
  or postpaid? Can the account ever go negative or auto top-up? The design refuses anything without a hard limit.
- **Q2. Models offered.** Which exact model ids does Infistar serve for Claude Fable 5.2, Opus 5.5, Sonnet 5.5,
  Haiku 5.5, GPT-6.2 Sol, GPT-6.2 Astra and GPT-6.1 Terra? Are Claude models offered at all, and through an
  Anthropic-style endpoint or only the OpenAI-compatible one?
- **Q3. Id format.** Do the ids contain `/` or `:`? (Affects selector parsing, 4.4.)
- **Q4. Hard limit per key.** Can one key carry its own spending limit, separate from the account balance? If yes,
  the pilot key should be limited to `total_cap`.
- **Q5. Cap values.** `total_cap` for the pilot, `run_cap` per run, and the currency. Should the cap reset per week
  like the quota windows, or be one fixed amount until the owner raises it?
- **Q6. Balance evidence.** Is there a balance or usage endpoint? If not, how often will the owner attest the
  balance, and is 15 minutes (`evidence_max_age_s`) the right staleness limit for an API reading?
- **Q7. Context and effort.** What context window and which reasoning levels does Infistar accept per model? A route
  at `high` is not run at a lower level; it waits.
- **Q8. Reviewer roles.** May a cross-family reviewer or verifier ever run on Infistar, or do those roles always
  wait for native/Devin? The design says wait.
- **Q9. 429 rule.** Should one Devin 429 be enough, or the proposed rule (telemetry agrees, or a second 429 within
  an hour)?
- **Q10. Reserve and mid-task.** Devin counts as out at the 15% weekly reserve, so Infistar credit is spent while
  that reserve is untouched (exhaustion mode lowers it to 0 only when all three pools are low). Is that intended, or
  should the reserve be used before paid credit? And when a task is on Devin mid-task and native has recovered, is
  paying Infistar acceptable, or should the task wait?
- **Q11. Scope of "personal".** Only `--profile personal`? `img2threejs.json` has `company: personal` but cannot be
  loaded as a profile today; pixelforge and studio are refused by this design.
- **Q12. Data terms.** Does Infistar log or train on prompts? Personal repos still contain the owner's code.
- **Q13. Key custody.** Is the login Keychain acceptable, or is a separate keychain or an env file outside repos
  (0600) preferred? The env-file option exposes the key to the worker's shell (section 9).

## 14. Residual risks

- A gateway can serve a different model while reporting the requested id; metadata checks cannot see that. The smoke
  in step 3 and periodic spot checks are the only control.
- Layers B and C estimate cost from prices the owner entered; a price change at Infistar makes them wrong until the
  balance reconciliation notices. Layer A is the guarantee.
- The key is readable by any process of the owner's user while a lease is open (section 9).
- `session.maxCost` lets one request in flight finish past the cap; the reservation margin covers one worst request.
- The project `.omp/config.yml` written per dispatch is a file in the worktree; scope guards must ignore it and
  settle must remove it. If a hard-killed run leaves it behind, the next dispatch refuses (T-38) until it is cleaned.
- Verified facts about OMP come from the 19.4.7 bundled docs; `update.auto` should stay `false` so an OMP upgrade is
  a deliberate step followed by T-42.

## 15. Alternatives considered

- **Add `infistar` to `retry.fallbackChains` after Devin.** Rejected: OMP walks chains on any provider error and on a
  missing credential, with no profile, credit or "proven out" check (requirement 3).
- **Key in `~/.omp/.env` or an exported variable.** Rejected: literal-name fallback and exposure to worker tools.
- **Local metering proxy** (`baseUrl` → loopback; the proxy holds the key, pre-authorises each request against the
  lease and refuses at the cap). Strongest cap and best key isolation, but a new daemon and new code in the request
  path. Recommended as phase 2 once the pilot shows the tier is worth keeping.
- **Infistar as a normal pool in `pacing`** (daily threshold, rotation, exhaustion mode). Rejected: it is money, not
  a renewable window; mixing it into rotation would let pacing logic spend credit.
