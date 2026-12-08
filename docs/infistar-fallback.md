# Design: Infistar as the third fallback tier (item 237), minimal pilot

Status: **design only, revision 2** (after the cross-vendor review of `028fb8a`, round 1 of 3). No code, no live
config, no network call and no real key were used to write this. Base: `hoainho/conductor-v9` @ `d5e163a`.

Order after this design: **Native → Devin (same model) → Infistar (same model)**. Infistar is paid credit. This
revision shrinks the feature to one pilot and removes every guarantee the first design could not prove.

## 0. What changed since `028fb8a`

| Review item | Verdict | What this revision does | Section |
| --- | --- | --- | --- |
| 1 Devin "proven out" | FAIL | Only provider-reported quota numbers count, for the exact model and every usable credential, with a time bound. The two-429 rule is gone; `--rate-limited` never qualifies; `allowed:false` without numbers is unknown. Devin eligibility is checked on every path. | 3 |
| 2 Exact model | FAIL | Proof moves to the transport: the broker checks model and effort on the wire and the id the gateway returns, per request. Missing or different → revoke and park. | 4 |
| 3 Only the gate selects it | FAIL | No `infistar` provider in global or repo OMP config. A broker serves only a capability the gate issued for one dispatch attempt, profile, worktree and model. No capability → refused. | 5 |
| 4 Cost | FAIL | The vendor hard cap on a dedicated key is the guarantee and must be ≤ the approved amount. The approval binds amount, currency, expiry and key. `session.maxCost` is advisory. No evidence → park. | 6 |
| 5 Personal only | FAIL | One refusal: exit 10 before reserve, start or egress. Identity = profile + canonical repo + Orca worktree id. cwd is never identity. | 7 |
| 6 Independence | PASS | Unchanged. | 8 |
| 7 Lifecycle | FAIL | Placement verified before start (one known worktree). Reserve, then fence, then grant. Receipt → session → per-request usage. Unknown stays unknown. Stop confirmed before anything is reclaimed. | 10 |
| 8 Key custody | FAIL | The key lives with a broker under an OS identity the worker cannot read. Authorisation and revocation are per request. No "no leak" claim. | 9 |
| 9 Tests | FAIL | T-05, T-10, T-26, T-39, T-42 rewritten; the reviewer's cases added. | 11 |
| 10 Rollout | FAIL | One gated smoke with synthetic data, a real capped key with an expiry, isolated config, probes blocked, reconcile before `personal` is granted. | 12 |

Dropped from the first design: the global `models.yml` provider, the Keychain helper and `apiKey: "!…"`, cwd-bound
leases, the per-dispatch `<worktree>/.omp/config.yml`, `disabledProviders` as a lock, the two-429 rule, the
multi-reservation budget, automatic notices, the routing-table rows and the policy-profile edit.

## 1. What was read, and what is not known

| Source | What it settled |
| --- | --- |
| `conductor_orca/quota.py` (pool reading, `_acc_hard`, `_complete`) | a missing weekly window with `allowed: false` or `limitReached` becomes `left = 0.0`; that is an inference, not a provider number |
| `conductor_orca/cli_quota.py` (`--rate-limited`) | a boolean the caller supplies; no provider evidence behind it |
| `conductor_orca/observer.py` (`_usage_rows`, `usage_summary`, `run_main`) | usage is read from `message.model` and `message.usage` in the transcript; the summary adds the numbers that are present and stamps the last model; `observer-run` owns a fresh `--session-id` and builds the child environment |
| `conductor_orca/route_decision.py` (`_owner_comment`) | checks that an owner comment with that event id exists and is not empty; it reads no amount and no key |
| `conductor_orca/dispatch.py` (`worker-start` block) | the path of a **new** child worktree is known only from the Orca receipt, after the start |
| `docs/observability.md` | Orca `worker-start --agent` accepts no per-launch environment or command override |
| OMP 19.4.7 bundled docs (`omp read omp://<file>`) | see below |

OMP facts used:

- `omp://models.md`, "Detected endpoint type": a custom `openai-completions` provider without a `type` is
  fingerprinted on every online catalogue refresh, with `GET` requests that carry the provider's own key.
- `omp://models.md`, "Probed thinking controls": such a provider without `compat.thinkingFormat` /
  `compat.reasoningDisableMode` gets small **real completions** as probes, outside the session.
- `omp://models.md`, "Command-resolved secrets": successful command output is cached for the process lifetime.
- `omp://models.md`, "Config file location": `PI_CODING_AGENT_DIR` moves the agent directory (models, settings,
  credentials, sessions).
- `omp://cli-reference.md` and the reviewer's reading of `settings.md`: `session.maxCost` is an estimate; requests in
  flight pass it and some internal requests are not counted.

**Not known, and not guessed.** Nothing about Infistar's API is verified: model ids, context windows, endpoint
shape, how effort is sent, billing, key limits, usage reporting. The only given is `https://infistar.ai/v1`. Every
such value is a placeholder tied to an open question in section 13. While any blocking question is open, the gate
parks.

## 2. The pilot, and the decisions

Pilot scope (anything outside it is refused or parked, not approximated):

- **one** model and **one** effort level, verified in the smoke (section 12);
- **one** personal worktree, named by its Orca worktree id in the owner's approval;
- **one** attempt at a time; a second Infistar attempt waits until the first is reconciled;
- **one** dedicated key or wallet, no top-up, with a vendor-enforced hard cap equal to the approved amount;
- writer roles only; review, verify and security never run on Infistar (section 8).

Decisions:

1. The pilot is off unless the owner file `~/.conductor/infistar-pilot.json` exists and an owner approval is bound
   to the item (6.2). There is no routing-table row and no policy-profile edit.
2. Infistar is never a provider in global or repo OMP config. The worker reaches it only through a **broker** that
   holds the key under another OS identity and serves only a capability issued by the gate (sections 5 and 9).
3. Devin is "proven out" only by provider-reported quota numbers (section 3).
4. The vendor hard cap is the money guarantee. Local numbers decide when to park, never when it is safe to spend.
5. Missing, stale or conflicting evidence of any kind is **park** (`wait`, dispatch exit 5), never Infistar.

Blocking prerequisites, all open (section 13): a vendor hard cap that can be proven (I1), the exact model facts
(I2), per-request usage (I3), a launch channel for an isolated OMP config (O2), an OS identity for the broker (O3).

## 3. Requirement 1: when Infistar may be chosen

### 3.1 Rule

```
native can serve                          -> native                      (unchanged)
else Devin is not ELIGIBLE for the request -> wait / needs_split / refused (unchanged; never Infistar)
else Devin can serve                      -> Devin, same model           (unchanged)
else Devin is PROVEN OUT (3.2)            -> Infistar, same model, if sections 4 to 7 all pass; otherwise wait
else                                      -> wait (checkpoint)
```

"Eligible" is checked first and on every path, including native → Infistar: the profile and role allow Devin, the
model exists on Devin, and the context fits Devin's limit. If Devin is ruled out by policy or by context, the cause
is not quota, so Infistar is not considered. Virtual-day rotation, the 15% weekly reserve and the 85% window
threshold are local pacing rules: they keep giving rotate or `wait` and never reach Infistar. (This closes the old
Q10 on the conservative side: paid credit is not spent while Devin's provider still serves.)

### 3.2 "Proven out": provider evidence only

Every signal keeps its origin in the decision record: `provider_usage` (numbers from `omp usage --json`),
`caller_flag` (`--rate-limited`, `--model-error`), `local_inference` (anything computed without a provider number).
Only `provider_usage` can prove Devin out. All of these must hold in one reading:

- the reading was fetched by this gate run and is younger than `devin_evidence_max_age_s` (pilot file; default 120);
- it lists **every** Devin credential OMP could use for this attempt: the set equals the accounts the state knows,
  none is anonymous-and-ambiguous, none is missing (`_complete`);
- for each credential, the provider reports a limit window **with numbers** (used, limit) that applies to model `K`,
  shows the limit reached, and has a reset time in the future;
- no signal conflicts: no credential shows usable quota, and the numbers do not contradict `limitReached`.

Not evidence, each one → `wait`:

| Signal | Why | Flag |
| --- | --- | --- |
| `--rate-limited`, once or repeatedly | caller-supplied boolean | `devin_evidence_caller_only` |
| `allowed: false` or `limitReached` without window numbers (today's `left = 0.0`) | local inference | `devin_evidence_no_numbers` |
| weekly reserve or 5h threshold reached, limit not reached | local pacing | `devin_soft_threshold` |
| a window that does not say which models it covers, when Devin limits are per model (V1) | not for the exact model | `devin_evidence_model_unknown` |
| Devin pool or a known credential missing; ambiguous credentials | incomplete | `devin_state_unknown` |
| 401, 403, expired login | auth, not quota | `devin_auth_error` |
| 5xx, timeout, network error | outage, not quota | `devin_unavailable` |
| caller says 429 but the reading shows a usable credential | conflict | `devin_evidence_conflict` |
| `omp usage` fails | no reading | exit 3 (unchanged) |

There is no retry counter and no "second 429" rule. A real Devin 429 leads to Infistar only if the provider's own
usage reading, taken afterwards, meets every condition above.

`detail.infistar` in the decision: `{considered, eligible, blocked_by: […], devin_evidence: {fetched_at, complete,
credentials: [{label, origin, window, used, limit, resets_at, covers_model}]}}`.

### 3.3 Mid-task

- On Devin mid-task and Devin proven out: handoff to Infistar through the full sequence of section 10.
- On Infistar mid-task: continue while the capability is valid; otherwise `wait`. Never back to Devin or native
  mid-task (v9 rule). The next task boundary evaluates the whole order again from native.

## 4. Requirement 2: exact model and effort, proven at the transport

### 4.1 Pilot model record

Owner file `~/.conductor/infistar-pilot.json` (outside every repo; 0600, owner-owned, one hard link; absent = off):

```json
{ "schema": 1, "model_key": "<table key, e.g. gpt-6.2-sol>", "upstream_id": "<EXACT id, I2>",
  "effort": "<one level>", "effort_wire": {"field": "<I2>", "value": "<I2>"},
  "api": "<openai-completions | anthropic-messages, I2>", "context_tokens": 0, "max_output_tokens": 0,
  "worktree_id": "<Orca worktree id>", "repo": "<canonical repo>",
  "verified": {"date": null, "smoke_ref": null}, "devin_evidence_max_age_s": 120 }
```

`context_tokens: 0`, a null `verified.date` or any empty field means "not a candidate". Only the reconciled smoke
fills `verified`; the one exception is the smoke itself, which the gate admits with a null `verified.date` only
under an approval with `purpose=smoke` (6.2). `alternates` of the model key are never used, the level is never lowered, and a request whose context
exceeds `min(context_tokens, native limit)` waits or is `needs_split`, exactly as today.

### 4.2 What the broker checks on every request

The broker (section 9) is the only process that talks to `infistar.ai`, so it sees the real request and response.

| Check | Rule | On failure |
| --- | --- | --- |
| method and path | only the one completion route of `api`; `GET /models`, fingerprint and probe routes are answered locally and never forwarded | local 404, counted |
| model on the wire | request `model` equals `upstream_id` byte for byte | refuse, revoke, park (`infistar_wire_model_mismatch`) |
| effort on the wire | `effort_wire.field` is present and equals `effort_wire.value` | refuse, revoke, park (`infistar_wire_effort_mismatch`) |
| output limit | requested max output ≤ `max_output_tokens` | refuse, revoke, park |
| returned model | the model id in the gateway's response (body, or every stream chunk that carries one) equals `upstream_id` | revoke, park, clear `verified` (`infistar_model_mismatch`) |
| response id and usage | both present and well-formed in the gateway's response | revoke, park (`infistar_receipt_incomplete`); usage for that request is **unknown** |

The broker never rewrites a request to make it pass. `gen_ai.response.model` and the transcript's `message.model`
are still recorded, but only as a cross-check against the broker's receipt rows; they prove nothing on their own.

Limit, stated plainly: a gateway that serves another model while returning the requested id cannot be detected by
any metadata check (residual risk, section 14).

### 4.3 Selector

The worker is started with `infistar/<upstream_id>:<effort>`. The provider name `infistar` exists only inside the
isolated per-attempt config (5.2). `route_decision.SELECTOR_PATTERN` does not accept an id with `/` or `:`; if the
pilot id has one, selector parsing is extended and tested rather than the model renamed (I2).

## 5. Requirement 3: reachable only through the gate

### 5.1 Nothing to select in normal OMP

No `infistar` provider, key, chain entry or role is written to `~/.omp/agent/`, to any repo, or to any worktree.
An OMP process started any other way (CLI, another session in the same cwd, a subagent, a `modelRoles` entry, a
context promotion, a catalogue refresh) has no such provider: an `infistar/…` selector fails with
`Model "…" not found`, and nothing is sent anywhere. `bin/policy-check` gains rule `infistar_absent`: error if any
profile, chain key, chain target, role or tracked config names provider `infistar`.

### 5.2 The channel the gate issues

After every check has passed and the old writer is fenced (section 10), `bin/dispatch` asks the broker for a
**capability**: a random single-use token bound to

`{task, attempt number, run_id (the OMP session id), profile, canonical repo, Orca worktree id, upstream_id, effort,
not_before, expires_at, key id}`; the Orca dispatch id is attached when the start receipt arrives.

A launcher then builds a per-attempt OMP agent directory outside every repo (0700; `PI_CODING_AGENT_DIR` points at
it) that contains only:

- one provider `infistar` whose `baseUrl` is the broker's local endpoint, with `type` and the thinking format set
  explicitly so OMP neither fingerprints nor probes (and the broker drops such requests anyway), no `discovery`;
- that one model; every `modelRoles` entry unset or equal to it; `retry.modelFallback: false`; no fallback chains;
  `session.maxCost` as an advisory stop;
- the capability as the provider credential; **no** other credential, and provider key variables removed from the
  child environment.

So inside the attempt there is exactly one model and nowhere to fall back to; outside it there is no provider.

Broker rules, per request: no capability, an unknown, expired or revoked one, a second concurrent request on the
same capability, or a caller that is not a descendant of the launcher process the gate registered → refuse with a
fixed local error. Nothing is forwarded. Capabilities are never renewed; a new attempt needs a new gate decision.

**Open, blocking (O2).** Orca `worker-start` takes no per-launch environment or command, so today nothing can put
the launcher in the worker's launch path. The pilot needs one of: an owner-registered Orca agent whose command is
the launcher, or launcher support in Orca. Until then the capability cannot reach a worker and the tier stays
parked; the design does not fall back to a worktree config file. Whether the broker can identify the calling
process on the transport OMP supports is verified offline (T-45); if it cannot, a same-user process that copies the
capability could use it within that attempt's bounds, and the owner decides whether the pilot may run (O4).

### 5.3 Who can produce the selector

Only `routing.candidates` → `quota.decide` → `dispatch`, and only when `dispatch` was called with
`--infistar-approval <owner event id>` (6.2). `model-route`, Jev, `task.json`, `bin/pick` and route receipts cannot
name it. `quota-gate` run by hand can print the decision but cannot obtain a capability.

## 6. Requirement 4: credit and cost guard

### 6.1 What guarantees what

| Layer | Role |
| --- | --- |
| Vendor hard cap on the dedicated key or wallet: no overage, no top-up, cap ≤ approved amount | **The only guarantee.** Without proof of it the tier parks (`infistar_no_hard_cap`). |
| Broker: one request at a time per capability, per-request receipt, revoke on any anomaly | bounds the damage of a fault to one request; makes usage attributable |
| Local grant state and `session.maxCost` | advisory: they decide when to stop early or park, never that spending is safe |

A 100 USD prepaid wallet with a 5 USD approval does **not** qualify: the cap must be ≤ the approved amount on the
key or wallet the broker holds, and that key or wallet is used for nothing else.

### 6.2 The approval

The owner approves on the Orca item with a comment the gate parses (the existing owner-event check, plus content):

```
infistar-approve purpose=<smoke|pilot> amount=<decimal> currency=<ISO 4217> expires=<RFC 3339> key=<non-secret key id> worktree=<Orca worktree id> model=<upstream_id>:<effort>
```

`purpose=smoke` allows exactly one attempt, on an unverified pilot record, and never satisfies a `pilot` check.

The gate requires: the event is an owner comment on this item; every field parses; `expires` is in the future;
`worktree` and `model` equal the pilot file; `key` equals the id of the key the broker holds. A comment that merely
exists, a missing field, a second conflicting approval or an expired one → `wait`, `infistar_approval_invalid`.
The approval is consumed by amount, not by count: it ends when the amount, the expiry or the key ends.

### 6.3 Cap evidence (read by the broker, never by the worker)

Before issuing a capability the broker reads from the vendor, with the pilot key: hard cap, currency, amount
used, top-up state, key expiry. Eligible iff all are present and

```
top-up off  and  overage impossible  and  currency == approval.currency
and  vendor_cap <= approval.amount  and  key_expiry <= approval.expires
and  vendor_cap - vendor_used > 0  and  no earlier attempt is unreconciled (6.4)
```

| Condition | Result | Flag |
| --- | --- | --- |
| vendor does not report a hard cap, or reports top-up / overage possible | `wait` | `infistar_no_hard_cap` |
| vendor cap larger than the approved amount, or another currency | `wait` | `infistar_cap_exceeds_approval` |
| reading missing, malformed, failed (any HTTP error) or older than this gate run | `wait` | `infistar_cap_evidence_missing` |
| nothing left under the cap | `wait` | `infistar_credit_exhausted` |
| an earlier attempt is not reconciled | `wait` | `infistar_unreconciled` |
| approval invalid or expired | `wait` | `infistar_approval_invalid` |

If Infistar cannot report these through an API, there is no evidence and the tier parks. Whether an owner
attestation or a deliberate cap-hit test may stand in is the owner's decision, not an assumption (I1, O5).

### 6.4 Grant state (one at a time)

`~/.conductor/infistar-grant.json` (0600, lock file): `none → reserved → granted → fenced → reconciled`.

- `reserved`: the gate passed; no capability exists yet. A second dispatch sees `reserved` and waits.
- `granted`: the old writer is fenced and the capability is issued.
- `fenced`: the worker is proven stopped **and** the capability is revoked. Only now is anything counted.
- `reconciled`: every broker receipt row is matched (10.3). The amount used is the vendor's number.
- Anything missing leaves the state at `fenced` with `usage: unknown`: no further Infistar attempt starts until
  the owner reconciles by hand. Unknown is never treated as zero and never as "the whole cap".

### 6.5 Recording

Ledger row: `provider: "infistar"`, `model_requested`, `model_actual` (from broker receipts), `tokens`, and
`spend: {currency, vendor_reported, source, approval_event, key_id, status: reconciled|unknown}`. One span number,
`conductor.spend_usd`, only when reconciled. No key, capability, balance, cap, account or URL goes into a span.

## 7. Requirement 5: personal profile only

Identity is a tuple, all three from authoritative sources, compared with the pilot file and the approval:

1. profile: `--profile personal`, and the loaded profile has `company == "personal"`;
2. canonical repo: the repo Orca reports for the worktree, in the profile (`require_profile_repo`);
3. Orca worktree id (and local host): equal to `worktree_id` in the pilot file and `worktree=` in the approval.

The process cwd, a path prefix and a file found in the worktree are never identity. A verified worktree may live
outside the profile root (playbook v9 §8), which is why the id is compared, not the path.

**One refusal.** Any request that carries Infistar intent with a tuple that is not exactly this one is
`common.ScopeError`, **exit 10**, raised before the cap is read, before anything is reserved, before any start and
before any byte leaves the machine. Infistar intent is any of: `--infistar-approval`, a target, receipt, task or
handoff row naming an `infistar/…` selector, or a capability request. This check runs before receipt validation and
before quota, so there is no exit 5, 6 or 9 on these paths.

A company run **without** Infistar intent is unchanged from today (Infistar is not evaluated, no flag, no broker
call). The broker refuses independently: a capability request whose profile, repo or worktree id is not the pilot
tuple is rejected even if `dispatch` were wrong.

## 8. Requirement 6: independence (unchanged; passed review)

- `routing.family_of("infistar/<id>")` resolves through the model table to `claude` or `gpt`; an unknown id has
  family `None`, which review and verify already treat as "cannot prove independence".
- `common.vendor_of` maps an Infistar selector to the vendor of its model, never to a vendor named `infistar`.
- A writer that ran on Infistar is recorded with its real model, and `writer_model` for the review task carries it,
  so the reviewer must still be the other family.
- Review, verify and security never run on Infistar. `independence_waived_quota` rules are untouched.

## 9. Requirement 8: key custody

**Where the key is.** With a local broker process that runs under a dedicated OS account (not the owner's login
user). The key is stored where only that account can read it. The owner installs the key in their own terminal; it
never passes through a bot, an agent, Orca, a repo, the pilot file, the approval or OMP config. The worker's OMP
holds a capability, not the key.

**Per request.** The broker authorises each request against the capability (5.2), forwards at most one at a time,
adds the key itself, and writes one receipt row: `{capability id, seq, time, wire model, wire effort, HTTP status,
upstream response id, returned model, usage}`. Revoking a capability takes effect on the next request; an in-flight
request is the only thing that can finish after a revoke.

**Logging at the source.** The broker never logs headers or bodies. Vendor error bodies are not relayed to the
worker; they are mapped to fixed local codes, so a vendor message that echoes a credential cannot enter a
transcript.

**What is and is not claimed.** Claimed: the key is not in the worker's memory, environment, config, argv or any
file its user can read. Not claimed: that the key cannot leak. Root, the broker account, the vendor, and a bug in
the broker can expose it; redaction, canaries and expiry reduce exposure and detect some leaks but prove nothing.
What bounds the damage is the vendor hard cap, the key's expiry, and that the key is used for nothing else.

**Revoke.** Stop the broker or delete its key file: every request is refused at once. Revoking at Infistar ends
the key itself. Deleting local state alone is never described as revocation.

**Open (O3).** Creating an OS account and a service needs the owner's admin action; whether that, or a broker on
another host, is acceptable is not assumed. If the key cannot be isolated from the worker's user, the tier parks.

## 10. Requirement 7: lifecycle, and what stays as v9

Unchanged v9 rules: every worker starts through `bin/dispatch`; one writer per worktree; the old writer is fenced
and its exit proven by the execution host; the checkpoint lives outside the repo and is the resume brief;
`--retry-of`, attempt + 1; never back to native mid-task; context is never truncated and the model never lowered.

### 10.1 Start sequence (boundary or handoff)

```
1 identity (7)            fail -> exit 10
2 gate: native / Devin eligibility / Devin proven out (3)      fail -> wait
3 approval + pilot record (4.1, 6.2)                           fail -> wait
4 placement: the worktree id exists in Orca, belongs to the repo, and has no writer other than the one being
  handed off. A NEW child worktree is refused: its path exists only after worker-start.                fail -> wait
5 cap evidence via the broker (6.3)                            fail -> wait
6 grant state none -> reserved (no capability yet)
7 fence the old writer, prove its exit                         fail -> exit 7, state back to none
8 capability issued for a pre-made run_id; state -> granted
9 worker-start on the verified worktree, --retry-of where it applies; launcher uses run_id as the OMP session id
10 Orca receipt must confirm the start and the launched agent and model; else revoke at once, fence, state -> fenced
11 ledger rows as today, plus capability id and approval event
```

### 10.2 End sequence (worker_done, handoff away, stop, expiry, any broker anomaly)

```
1 broker stops accepting requests for the capability (expiry and anomalies do this by themselves)
2 worker-stop; exit proven by the execution host. While the worker may be alive NOTHING is settled or reclaimed.
3 capability revoked; state -> fenced
4 reconcile (10.3); state -> reconciled, or stays fenced with usage unknown
```

Expiry therefore never settles a live worker: it only closes the broker door, and step 2 must still succeed.

### 10.3 Reconciliation

Three records are joined for the attempt:

- broker receipts (authoritative for what was sent): one row per request, keyed by upstream response id;
- the attempt's own transcript: the single session file named by `run_id` inside the per-attempt agent directory,
  so no other session or attempt can be mixed in; rows matched to receipts by response id (V2);
- the vendor's usage for the key: per request if Infistar reports it (I3), otherwise the change in the key's used
  amount, which is attributable only because one attempt runs at a time on a dedicated key.

Per request, never a sum of whatever happens to be present: a receipt without usage, a transcript row without a
receipt, a vendor row without a receipt, or more than one model across the attempt leaves the attempt **unknown**
and blocks the next one. `usage_summary` keeps its current role for run totals but is not the source for spend.

### 10.4 Code touch points for the later implementation (not done here)

`routing.candidates` (third lane, only with approval intent); `quota._route` and evidence origins;
`dispatch` (identity first, sequence 10.1, exit 10); new `conductor_orca/infistar_gate.py` (approval parser, grant
state), broker and launcher as separate small programs, `bin/infistar-reconcile`, `policy-check` rule
`infistar_absent`.

## 11. Requirement 9: test plan

No test contacts `infistar.ai`. The whole suite runs under an **out-of-process network block** (a sandbox or
firewall rule applied to the test runner from outside, not `--offline`), with loopback allowed. The upstream is a
**counting fake transport**: a local server that records every request (method, path, headers present, model,
effort) and returns scripted responses. Tests marked *real OMP* run the installed `omp` binary with an isolated
`HOME` and agent directory against the real broker code and the fake transport. Fixture keys are
`FAKE-INFISTAR-KEY-…`; canaries are unique random strings.

Devin evidence (pure gate tests, usage fixtures):

- **T-01** Devin can serve → Devin; `detail.infistar.considered` false.
- **T-02** Every Devin credential reports limit reached with numbers and a future reset, complete and fresh, all
  other gates pass → Infistar, same model and effort.
- **T-03** One credential exhausted, one usable → Devin.
- **T-04** Exhausted by numbers but the reading is older than the bound → `wait`.
- **T-05** *(rewritten)* `--rate-limited` once, twice, and ten times within the hour, with telemetry showing a
  usable account → `wait`, `devin_evidence_conflict`, every time. No count ever qualifies.
- **T-06** `allowed: false` / `limitReached: true` with no weekly numbers → `wait`, `devin_evidence_no_numbers`.
- **T-07** Pool missing; one known credential missing; two anonymous credentials → `wait`, `devin_state_unknown`.
- **T-08** `omp usage` fails → exit 3; broker fake records zero calls.
- **T-09** Only the weekly reserve or the 5h threshold is reached → rotate or `wait`, `devin_soft_threshold`.
- **T-10** *(rewritten)* (a) forged `--rate-limited` with **complete telemetry showing usable quota** → `wait`;
  (b) forged flag with complete telemetry showing exhaustion → Infistar, and the decision's origin is
  `provider_usage`, not the flag (same result with the flag removed); (c) 401, 403, 5xx, timeout reported any way →
  `wait` with the matching flag.
- **T-11** Native → Infistar directly: Devin ineligible by role, by profile policy, by missing model, by context
  over 272K → never Infistar. Devin eligible and proven out → Infistar.
- **T-12** Native usable while Devin is out → native.

Model at the transport (*real OMP* + broker + counting fake):

- **T-13** Happy path: wire model and effort equal the pilot record; fake returns the same id, a response id and
  usage → receipt rows complete.
- **T-14** Fake returns another model id (body; and mid-stream chunk) → capability revoked, attempt parks,
  `verified` cleared, next request refused locally; fake counter shows no further request.
- **T-15** Request with another model, a lower or missing effort, or an output limit over the record → refused by
  the broker; fake counter unchanged.
- **T-16** Response without an id; without usage; with malformed usage; with a duplicate id → revoke, park, usage
  for the attempt `unknown`.
- **T-17** Context over the pilot window → gate waits or `needs_split`; the level is never lowered; `alternates`
  never offered.
- **T-18** An upstream id containing `/` or `:` round-trips through selector parsing, `family_of`, `vendor_of`,
  ledger and capability binding.

Channel and callers (*real OMP*):

- **T-19** Default OMP (global agent dir) with `infistar/<id>` from the CLI, as a `modelRoles` entry, as a subagent
  model and as a fallback target → "model not found"; fake and broker counters zero.
- **T-20** **Another session in the same cwd** while a capability is active, using the default agent directory →
  no provider, zero broker requests. The same with a different agent directory and other credentials → zero.
- **T-21** Request to the broker with no capability, a random one, an expired one, a revoked one, one bound to
  another worktree id or model → refused; fake counter unchanged.
- **T-22** Capability expires **after** OMP has cached its credential and mid-session → the next request is
  refused at the broker; the worker is fenced before anything is settled (T-34).
- **T-23** Catalogue refresh, endpoint fingerprint and thinking probes from the isolated OMP → none reaches the
  fake (config has `type` and thinking format; broker drops the rest). Run once with those config lines removed to
  prove the broker alone blocks them.
- **T-24** Inside the attempt: provider error, 429 and 5xx from the fake → no model switch, no other provider
  contacted (isolated dir has no credential; env has no provider key); attempt parks.
- **T-25** `policy-check`: `infistar` in any profile, chain key (exact, glob, `*`), chain target, role or tracked
  config → error `infistar_absent`.
- **T-45** Caller binding: a same-user process outside the launcher's process tree presents the valid capability →
  refused. If the transport cannot identify the caller, the test is recorded as *not provable* and O4 stays open.

Profile:

- **T-26** *(rewritten)* For each company profile (playpark, smartosc, pixelforge, studio, a PoC profile): any
  Infistar intent (approval flag, selector in target / receipt / `task.json`, handoff row, direct capability
  request) → **exit 10**; cap never read, grant state untouched, zero broker and fake requests, zero Orca starts.
  The same profiles without Infistar intent → today's result and exit, byte-identical decision JSON.
- **T-27** Personal profile but: repo not in the profile; another worktree id; worktree id matches while cwd is a
  company path; cwd is the pilot path while the worktree id is another → exit 10 in the first two and the last,
  allowed in the third (cwd is ignored both ways).
- **T-28** `dispatch` bypassed: a capability request sent straight to the broker with a non-pilot tuple → refused.

Cost and approval:

- **T-29** Approval comment: empty; not by the owner; missing a field; expired; another key id; another worktree;
  another model; two conflicting approvals → `wait`, `infistar_approval_invalid`.
- **T-30** **Upstream cap larger than the approval** (wallet 100, approved 5); another currency; top-up on; overage
  possible; key expiry after the approval's → `wait` with the flag of 6.3.
- **T-31** Cap reading: missing, malformed, 401, 403, 5xx, timeout → `wait`, `infistar_cap_evidence_missing`.
- **T-32** **Concurrency**: two dispatches race → one `reserved`, the other waits. One capability, N parallel
  requests from the worker (and subagents) → the broker forwards one at a time; fake never sees two in flight.
- **T-33** `session.maxCost` reached → attempt stops and parks; no retry elsewhere. With `maxCost` removed the
  broker and cap rules still hold (it is advisory).

Lifecycle:

- **T-34** Expiry, anomaly and `worker_done`: stop is proven **before** revoke-and-settle; with a fake Orca that
  cannot prove the exit, state stays `granted`, nothing is reclaimed, exit 7.
- **T-35** Reserve succeeds, fence fails → no capability was ever issued; state back to `none`.
- **T-36** Orca receipt does not confirm, or confirms another model → capability revoked before any request.
- **T-37** Placement: a request that needs a new child worktree → `wait`; a worktree id unknown to Orca or with a
  foreign writer → `wait`.
- **T-38** Reconcile: all three records match → `reconciled`, spend = vendor number. Receipt without usage;
  transcript row without receipt; vendor row without receipt; two models in the attempt; a second session file in
  the directory → `unknown`, next attempt blocked. Reconcile twice → one ledger row.
- **T-39** *(rewritten, real OMP)* GPT lane Codex → Devin → Infistar and Claude lane Claude Code → Devin → Infistar
  with a fake Orca: fence, exit proof, checkpoint, `--retry-of`, attempt + 1, ledger rows, hook flags on the first
  handoff row only.
- **T-40** Mid-task on Infistar with native recovered → continue; next boundary → native, no capability issued.
- **T-41** `--dry-run`: no cap read, no state, no capability, no agent directory, no notice.

Secrets (*real OMP*, canary key in the broker, canary capability, canary in the synthetic prompt):

- **T-42** *(rewritten)* The launcher runs for real and builds the isolated agent directory; the test then drives
  an actual request through OMP → broker → fake, and asserts from the **fake's counter and the external network
  block's log** (not from config listing) that the only connections are loopback, that no request left before the
  capability was issued, and that with the broker stopped or the capability withheld exactly zero requests reach
  the fake.
- **T-43** Key canary: absent from the worker's environment, argv, agent directory, transcript, stdout, stderr,
  ledger, grant state, checkpoints, receipts, `otel.log`, the OTLP payload **before** the Collector and the
  exported payload **after** it. Run for the success path and for each failure path: vendor 401 whose body echoes
  the key, 5xx, timeout, malformed stream, broker crash, worker killed.
- **T-44** Capability canary and prompt canary: same sinks. The capability may appear only in the per-attempt
  agent directory; the prompt canary may appear only in the transcript and the fake's request body. A failing
  case is reported as a leak; a passing run is reported as "not found in these sinks", never as "cannot leak".
- **T-46** Every tracked file that mentions `infistar` contains no key-shaped value other than the fixture literal.

## 12. Requirement 10: rollout

| Step | Who | What | Exit condition |
| --- | --- | --- | --- |
| 0 | reviewer (other family) | review this design (round 2) | approved or sent back |
| 1 Answers | owner | section 13; the blocking ones decide whether the pilot can exist at all | I1 to I3, O1 to O3 answered |
| 2 Offline build | worker via `bin/dispatch` | gate changes, broker, launcher, reconcile; section 11 green under the network block; no key, no vendor call | cross-family review passed; PR not merged without the owner |
| 3 Smoke key | owner | a dedicated key or wallet with a hard cap equal to the smoke amount, no top-up, an expiry; installed for the broker account by the owner; a smoke approval comment (6.2) on a scratch item | broker reports cap ≤ approval, top-up off, expiry set |
| 4 **One gated smoke** | owner watching | one attempt through the full gate (no direct `omp` call): scratch personal repo, **synthetic** content only, isolated agent directory, the pilot model and effort, broker forwarding only the completion route, all other egress from the attempt blocked from outside the process. The cap, the approval (`purpose=smoke`) and the pilot record exist before this step, so no request is made ahead of its limits. | the broker's receipts show the exact id returned, effort accepted, usage per request |
| 5 Reconcile | owner | reconcile the smoke (10.3); compare vendor-reported use with the receipts; fill `verified` only if they match | state `reconciled`; mismatch → stop, key revoked |
| 6 Grant `personal` | owner | a new approval for the real worktree and amount; first tasks watched | each attempt reconciled before the next |
| Roll back | owner | delete the pilot file or let the approval expire; stop the broker; revoke the key at Infistar | the gate returns `wait` exactly as before this design |

Step 4 is the first time any byte reaches `infistar.ai`, and it goes through the same gate, capability and broker
as a real attempt. Nothing is registered in global OMP at any step, so there is nothing to fingerprint or probe.

## 13. Open questions (blocking unless marked)

Facts only Infistar can give:

- **I1. Hard cap.** Can one dedicated key or wallet have a hard spend limit with no overage and no auto top-up, and
  an expiry? Does the key have a non-secret id? Can cap, used amount, top-up state and expiry be read through an
  API with that key? Without a provable hard cap the tier stays parked.
- **I2. The pilot model.** Exact model id (does it contain `/` or `:`), endpoint shape (OpenAI-compatible or
  Anthropic-style), the request field and value for the chosen effort, context window, maximum output, and whether
  the response (streamed and not) always carries the model id.
- **I3. Usage.** Does every response carry a response id and usage (also when streamed)? Is there per-request
  usage or only a running total per key?
- **I4. Data terms** *(not blocking the smoke; blocking step 6)*. Does Infistar store or train on prompts?

Decisions and facts only the owner can give:

- **O1. Pilot choice.** Which model and effort, which personal worktree (Orca id), and the amount, currency and
  expiry for the smoke and for the pilot.
- **O2. Launch channel.** May an Orca agent be registered whose command is the launcher (or will Orca gain a
  per-launch hook)? Without one the capability cannot reach a worker.
- **O3. Broker identity.** Is a dedicated OS account and local service (admin install) acceptable, or should the
  broker run on another host?
- **O4. Caller binding** *(only if T-45 is not provable)*. May the pilot run when a same-user process could reuse
  an attempt's capability within that attempt's bounds?
- **O5. Cap proof** *(only if I1 has no API)*. Is an owner attestation, or a deliberate cap-hit test that spends
  the whole smoke amount, acceptable evidence? The default is park.

To verify offline during step 2 (no one needs to answer):

- **V1.** Whether `omp usage --json` gives, for every Devin credential, numeric windows with reset times and the
  models they cover. If it does not, Devin can never be proven out and the tier never triggers.
- **V2.** Whether the OMP transcript records the upstream response id; if not, receipts are matched by order within
  the single-session directory and any count difference is `unknown`.
- **V3.** Whether `PI_CODING_AGENT_DIR` isolates models, settings, credentials and sessions completely in 19.4.7.

Closed since revision 1: the 429 rule (dropped), reviewer roles on Infistar (never), reserve before paid credit
(provider exhaustion only), scope of "personal" (the one tuple of section 7), Keychain custody (replaced by O3).

## 14. Residual risks

- A gateway can serve another model while returning the requested id. No check here detects that.
- The hard cap is the vendor's promise. If the vendor's cap or its reporting is wrong, local checks cannot correct
  it; the dedicated key and its expiry limit the exposure.
- One request in flight can complete after a revoke or past an advisory stop; the hard cap still applies to it.
- The key can leak through root, the broker account, a broker bug or the vendor. Tests show absence in named sinks
  only.
- A same-user process may be able to reuse a capability within one attempt's bounds if caller binding is not
  provable (O4).
- The broker is new code in the request path; a broker fault parks the tier (fail closed) but can also end a
  healthy attempt.
- OMP facts come from the 19.4.7 bundled docs; an OMP upgrade is a deliberate step followed by T-19 to T-24, T-42.

## 15. Alternatives considered

- **`infistar` in `retry.fallbackChains`, or as a global provider with a gated key helper** (revision 1). Rejected:
  OMP has paths that never pass the gate (CLI, roles, subagents, catalogue refresh, probes), and a helper's output
  is cached and readable by the worker's user.
- **Per-dispatch `<worktree>/.omp/config.yml`.** Rejected: a repo-side config edit, bound to cwd, visible to every
  process in the worktree.
- **Local budget with reservations as the cap.** Rejected as a guarantee: estimates only. Kept as nothing more
  than the one-at-a-time grant state.
- **Caller-side 429 counting.** Rejected: no provider evidence.
- **Postponed, not rejected:** more than one model, worktree or concurrent attempt; automatic notices to Nho;
  reviewers on Infistar.
