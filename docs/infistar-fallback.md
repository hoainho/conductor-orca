# Design: Infistar as the third fallback tier (item 237), minimal pilot

Status: **design only, revision 4** (revision 2 answered the cross-vendor review of `028fb8a`, round 1 of 3;
revision 3 applied the owner's answers in owner event `e4998`; revision 4 answers the re-review of `b27079e`,
round 2 of 3). No code, no live config, no network call and no real key were used to write this. Base:
`hoainho/conductor-v9` @ `d5e163a`.

Order after this design: **Native → Devin (same model) → Infistar (same model)**. Infistar is paid credit from a
prepaid wallet. The feature is one pilot, and it claims no guarantee it cannot prove.

**Live use is DISABLED** until the wallet is verified as a hard limit (6.2). Offline work and tests continue.
Revision 4 changes offline contracts only: what the gate, the grant step, the broker, the launcher and the fake
tests must do. It asks for no key and no vendor call.

## 0. What changed

### 0.1 Revision 4: the re-review of `b27079e`

| Re-review item | Verdict | What this revision does | Section |
| --- | --- | --- | --- |
| 2 Exact model | FAIL | A streamed response is proven only by at least one model id that the gateway returned, with every id seen equal to the pilot id. A response id or usage is never a model id. No model id by the end of the body or stream → nothing relayed, revoke, clear `verified`, park. | 4.2, T-14, T-51 |
| 3 Only the gate selects it | FAIL | One result for a caller that is not proven: refused, nothing forwarded. The owner exception is removed; if the platform or transport cannot prove the caller, the pilot is not enabled. Granting (issue, activate, revoke) is a separate authority from using: the broker takes grant commands only from the trusted grant step, and every bound value comes from a record that step reads itself, never from what a caller states. | 5.2, 5.3, 7, T-21, T-28, T-45 |
| 4 Cost | FAIL | The smoke, a 402 and a drained wallet are not evidence of the hard limit. Only vendor evidence for this wallet counts, and it must cover requests in flight, no negative balance or debt, no auto top-up and no automatic charge. Anything else → `wait`, zero requests, also with `stage: smoke`. No per-key cap returns. | 6.2, T-30 |
| 7 Lifecycle | FAIL | A capability is issued `pending` and forwards nothing. It becomes `active` only after the Orca receipt matches on dispatch, attempt, session, placement, agent and model. The opening balance is read under the lock and the lock is held to the closing balance. The broker writes `(attempt, seq, pending)` durably **before** it sends; an entry that never settled is `unknown`, keeps the lock and is never resent, also after a restart. | 9, 10, T-36, T-52, T-53 |
| 9 Tests | FAIL | (a) A parallel request is refused locally, not queued; only the same tuple contends for the lock, another worktree is exit 10. (b) Probes are not classified by route: activation is refused unless `type` and the thinking controls are pinned and checked. (c) A balance change alone attributes nothing: a foreign spender is detected only from transaction data or an independent amount, otherwise the result is `unknown`. | 5.2, 6.4, 10.3, T-23, T-32, T-50 |
| 10 Rollout | FAIL | The wallet evidence comes before the smoke and never from it. The smoke proves the model and the receipts only. | 12 |
| 1, 5, 6, 8 | PASS | Unchanged in substance (section 9 gains the journal that item 7 needs). The two flagged choices passed and are kept: `not_reported` when only the amount is missing, and park without resend after 429. | 3, 7, 8, 9, 6.5 |

### 0.2 Revision 3: the owner's answers (`e4998`)

| Owner answer | What this revision does | Section |
| --- | --- | --- |
| No per-key spending cap exists. Use Infistar freely, like Devin, until the prepaid wallet runs out. | The per-key hard cap is gone. The limit is the **prepaid wallet balance**, and it counts only if the vendor is verified to stop at zero: no negative balance, no debt, no auto top-up, no payment method that can be charged automatically. Not verified → live stays disabled. | 6.1, 6.2 |
| Same | The owner approval with amount, currency, expiry and key id is removed. The approval is the standing one: "use the wallet until it is empty". | 6.3 |
| Same | When the wallet is empty the tier parks. The system never tops up and never switches to another paid API or key. | 6.5 |
| Per-request usage, response id and a balance API: unknown. | They stay open questions. The gap is stated: a 402 on an empty wallet is documented, but nothing proves that a request already in flight cannot overspend. | 6.2, 13 |
| (task) | One Infistar attempt at a time under one lock, so two attempts never spend the same balance. A request that may have been charged is never resent blindly. Missing or zero balance, 402 and 429 each have one defined result. | 6.4, 6.5 |

Everything else from revision 2 is kept: personal only, the same verified model, Devin really out, v9 dispatch and
checkpoint, no global OMP fallback, and a key that arrives only through a new secure channel (section 9).

### 0.3 Revision 2: the review of `028fb8a`

| Review item | Verdict | What this revision does | Section |
| --- | --- | --- | --- |
| 1 Devin "proven out" | FAIL | Only provider-reported quota numbers count, for the exact model and every usable credential, with a time bound. The two-429 rule is gone; `--rate-limited` never qualifies; `allowed:false` without numbers is unknown. Devin eligibility is checked on every path. | 3 |
| 2 Exact model | FAIL | Proof moves to the transport: the broker checks model and effort on the wire and the id the gateway returns, per request. Missing or different → revoke and park. | 4 |
| 3 Only the gate selects it | FAIL | No `infistar` provider in global or repo OMP config. A broker serves only a capability the gate issued for one dispatch attempt, profile, worktree and model. No capability → refused. | 5 |
| 4 Cost | FAIL | *(superseded by 0.2, then 0.1)* The limit is the prepaid wallet, valid only if verified as a hard limit. `session.maxCost` is advisory. No evidence → live disabled. | 6 |
| 5 Personal only | FAIL | One refusal: exit 10 before reserve, start or egress. Identity = profile + canonical repo + Orca worktree id. cwd is never identity. | 7 |
| 6 Independence | PASS | Unchanged. | 8 |
| 7 Lifecycle | FAIL | Placement verified before start (one known worktree). Reserve, then fence, then grant. Receipt → session → per-request usage. Unknown stays unknown. Stop confirmed before anything is reclaimed. | 10 |
| 8 Key custody | FAIL | The key lives with a broker under an OS identity the worker cannot read. Authorisation and revocation are per request. No "no leak" claim. | 9 |
| 9 Tests | FAIL | T-05, T-10, T-26, T-39, T-42 rewritten; the reviewer's cases added. | 11 |
| 10 Rollout | FAIL | One gated smoke with synthetic data, a new key on the verified wallet, isolated config, probes blocked, reconcile before `personal` is granted. | 12 |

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
shape, how effort is sent, billing, usage reporting, a balance API. The givens are `https://infistar.ai/v1` and the
owner's answers in `e4998`: there is no per-key spending cap, and the money is a prepaid wallet. The task brief
also reports that Infistar's documentation mentions HTTP 402 when the wallet is empty; this design did not read
that documentation and treats the 402 as reported, not proven. Every such value is a placeholder tied to an open
question in section 13. While any blocking question is open, the gate parks.

## 2. The pilot, and the decisions

Pilot scope (anything outside it is refused or parked, not approximated):

- **one** model and **one** effort level, verified in the smoke (section 12);
- **one** personal worktree, named by its Orca worktree id in the owner's pilot file;
- **one** attempt at a time under one lock; a second Infistar attempt waits until the first is reconciled (6.4);
- **one** prepaid wallet, used by this pilot and nothing else, never topped up by the system, reached with one new
  key that only the broker holds;
- writer roles only; review, verify and security never run on Infistar (section 8).

Decisions:

1. The pilot is off unless the owner file `~/.conductor/infistar-pilot.json` exists, names the standing approval
   (6.3) and records the wallet verification (6.2). There is no routing-table row and no policy-profile edit.
2. Infistar is never a provider in global or repo OMP config. The worker reaches it only through a **broker** that
   holds the key under another OS identity and serves only a capability that the trusted grant step issued and
   activated, to a caller the kernel proves is part of that run (sections 5 and 9).
3. Devin is "proven out" only by provider-reported quota numbers (section 3).
4. The prepaid wallet balance is the money limit, and only a verified one. Local numbers decide when to park, never
   when it is safe to spend.
5. Missing, stale or conflicting evidence of any kind is **park** (`wait`, dispatch exit 5), never Infistar.
6. An empty wallet is the end of the tier, not a trigger: no top-up, no other paid API, no other key.

Blocking prerequisites, all open (section 13): the wallet verified as a hard limit (W1, W2), response id and usage
per request (W3), the exact model facts (W4), a launch channel for an isolated OMP config (O2), an OS identity for
the broker and the grant step (O3), proof of the caller on the transport OMP uses (V4), and the grant step's own
reading of the Orca receipt (V5).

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
{ "schema": 1, "model_key": "<table key, e.g. gpt-6.2-sol>", "upstream_id": "<EXACT id, W4>",
  "effort": "<one level>", "effort_wire": {"field": "<W4>", "value": "<W4>"},
  "api": "<openai-completions | anthropic-messages, W4>",
  "omp": {"type": "<W4>", "thinking_format": "<W4>", "reasoning_disable_mode": "<W4>"},
  "context_tokens": 0, "max_output_tokens": 0,
  "worktree_id": "<Orca worktree id>", "repo": "<canonical repo>",
  "approval": {"event": "e4998", "scope": "wallet-until-empty"},
  "wallet": {"ref": "<the owner's label for the wallet; not a key>",
             "hard_limit_verified": {"date": null, "evidence": []}},
  "stage": "<smoke | pilot>",
  "verified": {"date": null, "smoke_ref": null}, "devin_evidence_max_age_s": 120 }
```

The file holds no key, no balance and no amount. `context_tokens: 0`, a null `verified.date`, a wallet record that
does not meet 6.2, an empty `omp` pin or any other empty field means "not a candidate". Only the reconciled smoke
fills `verified`; the one exception is the smoke itself: with `stage: "smoke"` the gate admits exactly one attempt
on a null `verified.date`, and never a second (6.3). That exception covers `verified` only. The wallet record is
never relaxed, for the smoke or for anything else (6.2). `alternates` of the model key are never used, the level is
never lowered, and a request whose context exceeds `min(context_tokens, native limit)` waits or is `needs_split`,
exactly as today.

### 4.2 What the broker checks on every request

The broker (section 9) is the only process that talks to `infistar.ai`, so it sees the real request and response.

| Check | Rule | On failure |
| --- | --- | --- |
| method and path | only the one completion route of `api` is ever forwarded; every other method or path (`GET /models`, a fingerprint route) is answered locally. This is a route filter and nothing more: a probe that is a completion on the same route looks like a valid request and is **not** recognised here (5.2, "Config pins") | local 404, counted |
| model on the wire | request `model` equals `upstream_id` byte for byte | refuse, revoke, park (`infistar_wire_model_mismatch`) |
| effort on the wire | `effort_wire.field` is present and equals `effort_wire.value` | refuse, revoke, park (`infistar_wire_effort_mismatch`) |
| output limit | requested max output ≤ `max_output_tokens` | refuse, revoke, park |
| returned model | **proven** for this response by the rule below | revoke, park, clear `verified` (`infistar_model_mismatch`, or `infistar_model_unproven` when no id was returned) |
| response id and usage | both present and well-formed in the gateway's response (for a stream: by its end). They are separate fields and never stand in for the model id | revoke, park (`infistar_receipt_incomplete`); usage for that request is **unknown** |

**Model proof, per response.** A *returned model id* is the value of the model field at the one place the `api`
shape defines for it in a response (for example the top-level `model` of a body or of a stream chunk; the exact
place is confirmed under W4 and fixed in the broker per `api`).

- **Body (not streamed).** The field is present, is a non-empty string and equals `upstream_id` byte for byte.
- **Stream.** The broker reads the field from every chunk that carries it. Proof needs **both**: at least one
  returned model id, and every returned model id equal to `upstream_id`. A chunk without the field is acceptable
  only in a stream that has at least one chunk with it.
- **Not a model id:** the response id, usage, a header, the model the request named, the transcript's
  `message.model`. A stream whose chunks all lack the field is **unproven**, even with a response id and complete
  usage. "Every chunk that has a model matches" is true of such a stream and proves nothing.
- **Nothing is relayed before proof.** The broker holds a response back until it has seen the first matching id;
  only then does it relay to the worker. A stream that ends (normally, cut, or by timeout) with no returned model id
  was never relayed. A non-matching id stops the relay at that chunk.

| Seen by the end of the response | `model_proof` | Result |
| --- | --- | --- |
| at least one id, all equal to `upstream_id` | `proven` | relayed |
| any id that differs (first chunk or later) | `mismatch` | fixed local error; revoke, clear `verified`, park (`infistar_model_mismatch`) |
| no id at all | `absent` | fixed local error; revoke, clear `verified`, park (`infistar_model_unproven`) |

In the last two cases the request was still sent and may have been charged. The broker stops relaying but reads
the upstream response to its end, so the journal entry (section 9) settles with the response id and usage if the
gateway sent them, and is `unknown` if it did not.

The broker never rewrites a request to make it pass. `gen_ai.response.model` and the transcript's `message.model`
are still recorded, but only as a cross-check against the broker's receipt rows; they prove nothing on their own.

Limit, stated plainly: a gateway that serves another model while returning the requested id cannot be detected by
any metadata check (residual risk, section 14).

### 4.3 Selector

The worker is started with `infistar/<upstream_id>:<effort>`. The provider name `infistar` exists only inside the
isolated per-attempt config (5.2). `route_decision.SELECTOR_PATTERN` does not accept an id with `/` or `:`; if the
pilot id has one, selector parsing is extended and tested rather than the model renamed (W4).

## 5. Requirement 3: reachable only through the gate

### 5.1 Nothing to select in normal OMP

No `infistar` provider, key, chain entry or role is written to `~/.omp/agent/`, to any repo, or to any worktree.
An OMP process started any other way (CLI, another session in the same cwd, a subagent, a `modelRoles` entry, a
context promotion, a catalogue refresh) has no such provider: an `infistar/…` selector fails with
`Model "…" not found`, and nothing is sent anywhere. `bin/policy-check` gains rule `infistar_absent`: error if any
profile, chain key, chain target, role or tracked config names provider `infistar`.

### 5.2 The channel: who may grant, and who may use

A **capability** is a random single-use token. The broker holds one key and has at most **one live capability at a
time**, whatever the task (6.4). Two authorities exist, on two channels of the broker, and holding one never gives
the other:

| Authority | Channel | Peer the broker accepts | What it can do |
| --- | --- | --- | --- |
| **grant** | control channel | the trusted grant step, and nobody else | issue a capability as `pending`, activate it, revoke it, read the balance, reconcile |
| **use** | data channel | a process the kernel proves is part of the granted run | send completion requests under an `active` capability, and nothing else |

A capability can never be issued, activated, extended or renewed over the data channel, by its holder or by
anyone. A new attempt needs a new gate decision.

**The trusted grant step.** A fixed program, `infistar-grant`, that the owner installs in the same admin step as
the broker (O3). The worker's user cannot write it and cannot assume the identity it runs under: it runs under the
broker account, entered through one owner-installed rule that allows exactly this program, with no caller-chosen
program, library path or environment. The control channel is reachable only by that identity, and the broker also
checks the kernel-reported peer of every control connection. Every process that runs as the owner's login user is
a **caller**: `bin/dispatch`, a worker, a subagent, a script, another session. A caller can only *ask* the grant
step. It cannot reach the control channel, and holding a capability gives a worker no more than any other caller.

**Nothing a caller states is bound.** From a caller the grant step takes labels (task id, attempt number, the
approval event id), the decision record of section 3 and the wish to start. Everything a capability binds, and
everything that activates it, comes from a record the grant step reads itself:

| Value | Source, read by the grant step itself |
| --- | --- |
| profile, canonical repo, Orca worktree id, `upstream_id`, effort, `effort_wire`, limits, `omp` pins | the pilot file (the owner gives the broker account read access to that one file) |
| `run_id`, the capability token, `seq`, `not_before`, `activate_by`, `expires_at` | generated by the broker |
| the launcher process: pid, start time, executable | the kernel, when the launcher registers (below) |
| the start: Orca dispatch id, attempt, session, placement, agent, model | the Orca receipt, read from Orca by the grant step (10.1; V5) |
| the requesting user | the kernel-reported user of the caller |

A request that states a profile, repo, worktree id or model is compared with the pilot file, and any difference is
refused (section 7). Stating the right values grants nothing: they are never the source. The grant step also
applies the rule of 3.2 again to the decision record it is handed (fresh, complete, numeric, no conflict) and
refuses a request without one; it cannot re-fetch the Devin reading, because it holds no Devin credential (limit,
section 14). If the grant step cannot read one of the records in the table itself, it issues and activates nothing
(`wait`, `infistar_grant_unprovable`). It never falls back to the caller's word.

**The launcher and its registration.** The launcher (O2) is an owner-installed program too, and the worker's user
cannot write it. Orca starts it as the worker's agent command. It then:

1. registers with the broker. The broker takes the peer's pid, start time and executable from the kernel, and
   accepts **one** registration per capability, only from the installed launcher executable and only while the
   capability is `pending`. Nothing the launcher sends identifies it. The capability and `run_id` are handed to
   the registered launcher on that connection; they never pass through `dispatch`;
2. builds a per-attempt OMP agent directory outside every repo (0700; `PI_CODING_AGENT_DIR` points at it) that
   contains only:
   - one provider `infistar` whose `baseUrl` is the broker's data channel, with `type`, the thinking format and the
     reasoning-disable mode set to the `omp` pins of the pilot file, and no `discovery`;
   - that one model; every `modelRoles` entry unset or equal to it; `retry.modelFallback: false`; no fallback
     chains; `session.maxCost` as an advisory stop;
   - the capability as the provider credential; **no** other credential, and provider key variables removed from
     the child environment;
3. reports the digest of that provider config to the broker;
4. **waits**. It starts OMP, with `run_id` as the session id, only after the broker reports the capability
   `active` (10.1). If the capability is revoked first, the launcher exits and OMP never starts.

So inside the attempt there is exactly one model and nowhere to fall back to; outside it there is no provider.

**Config pins, checked before activation.** OMP's fingerprint requests are `GET`s and the route filter of 4.2
answers them locally. A thinking probe is different: it is a small real completion on the completion route, and on
the wire it can be the same as a valid request. The broker therefore does **not** claim to tell a probe from a
request by its path. What stops probes is that OMP is never started on a config that would send them: the grant
step computes the provider config from the pilot file and activates only if the digest the launcher reported is
equal. An empty `omp` pin in the pilot file, a config without `type`, without the thinking format or without the
reasoning-disable mode, a `discovery` entry, or any other difference → no activation, the `pending` capability is
revoked (`infistar_config_unpinned`), and nothing is forwarded. If the config is changed after activation and a
probe-shaped completion arrives that passes every wire check of 4.2, the broker forwards it like any request: it is
one journaled request under the one-in-flight rule, it has no transcript row, and the attempt reconciles as
`unknown` (10.3). That case is detected afterwards, not prevented.

**Use: the checks on every request of the data channel**, in this order. Each failure is a fixed local error and
nothing is forwarded:

| # | Check | On failure |
| --- | --- | --- |
| 1 | **Caller proven.** The broker reads the pid of the connection's peer from the kernel and follows kernel parent links to the registered launcher, comparing start times so that a reused pid does not match. Proven means: the registered launcher or a live descendant of it | `infistar_caller_unproven`. If the request carried a live capability, that capability has left the run: revoke, park |
| 2 | capability known, not expired, not revoked | refused |
| 3 | capability `active` | `infistar_not_active`; revoke, park. A correct launcher starts OMP only after activation, so this is an anomaly |
| 4 | no other request in flight on the capability | `infistar_request_busy`. The request in flight continues. The refused one is not queued, not held and not sent later |
| 5 | the wire checks of 4.2 | as in 4.2 |

"Not proven" is one case with one result: the kernel gives no identity for the connection, the process is outside
the launcher's tree, it was reparented away from the tree, the launcher is dead or was never registered, or the
identity is offered in a header, a field, the environment or the capability itself (ignored). There is no owner
decision, stage, flag or override that lets such a caller through.

**If the caller cannot be proven on this platform or transport, the pilot is not enabled.** Before it issues, the
grant step makes the broker test itself on the data transport OMP will use: it must obtain the kernel-reported
peer of a test connection and tell a process inside a test tree from one outside it. Not supported, or the test
fails → `wait`, `infistar_caller_unprovable`, no capability. This is a property of the install, checked on every
issue. Whether it holds for the transport OMP supports is verified offline (V4, T-45).

**Open, blocking (O2).** Orca `worker-start` takes no per-launch environment or command, so today nothing can put
the launcher in the worker's launch path. The pilot needs one of: an owner-registered Orca agent whose command is
the launcher, or launcher support in Orca. Until then the capability cannot reach a worker and the tier stays
parked; the design does not fall back to a worktree config file.

### 5.3 Who can produce the selector

Only `routing.candidates` → `quota.decide` → `dispatch`, and only when `dispatch` was called with
`--infistar-approval <owner event id>` (6.3). `model-route`, Jev, `task.json`, `bin/pick` and route receipts cannot
name it. `quota-gate` run by hand can print the decision; it reaches no channel of the broker.

A caller that asks the grant step without going through `dispatch` is treated as any caller (5.2): at most it
gets a `pending` capability for the pilot tuple, which forwards nothing and becomes `active` only for a start that
Orca confirms, on the pinned config, for the registered launcher.

## 6. Requirement 4: credit and cost guard

### 6.1 What limits what

| Layer | Role |
| --- | --- |
| Prepaid wallet balance, verified as a hard limit (6.2) | **The only money limit.** There is no per-key cap. Without the verification, live use is disabled (`infistar_wallet_unverified`). |
| One lock, one live capability, one request in flight (6.4) | several attempts can never spend the same balance; the most a fault or an overshoot can cost is one request |
| Broker: a durable journal entry before every send, a receipt after it, revoke on any anomaly, no resend (6.5, 9) | no request is ever lost from the record; a request that may have been charged is never sent twice |
| Local grant state and `session.maxCost` | advisory: they decide when to stop early or park, never that spending is safe |

### 6.2 The wallet as a hard limit: what must be verified, and by what evidence

The wallet balance is a limit only if **all five** hold for the wallet the pilot key spends from:

1. the vendor refuses a new request when the balance has reached zero;
2. a request already in flight (accepted while the balance was positive, long or streamed) cannot take the balance
   below zero, or what it uses past zero is neither charged nor owed;
3. the balance cannot go negative, and no debt or postpaid amount can arise;
4. auto top-up is off for this wallet;
5. nothing is charged automatically: no payment method that the vendor can charge by itself, and no automatic
   deduction from another balance.

**What is not evidence.** Infistar's documentation is reported to return HTTP 402 when the wallet is empty. That
covers a request that arrives at an empty wallet, which is condition 1 at most. It says nothing about a request in
flight, about a negative balance or debt, about top-up or about automatic charges. So none of these proves the
limit, alone or together:

- a 402, whether documented, reported in a brief or observed;
- a balance that reads zero, or "not negative", after a 402;
- a wallet that was run to zero during a smoke or an attempt;
- any other result of the smoke, and any local inference.

One drained wallet shows one case, and a request that finished below zero can still appear later as an amount
owed. Revision 3 accepted an observed drain as evidence. That is removed: it proved too little, and it needed the
smoke to run before the limit that the smoke itself depends on.

**Evidence that counts** comes from the vendor, is about this wallet, and is recorded by the owner (never by an
agent) in `wallet.hard_limit_verified.evidence`, as items of this shape:

`{"condition": "<name>", "source": "vendor_statement | vendor_account_state", "wallet_ref": "<equal to wallet.ref>",
"ref": "<where the owner keeps it>", "obtained": "<date>"}`

| Condition | `condition` | Source that counts |
| --- | --- | --- |
| 1 | `stops_at_zero` | `vendor_statement`: the vendor's written terms or documentation that apply to this wallet, or a support reply about it |
| 2 | `in_flight_bounded` | `vendor_statement` that names requests in flight. A general "402 when empty" line is condition 1 only |
| 3 | `no_negative_no_debt` | `vendor_statement` |
| 4 | `no_auto_topup` | `vendor_account_state`: the state of this wallet as the vendor shows it, read through an API if one exists (W3), otherwise read by the owner in the vendor's account settings; or a `vendor_statement` about this wallet |
| 5 | `no_auto_charge` | the same two sources as condition 4 |

What the gate checks (the record, not the truth of it; the owner vouches for the content by writing it):

- `wallet.ref` and `hard_limit_verified.date` are set;
- each of the five conditions has at least one item with a source that counts for it, a `wallet_ref` equal to
  `wallet.ref`, and a non-empty `ref` and `obtained`;
- an item with any other source (`smoke`, `observed_402`, `observed_drain`, `task_brief`, `local_inference`, or a
  value the gate does not know) counts for nothing, and so does an item whose `ref` is a smoke or attempt record;
- `verified.smoke_ref`, the grant state and the journal are never read as wallet evidence.

If any condition is missing, unknown or false: **live stays DISABLED**. The gate returns `wait`,
`infistar_wallet_unverified`, no capability is issued and no byte goes to `infistar.ai`. This holds with
`stage: "smoke"` exactly as with `stage: "pilot"`: the smoke is an attempt like any other for this rule, so a
fixture that has only a 402 or only smoke results produces zero requests. There is no per-key cap in this design
and none is brought back as a substitute.

**An observation can disprove, never prove.** A balance below zero, or a balance that rose while the lock was held
(a top-up), sets the latch `wallet_disproved`: `wait`, `infistar_wallet_unverified`, until the owner has verified
again and cleared the latch.

Running one request at a time (6.4) keeps the possible overshoot to one request, at most the price of
`context_tokens` in and `max_output_tokens` out. That is a bound on a fault, not a replacement for condition 2.

Offline work continues while live is disabled: the gate changes, the grant step, the broker, the launcher and the
whole of section 11 are built and tested against the fake transport. Nobody works around a disabled tier by
topping up, by adding a payment method or by using another API.

### 6.3 The approval

The owner's approval is standing, from owner event `e4998`: use Infistar like Devin until the prepaid wallet is
empty. There is no amount, no currency, no expiry and no key id to approve, and no per-task approval comment.

The gate still requires, before anything else in this section:

- `approval.event` in the pilot file names an owner event that exists (the existing owner-event check), and
  `dispatch` was called with `--infistar-approval` carrying the same id. The flag is the caller's explicit intent,
  not a new approval;
- `approval.scope` is `wallet-until-empty`;
- `stage` is `pilot` with a filled `verified`, or `smoke` with a null `verified.date` and no earlier Infistar
  attempt in the grant state. The smoke stage allows exactly one attempt.

A missing or different event id, another scope, or a second attempt under `smoke` → `wait`,
`infistar_approval_invalid`. The approval covers the one wallet, the one worktree and the one model of the pilot
file. It does not cover a top-up, another wallet, another key or another vendor.

### 6.4 One attempt at a time

Two attempts that run together would both see the same balance and both spend it. So there is one lock for the
whole machine, and the pilot key exists on one broker on one host.

Grant state: `none → reserved → pending → active → fenced → reconciled`, plus the latches `wallet_empty` and
`wallet_disproved`. The lock, the state and the latches are kept by the grant step next to the broker's journal,
where the worker's user cannot write them. `~/.conductor/infistar-grant.json` (0600) is a mirror that `dispatch`
and the owner read; it is never the source, and a mirror that disagrees with the journal is `wait`,
`infistar_unreconciled`. A latch is cleared only by the owner, with the admin right that installed the broker,
never through the grant step.

| State | Capability | What the broker forwards |
| --- | --- | --- |
| `none`, `reserved` | none | nothing |
| `pending` | issued, not active | nothing: every request is refused locally (5.2) |
| `active` | active | one request at a time, from a proven caller of the run |
| `fenced`, `reconciled` | revoked | nothing |

- `reserved`: the gate passed and the lock is taken; no capability exists yet. A second dispatch **with the same
  pilot tuple**, from the same task, another task or another session, sees the lock and waits (`infistar_busy`). A
  dispatch from any other worktree is not a contender for the lock: it is exit 10 (section 7) before the lock is
  looked at, and never `infistar_busy`.
- `pending`: the old writer is fenced and the capability is issued, but not active. The broker refuses to issue a
  second capability while one is live, so the lock holds even if `dispatch` is wrong.
- `active`: the Orca receipt matched (10.1). Only now can a request reach the vendor.
- Inside the attempt the broker forwards **one request at a time**. A request that arrives while another is in
  flight, from the worker or a subagent, is refused locally (`infistar_request_busy`). It is not queued, not held
  and not sent later; the caller may send it again once the first has finished, as a new request.
- `fenced`: the worker is proven stopped **and** the capability is revoked. Only now is anything counted.
- `reconciled`: every journal entry is settled and matched (10.3). The lock is released.
- Anything missing leaves the state at `fenced` with `usage: unknown` and the lock held: no further Infistar
  attempt starts until the owner reconciles by hand. Unknown is never treated as zero.
- The lock is never broken by age, and a broker restart does not release it. Only a proven worker exit moves the
  state forward.
- The lock is held from before the opening balance is read until after the closing balance is read (6.5, 10.2),
  so the balance of one attempt is never read while another attempt can spend.
- The wallet must be used by nothing else. The lock cannot enforce that against a spender outside this system, and
  a balance change alone does not show who spent (10.3).

### 6.5 Balance, 402, 429 and requests that may have been charged

**If** Infistar has a balance API (W3; unknown today), the grant step reads the wallet balance through the broker
twice per attempt, both times **while it holds the lock**: the opening balance after the lock is taken and before
a capability is issued, and the closing balance after the worker's exit is proven and no journal entry is pending.
A balance read outside the lock is never used for an attempt. The worker never reads the balance.

| Condition | Result | Flag |
| --- | --- | --- |
| wallet not verified as a hard limit (6.2), or latch `wallet_disproved` set | `wait`, live disabled | `infistar_wallet_unverified` |
| the caller cannot be proven on this platform or transport (5.2) | `wait`, pilot not enabled | `infistar_caller_unprovable` |
| the grant step cannot read a record itself (5.2) | `wait` | `infistar_grant_unprovable` |
| the journal has an entry that never settled, from any attempt | `wait` | `infistar_unreconciled` |
| balance API exists; opening reading missing, malformed, failed (any HTTP error) or taken before the lock | `wait`, lock released | `infistar_balance_unknown` |
| balance zero or below | `wait`, latch `wallet_empty` | `infistar_wallet_empty` |
| latch `wallet_empty` set | `wait` | `infistar_wallet_empty` |
| an earlier attempt is not reconciled, or the lock is held | `wait` | `infistar_unreconciled`, `infistar_busy` |
| approval invalid | `wait` | `infistar_approval_invalid` |

If no balance API exists, there is no pre-check; the vendor's own refusal is then the only stop, which is one more
reason the verification of 6.2 is a precondition and not a formality.

During the attempt the broker never retries, never rewrites and never resends. Every request has a durable
journal entry before it is sent (section 9). Per response:

| Upstream result | Broker action | Was it charged? |
| --- | --- | --- |
| **none**: the broker stopped or crashed after the send and before the response | found at restart: the entry is closed as `outcome: unknown`; the request is **never resent**; every capability is revoked; the lock is kept | `unknown` |
| **402** | fixed local error to the worker; capability revoked; latch `wallet_empty`; attempt parks through 10.2 with its checkpoint | recorded as `unknown` until W2 is answered |
| **429** | fixed local error; the request is **not** resent; capability revoked; attempt parks. The reset time (`Retry-After` or equivalent, if the vendor sends one) is recorded and the gate does not grant again before it | assumed nothing; recorded as `unknown` unless the response says otherwise |
| timeout, connection lost, broken stream, 5xx after the request was sent | the request may have run: it is **never resent**; journal entry closed as `outcome: unknown`; capability revoked; attempt parks | `unknown` |
| 401, 403 | capability revoked; attempt parks; the key is treated as invalid until the owner acts (`infistar_auth_error`) | no |
| success | receipt row with response id, returned model and usage (4.2) | yes |

Because the capability is revoked at the first such result, no retry from OMP, from the worker or from a subagent
can reach the vendor: the next request is refused locally. A new attempt is a new gate decision under the lock.

**When the wallet is empty** the tier is over until the owner decides otherwise. The system and its agents never
top up, never add a payment method, never ask the vendor for credit, never switch to another paid API, another
gateway or another key, and never lower the model to stretch the balance. The task parks with its checkpoint and
the order starts again from native at the next boundary. Only the owner clears the `wallet_empty` latch.

### 6.6 Recording

Ledger row: `provider: "infistar"`, `model_requested`, `model_actual` (from broker receipts), `tokens`, and
`spend: {vendor_reported, source, approval_event, status: reconciled|not_reported|unknown}`, decided by 10.3.

- `reconciled`: every journal entry is settled and matched, and the vendor's own data attributes the money to
  those entries.
- `not_reported`: every journal entry is settled and matched, no entry is pending, the wallet is verified as a
  hard limit, and the **only** thing missing is the amount, because the vendor gives no money data at all (no
  per-request cost, no transaction list, no balance API). It does not block the next attempt, because the limit is
  the wallet and not a local sum. It does not mean the cost was zero.
- `unknown`: a record is missing, an entry never settled, or the money cannot be attributed (10.3). It blocks the
  next attempt.

One span number, `conductor.spend_usd`, only when reconciled with a vendor figure. No key, capability, balance,
account or URL goes into a span.

## 7. Requirement 5: personal profile only

Identity is a tuple, all three from authoritative sources, compared with the pilot file:

1. profile: `--profile personal`, and the loaded profile has `company == "personal"`;
2. canonical repo: the repo Orca reports for the worktree, in the profile (`require_profile_repo`);
3. Orca worktree id (and local host): equal to `worktree_id` in the pilot file.

The process cwd, a path prefix and a file found in the worktree are never identity. A verified worktree may live
outside the profile root (playbook v9 §8), which is why the id is compared, not the path.

**One refusal.** Any request that carries Infistar intent with a tuple that is not exactly this one is
`common.ScopeError`, **exit 10**, raised before the wallet is read, before anything is reserved, before any start and
before any byte leaves the machine. Infistar intent is any of: `--infistar-approval`, a target, receipt, task or
handoff row naming an `infistar/…` selector, or a capability request. This check runs before receipt validation and
before quota, so there is no exit 5, 6 or 9 on these paths.

A company run **without** Infistar intent is unchanged from today (Infistar is not evaluated, no flag, no broker
call). The grant step refuses independently: it binds the pilot tuple from the pilot file it reads itself (5.2),
so a request that states another profile, repo or worktree id is rejected even if `dispatch` were wrong, and a
request that states the pilot tuple gains nothing by stating it.

## 8. Requirement 6: independence (unchanged; passed review)

- `routing.family_of("infistar/<id>")` resolves through the model table to `claude` or `gpt`; an unknown id has
  family `None`, which review and verify already treat as "cannot prove independence".
- `common.vendor_of` maps an Infistar selector to the vendor of its model, never to a vendor named `infistar`.
- A writer that ran on Infistar is recorded with its real model, and `writer_model` for the review task carries it,
  so the reviewer must still be the other family.
- Review, verify and security never run on Infistar. `independence_waived_quota` rules are untouched.

## 9. Requirement 8: key custody

**Where the key is.** With a local broker process that runs under a dedicated OS account (not the owner's login
user). The key is stored where only that account can read it. The worker's OMP holds a capability, not the key.

**How the key arrives.** Only through a new secure channel: the owner creates a **new** key at Infistar and
installs it for the broker account in their own terminal. It never passes through a chat, a bot, an agent, Orca, a
comment, a repo, the pilot file or OMP config. A key that has ever appeared in a chat, a comment, a log or a
transcript is compromised: it is never installed, never used and never tested, and the owner revokes it at
Infistar. No agent accepts, stores or forwards a key it is shown.

**Per request: the journal.** The broker authorises each request (5.2), forwards at most one at a time, adds the
key itself, and keeps an append-only **journal** in the broker account's storage, which the worker's user cannot
write. For every request that passed the checks of 5.2, in this order:

1. assign `seq`: per capability, starting at 1, without gaps;
2. append `{capability id, attempt, seq, state: pending, time, wire model, wire effort}` and force it to disk. If
   that write or the sync fails, the request is refused and the capability is revoked; nothing is sent;
3. **only then** send the request upstream;
4. when the response has ended, append the settle record `{capability id, attempt, seq, state: settled, HTTP
   status, upstream response id, returned model, model_proof, usage, outcome}`. A settled entry is the request's
   **receipt row**.

So no byte reaches the vendor without a durable `pending` entry, and the journal can never hold fewer requests
than were sent. An entry with no settle record is a request that may have run and may have been charged. Its
upstream response id does not exist, so the key of an entry is `(capability id, seq)` and never the response id.
The broker stores no request body: it has nothing to resend, by design. A request refused locally is not an entry;
it is counted separately. Capability events are journaled the same way: issued `pending`, launcher registered,
activated, and revoked with the reason and `last_seq`, the number of entries the capability has.

**Restart.** When the broker starts, it reads the journal before it listens on any channel. Every capability that
was `pending` or `active` is revoked, with `last_seq` taken from the journal. Every request entry still `pending`
is closed as `outcome: unknown`. Nothing is resent. The lock is kept, and no capability is issued until the owner
has reconciled by hand (`infistar_unreconciled`). A journal that is missing, unreadable or has a gap in `seq` is
treated the same way.

Revoking a capability takes effect on the next request; an in-flight request is the only thing that can finish
after a revoke.

**Logging at the source.** The broker never logs headers or bodies. Vendor error bodies are not relayed to the
worker; they are mapped to fixed local codes, so a vendor message that echoes a credential cannot enter a
transcript.

**What is and is not claimed.** Claimed: the key is not in the worker's memory, environment, config, argv or any
file its user can read. Not claimed: that the key cannot leak. Root, the broker account, the vendor, and a bug in
the broker can expose it; redaction and canaries reduce exposure and detect some leaks but prove nothing. There is
no per-key cap, so a leaked key can spend the whole wallet: what bounds the damage is the wallet balance (if 6.2
holds), revoking the key at Infistar, and that the wallet holds nothing beyond the pilot.

**Revoke.** Stop the broker or delete its key file: every request is refused at once. Revoking at Infistar ends
the key itself. Deleting local state alone is never described as revocation.

**Open (O3).** Creating an OS account and a service, and installing the grant step and the launcher where the
worker's user cannot write them, needs the owner's admin action; whether that, or a broker on another host, is
acceptable is not assumed. If the key, the control channel or the journal cannot be isolated from the worker's
user, the tier parks.

## 10. Requirement 7: lifecycle, and what stays as v9

Unchanged v9 rules: every worker starts through `bin/dispatch`; one writer per worktree; the old writer is fenced
and its exit proven by the execution host; the checkpoint lives outside the repo and is the resume brief;
`--retry-of`, attempt + 1; never back to native mid-task; context is never truncated and the model never lowered.

### 10.1 Start sequence (boundary or handoff)

```
1  identity (7)                                                          fail -> exit 10
2  gate: native / Devin eligibility / Devin proven out (3)               fail -> wait
3  standing approval + pilot record + wallet evidence (4.1, 6.2, 6.3)    fail -> wait
4  placement: the worktree id exists in Orca, belongs to the repo, and has no writer other than the one being
   handed off. A NEW child worktree is refused: its path exists only after worker-start.   fail -> wait
5  grant step: caller-proof self-test (5.2); its own records readable; journal has no entry that never settled;
   no latch (6.5)                                                        fail -> wait
6  lock taken; state none -> reserved (no capability yet)                held -> wait (infistar_busy)
7  opening balance, read UNDER the lock, if a balance API exists (6.5)   fail -> wait, lock released, state none
8  fence the old writer, prove its exit                                  fail -> exit 7, lock released, state none
9  capability issued PENDING for a broker-made run_id; state -> pending. It forwards nothing.
10 worker-start on the verified worktree, --retry-of where it applies. The launcher registers, receives the
   capability, builds the config, reports its digest and WAITS. OMP is not started.
11 activation. The grant step reads the Orca receipt from Orca and requires ALL of:
     dispatch id, attempt, session, placement (worktree id and host), agent (the registered launcher agent),
     model (the pilot selector) equal to what this attempt was issued for;
     the receipt ties the start to the launcher process that registered (5.2);
     the reported config digest equals the one computed from the pilot file (5.2);
     the time is before activate_by.
   all true -> state -> active; the launcher starts OMP with run_id as its session id
   anything missing, different or late -> the capability is revoked while still pending; go to 10.2
12 ledger rows as today, plus capability id and approval event
```

Between step 9 and step 11 the worker process exists and holds a capability, and the broker forwards **nothing**:
a request in that window is refused (`infistar_not_active`) and revokes the capability. No request can reach the
vendor before Orca has confirmed that the right agent and model were started in the right place for this attempt.
The receipt is read by the grant step, not relayed by a caller: a receipt that a caller hands over, or an
activation asked for before Orca has one, activates nothing.

### 10.2 End sequence (worker_done, handoff away, stop, expiry, a failed activation, 402, 429, any broker anomaly)

```
1 broker stops accepting requests for the capability (expiry and anomalies do this by themselves)
2 worker-stop; exit proven by the execution host. While the worker may be alive NOTHING is settled or reclaimed.
3 capability revoked; state -> fenced
4 closing balance, read under the SAME lock, if a balance API exists and no journal entry is pending
5 reconcile (10.3); state -> reconciled and the lock is released, or stays fenced with usage unknown and the
  lock held
```

Expiry therefore never settles a live worker: it only closes the broker door, and step 2 must still succeed. The
lock taken in 10.1 step 6 is released only in step 5 here, or in 10.1 steps 7 and 8 when nothing was issued. No
other attempt reads a balance, takes the lock or gets a capability in between.

### 10.3 Reconciliation

Three records are used for the attempt:

- **the journal** (section 9; authoritative for what was sent): one entry per request, keyed by
  `(capability id, seq)`. The upstream response id is a field of a settled entry, not the key;
- the attempt's own transcript: the single session file named by `run_id` inside the per-attempt agent directory,
  so no other session or attempt can be mixed in; rows are matched to settled entries by response id (V2);
- the vendor's money data, if any exists (W3).

**Step A: the journal alone, before anything is joined.**

- The capability has its issue record and its revoke record with `last_seq = n`, and the request entries are
  exactly `seq` 1 to `n`. Otherwise → `unknown`.
- Every entry is settled. An entry that is `pending`, or closed as `outcome: unknown` (timeout, connection lost,
  broken stream, 5xx, broker restart) → `unknown`.
- "No request was sent" is a result only when the journal proves it: issue and revoke records present, `n = 0`.
  An empty set of receipts and an empty transcript prove nothing on their own. A broker that died after the send
  and before the response leaves exactly that picture, and the journal then holds one `pending` entry: the result
  is `unknown`, never `not_reported` and never "zero".

**Step B: per request, never a sum of whatever happens to be present.**

- Each entry settled with a success status has a response id, well-formed usage and `model_proof: proven`, and
  matches exactly one transcript row by response id. Each transcript row matches exactly one entry.
- An entry settled with an error status (402, 429, 401, 403) needs no response id, usage or transcript row.
- A success entry without usage, an entry without a transcript row, a transcript row without an entry, a duplicate
  response id, more than one model across the attempt, or a second session file → `unknown`.

**Step C: the money.** Only the vendor's own data attributes money to a request. A change in the wallet balance
is one number for the whole lock window: it cannot show whether the requests of this attempt or another spender
caused it.

| Vendor money data for the attempt | Result |
| --- | --- |
| none: no per-request cost, no transaction list, no balance API | `not_reported` (6.6) |
| a cost on every success entry; no balance reading | `reconciled`, spend = the sum. Other spending on the wallet is not observable here and nothing is claimed about it |
| a cost on every success entry, and opening and closing balance; the balance change equals the sum | `reconciled` |
| the same, but the balance change differs from the sum | `unknown`, `infistar_spend_mismatch`. A difference is detected; its source is not proven (another spender, an overshoot, a fee, a charged error) and none is named |
| a transaction list for the lock window: every transaction maps to one entry by response id, and every charged entry has one | `reconciled` |
| a transaction list with a transaction that maps to no entry | `unknown`, `infistar_foreign_spend`. This is the only case reported as "another spender detected" |
| a balance change only, with no cost per request and no transaction list | `unknown`, `infistar_spend_unattributed`. Never `reconciled`, and never reported as "another spender detected" or "no other spender" |
| a cost or transaction data on some entries only | `unknown` |

With `n = 0` proven in step A, the result is `reconciled` with zero requests, unless the two balance readings
differ over the lock window: then it is `unknown`, `infistar_spend_unattributed`.

`reconciled` and `not_reported` release the lock. `unknown`, from any step, leaves the state at `fenced` with the
lock held and blocks the next attempt until the owner has reconciled by hand. `usage_summary` keeps its current
role for run totals but is not the source for spend.

### 10.4 Code touch points for the later implementation (not done here)

`routing.candidates` (third lane, only with approval intent); `quota._route` and evidence origins;
`dispatch` (identity first, sequence 10.1, exit 10); new `conductor_orca/infistar_gate.py`
(standing-approval check, wallet evidence check, the caller side of the grant step); the grant step
`infistar-grant` (lock, grant state, latches, activation), the broker (control, launch and data channels, journal,
peer identity behind one interface so that tests can replace it) and the launcher as separate small programs;
`bin/infistar-reconcile`; `policy-check` rule `infistar_absent`.

## 11. Requirement 9: test plan

No test contacts `infistar.ai`. The whole suite runs under an **out-of-process network block** (a sandbox or
firewall rule applied to the test runner from outside, not `--offline`), with loopback allowed. The upstream is a
**counting fake transport**: a local server that records every request (method, path, headers present, model,
effort) and returns scripted responses. Tests marked *real OMP* run the installed `omp` binary with an isolated
`HOME` and agent directory against the real broker code and the fake transport. Fixture keys are
`FAKE-INFISTAR-KEY-…`; canaries are unique random strings.

Other fakes: a **fake Orca** whose receipt the test can withhold, delay or alter field by field; a **fake peer
identity** behind the broker's peer-identity interface, which can report a process inside the launcher's tree,
outside it, reparented, with a reused pid, or "no identity for this connection"; a **fake balance and transaction
API** with a log of when each reading was served; and **fault injection on the journal** (fail the write, fail the
sync, kill the broker at a named point). "Fake counter" below always means the number of requests the counting
fake transport received. Every case has exactly one expected result.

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
- **T-14** Fake returns another model id (in a body; in the first stream chunk; in a later chunk after matching
  ones) → `model_proof: mismatch`, `infistar_model_mismatch`, capability revoked, attempt parks, `verified`
  cleared, next request refused locally; fake counter shows no further request. When the first id differs,
  nothing of the response was relayed.
- **T-51** **Stream without a model id.** Each case is one streamed response from the fake:
  (a) every chunk lacks the model field, while the response id and complete usage are present → `model_proof:
  absent`, `infistar_model_unproven`, nothing of the response relayed to the worker, capability revoked, `verified`
  cleared, attempt parks, next request refused locally, fake counter 1. The journal entry is settled with the
  response id and usage; it is not treated as proven because of them;
  (b) some chunks lack the field and at least one carries the matching id → `proven`, relayed;
  (c) the response id, or a usage field, contains the text of `upstream_id` while no model field exists → `absent`,
  same result as (a);
  (d) the stream is cut, or times out, before any chunk with the field → `absent`, and the entry is
  `outcome: unknown`;
  (e) a body (not streamed) without the model field, or with an empty one → `absent`, same result as (a).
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
- **T-21** Request on the data channel, from a proven caller, with no capability, a random one, an expired one, a
  revoked one, or a `pending` one → refused; fake counter unchanged. The `pending` case also revokes the
  capability (`infistar_not_active`).
- **T-22** Capability expires **after** OMP has cached its credential and mid-session → the next request is
  refused at the broker; the worker is fenced before anything is settled (T-34).
- **T-23** *(rewritten)* **Probes.** No case here expects the broker to tell a probe from a request by its route.
  (a) Pinned config: a catalogue refresh and an online start of the isolated OMP → the fake counter equals the
  number of requests in the session transcript; no fingerprint and no probe request exists. A `GET` on any other
  route, sent by a test process inside the launcher's tree → local 404, fake counter unchanged.
  (b) Config not pinned, each alone: `type` removed; the thinking format removed; the reasoning-disable mode
  removed; a `discovery` entry added; an `omp` pin empty in the pilot file → the reported digest differs or cannot
  be computed, activation is refused (`infistar_config_unpinned`), the `pending` capability is revoked, OMP is
  never started, fake counter **0**.
  (c) Config changed after activation, and a probe-shaped completion that passes every wire check arrives → it is
  forwarded as one request (fake counter + 1, one journal entry), it has no transcript row, and the attempt
  reconciles as `unknown`. The test asserts detection at reconcile, not prevention.
- **T-24** Inside the attempt: provider error, 429 and 5xx from the fake → no model switch, no other provider
  contacted (isolated dir has no credential; env has no provider key); attempt parks.
- **T-25** `policy-check`: `infistar` in any profile, chain key (exact, glob, `*`), chain target, role or tracked
  config → error `infistar_absent`.
- **T-45** *(rewritten)* **Caller proof, and grant apart from use.** There is no "not provable, the owner decides"
  result: every case below ends in a refusal with fake counter 0 for the refused request.
  Use (data channel), each with a valid `active` capability presented:
  (a) a same-user process outside the launcher's tree → `infistar_caller_unproven`, capability revoked, attempt
  parks;
  (b) the peer identity reports "no identity for this connection" → the same result;
  (c) a process that was in the tree and was reparented away from it → the same result;
  (d) the registered launcher is dead and another process has its pid (later start time) → the same result;
  (e) a caller outside the tree that states the launcher's pid, the `run_id` or the tuple in a header, a field or
  the environment → the same result; the stated values are never read as identity;
  (f) the registered launcher, and a live descendant of it → accepted (the only accepted callers).
  Platform: (g) the broker's self-test cannot obtain a kernel-reported peer on the data transport → the grant step
  issues nothing, `wait`, `infistar_caller_unprovable`, no capability exists, fake counter 0; the same with every
  other gate green and with `stage: smoke`.
  Grant apart from use:
  (h) the worker, holding an `active` capability, asks to issue, activate, extend or renew over the data channel →
  refused, capability unchanged;
  (i) any process of the owner's login user (the worker, `dispatch` itself, a script) connects to the control
  channel directly → refused at the peer check, whatever it sends;
  (j) a second launcher registration for one capability; a registration by a program that is not the installed
  launcher; a registration when no capability is `pending` → refused, no capability handed out.

Profile:

- **T-26** *(rewritten)* For each company profile (playpark, smartosc, pixelforge, studio, a PoC profile): any
  Infistar intent (approval flag, selector in target / receipt / `task.json`, handoff row, direct capability
  request) → **exit 10**; wallet never read, grant state untouched, zero broker and fake requests, zero Orca starts.
  The same profiles without Infistar intent → today's result and exit, byte-identical decision JSON.
- **T-27** Personal profile but: repo not in the profile; another worktree id; worktree id matches while cwd is a
  company path; cwd is the pilot path while the worktree id is another → exit 10 in the first two and the last,
  allowed in the third (cwd is ignored both ways).
- **T-28** *(rewritten)* `dispatch` bypassed. (a) A capability request sent straight to the broker, with a
  non-pilot tuple **and with exactly the pilot tuple** → refused both times: the broker takes grant commands from
  the grant step only (T-45 i). (b) A request to the grant step that states a profile, repo, worktree id or model
  different from the pilot file → refused, nothing issued. (c) A request to the grant step that states no tuple,
  and one that states the pilot tuple → the same capability binding in both, read from the pilot file; the test
  changes the pilot file and sees the binding follow the file, not the request. (d) A request without a decision
  record, or with one that fails the rule of 3.2 → refused. (e) The grant step cannot read the pilot file, or
  cannot read Orca → `wait`, `infistar_grant_unprovable`, nothing issued.

Cost and approval:

- **T-29** *(rewritten)* Standing approval: `approval.event` missing; naming an event that does not exist or is
  not the owner's; `--infistar-approval` absent or carrying another id; another scope; `stage: smoke` with an
  earlier attempt in the grant state; `stage: pilot` with a null `verified.date` → `wait`,
  `infistar_approval_invalid`. No amount, currency, expiry or key id is read anywhere.
- **T-30** *(rewritten)* **Wallet evidence.** Each fixture is run with `stage: smoke` and with `stage: pilot`, with
  every other gate green, and gives `wait`, `infistar_wallet_unverified`, no capability, zero broker and fake
  requests:
  (a) `hard_limit_verified.date` null, or `evidence` empty, or `wallet.ref` empty;
  (b) the only evidence is a 402: source `observed_402`, or a `vendor_statement` recorded for `stops_at_zero`
  alone;
  (c) evidence from the smoke: source `smoke` or `observed_drain`, or an item whose `ref` is a smoke or attempt
  record, for any condition;
  (d) four conditions with counting evidence and one missing, for each of the five in turn (`in_flight_bounded`
  first);
  (e) all five present, one with a `wallet_ref` that is not `wallet.ref`;
  (f) a source the gate does not know, `task_brief`, or `local_inference`;
  (g) the latch `wallet_disproved` set, with a complete record.
  Then: (h) all five conditions with counting evidence for this wallet → admitted. (i) A fake 402, and a fake
  wallet run to zero, during an attempt → the pilot file and the wallet record are unchanged afterwards; nothing
  in the code path writes `hard_limit_verified`. (j) A closing balance below zero, or above the opening balance →
  latch `wallet_disproved`. (k) No field named or used as a per-key cap, amount, currency or expiry is read
  anywhere.
- **T-31** *(rewritten)* Balance reading, with a fake balance API: missing, malformed, 401, 403, 5xx, timeout,
  or taken before the lock → `wait`, `infistar_balance_unknown`, lock released. Zero and negative → `wait`,
  `infistar_wallet_empty`, latch set, and the next dispatch waits without calling the broker. With the fake
  balance API removed: no pre-check, and the attempt is admitted only because 6.2 is recorded as verified.
- **T-32** *(rewritten)* **Concurrency.**
  (a) Two dispatches with exactly the same pilot tuple race, from the same task and from two tasks → one
  `reserved`, the other `wait`, `infistar_busy`.
  (b) A dispatch from another worktree id while the lock is held, and while it is free → **exit 10** both times
  (T-27), the lock is not looked at, never `infistar_busy`.
  (c) A second issue command reaching the broker while one capability is live → refused.
  (d) One `active` capability, N parallel requests from the worker and its subagents → exactly one is forwarded;
  each of the others that arrives while it is in flight is refused locally with `infistar_request_busy`; none is
  queued, held or sent later; the fake never has two in flight and its counter equals the number of journal
  entries. After the first has finished, a new request is accepted.
  (e) A lock older than any timeout with a live worker, and a broker restart while the lock is held → still held.
- **T-47** **402**: the fake returns 402 on the first request, and on the Nth → fixed local error, capability
  revoked, latch `wallet_empty`, attempt parks with its checkpoint; the fake's counter shows no request after the
  402; no other provider, gateway or key is contacted; no top-up call exists in the code path (asserted by the
  network block's log: loopback only).
- **T-48** **429**: with and without `Retry-After` → the same request is not resent (fake counter: one request);
  capability revoked; attempt parks; a dispatch before the recorded reset time waits.
- **T-49** **Possibly charged**: timeout after the request was sent; connection cut mid-stream; 5xx after bytes
  were sent; OMP configured to retry → the fake receives the request exactly once; journal entry closed as
  `outcome: unknown`; attempt parks; next attempt blocked until reconciled.
- **T-50** *(rewritten)* **Spend figure.** In every fixture the journal is complete and every entry is matched;
  only the vendor's money data differs:
  (a) no money data at all → `not_reported`, next attempt allowed; the ledger row does not show a cost of zero;
  (b) a cost on every success entry, no balance API → `reconciled`, spend = the sum;
  (c) a cost on every success entry and a balance change equal to the sum → `reconciled`;
  (d) **another spender, with an independent amount**: as (c), and the fake wallet is also charged by a spender
  outside the attempt → the balance change differs from the sum → `unknown`, `infistar_spend_mismatch`, next
  attempt blocked; the record names no source for the difference;
  (e) **another spender, with transaction data**: the fake transaction list holds a transaction that maps to no
  journal entry → `unknown`, `infistar_foreign_spend`, next attempt blocked;
  (f) the transaction list maps one to one to the entries → `reconciled`;
  (g) **a balance change only**: run twice, once with no other spender and once with one. The gate cannot tell the
  two apart, so both give the same result: `unknown`, `infistar_spend_unattributed`, next attempt blocked; neither
  run is reported as `reconciled`, as "another spender detected" or as "no other spender";
  (h) a cost on some entries only → `unknown`.
- **T-33** `session.maxCost` reached → attempt stops and parks; no retry elsewhere. With `maxCost` removed the
  broker and wallet rules still hold (it is advisory).

Lifecycle:

- **T-34** Expiry, anomaly and `worker_done`: stop is proven **before** revoke-and-settle; with a fake Orca that
  cannot prove the exit, state stays `active`, the lock stays held, nothing is reclaimed, exit 7.
- **T-35** Reserve succeeds, fence fails → no capability was ever issued; lock released, state back to `none`.
- **T-36** *(rewritten)* **No activation before the receipt.** The fake Orca controls the receipt.
  (a) The receipt is withheld. A test worker inside the launcher's tree, holding the `pending` capability, sends a
  request without waiting → refused (`infistar_not_active`), fake counter **0**, capability revoked. The receipt
  is then released and is correct → still no activation and still 0: a revoked capability is never activated and
  the refused request is not replayed.
  (b) The receipt is withheld and the worker waits as the launcher does → OMP is not started, fake counter 0;
  `activate_by` passes → capability revoked, end sequence, fake counter 0.
  (c) The receipt arrives with one field wrong, each alone: dispatch id; attempt; session; worktree id; host;
  agent; model; a start that is not tied to the registered launcher process → no activation, capability revoked
  while `pending`, fake counter 0.
  (d) A caller hands the grant step a correct-looking receipt while the fake Orca has none, or has a different
  one; an activation is asked for before the launcher registered → no activation, fake counter 0.
  (e) All fields match, the launcher is registered, the config digest matches, before `activate_by` → `active`;
  the launcher starts OMP; the first request is forwarded (fake counter 1) and its `pending` entry precedes it.
- **T-52** **Journal before send; no request is lost.**
  (a) The fake holds its response. The broker is killed after the send. Restart → the entry is closed as
  `outcome: unknown`, the capability is revoked, the lock is held, the next dispatch is `wait`,
  `infistar_unreconciled`. The fake counter stays **1**: nothing is resent, by the broker or by a retrying OMP.
  Reconcile → `unknown`. It is not `not_reported` and not "zero requests", although no receipt has a response id
  and the transcript is empty.
  (b) The write of the `pending` entry fails, and its sync fails → the request is refused, capability revoked,
  fake counter 0.
  (c) The broker is killed between the durable `pending` entry and the send → fake counter 0; at restart the
  entry is still closed as `unknown` and blocks: the journal cannot tell this from (a), and does not guess.
  (d) Order: for every forwarded request the fake's arrival time is later than the time the `pending` entry was
  synced (the test instruments both).
  (e) Journal missing, unreadable, truncated, or with a gap in `seq`, or a capability without its revoke record →
  reconcile `unknown`; the broker issues nothing after restart.
  (f) An attempt whose capability was revoked while `pending` → journal proves `n = 0` → `reconciled` with zero
  requests.
- **T-53** **Balance under the lock.** The fake balance API logs each reading; the lock logs take and release.
  (a) The opening reading is after the lock is taken, the closing reading is before it is released, and no reading
  is used that falls outside. (b) Attempt B is dispatched while A holds the lock → B reads no balance and gets no
  capability until A is `reconciled`; B's opening reading is after A's closing reading, so A's spend is never
  inside B's window. (c) A's worker is not proven stopped → no closing reading is taken, state stays `active`, lock
  held. (d) A journal entry is still pending → no closing reading is used; reconcile `unknown`.
- **T-37** Placement: a request that needs a new child worktree → `wait`; a worktree id unknown to Orca or with a
  foreign writer → `wait`.
- **T-38** Reconcile: journal complete, every entry matched, vendor cost on every entry → `reconciled`, spend =
  the vendor's sum. Success entry without usage; entry without a transcript row; transcript row without an entry;
  vendor row without an entry; two models in the attempt; an entry with `model_proof` other than `proven`; a
  second session file in the directory → `unknown`, next attempt blocked. Reconcile twice → one ledger row. The
  money results are in T-50, the journal results in T-52.
- **T-39** *(rewritten, real OMP)* GPT lane Codex → Devin → Infistar and Claude lane Claude Code → Devin → Infistar
  with a fake Orca: fence, exit proof, checkpoint, `--retry-of`, attempt + 1, ledger rows, hook flags on the first
  handoff row only.
- **T-40** Mid-task on Infistar with native recovered → continue; next boundary → native, no capability issued.
- **T-41** `--dry-run`: no balance read, no state, no capability, no agent directory, no notice.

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
| 0 | reviewer (other family) | review this design (round 3) | approved or sent back |
| 1 Answers | owner, vendor | section 13; the blocking ones decide whether the pilot can exist at all. Does not hold up step 2. | W1 to W4, O1 to O3 answered |
| 2 Offline build | worker via `bin/dispatch` | gate changes, grant step, broker, launcher, journal, reconcile; section 11 green under the network block; V1 to V5 answered on this machine; no key, no vendor call | cross-family review passed; PR not merged without the owner; a negative V4 or V5 stops the rollout here |
| 3 Wallet evidence | owner, vendor | obtain the **vendor's** evidence for this wallet on all five conditions of 6.2 and record it in the pilot file. No request to `infistar.ai` is needed or allowed for this step, and nothing from a smoke can fill it | `wallet.hard_limit_verified` filled by the owner with counting evidence for all five. Otherwise live stays disabled, **the smoke does not run**, and the rollout stops here |
| 4 Install and key | owner | install the broker, the grant step and the launcher (O2, O3); create a **new** key and install it for the broker account in the owner's own terminal (section 9); set `stage: smoke` | the key was never shown to an agent or a chat; the grant step's self-test proves the caller on this platform (5.2) |
| 5 **One gated smoke** | owner watching | one attempt through the full gate (no direct `omp` call): scratch personal repo, **synthetic** content only, isolated agent directory with pinned config, the pilot model and effort, activation only after the Orca receipt, all other egress from the attempt blocked from outside the process. It runs under the wallet evidence of step 3 like any attempt | the journal is complete; the receipts show a returned model id that matches (also when streamed), the effort accepted, a response id and usage per request |
| 6 Reconcile | owner | reconcile the smoke (10.3); fill `verified` only if the result is `reconciled` or `not_reported` | state `reconciled`; `unknown` → stop, key revoked. `verified` records the model facts and nothing about the wallet |
| 7 Grant `personal` | owner | set `stage: pilot` for the real worktree; first tasks watched; use continues until the wallet is empty | each attempt reconciled before the next; 402 or zero balance → latch, tier parks |
| Roll back | owner | delete the pilot file; stop the broker; revoke the key at Infistar | the gate returns `wait` exactly as before this design |

Step 5 is the first time any byte reaches `infistar.ai`, and it goes through the same gate, grant step, capability
and broker as a real attempt. The order is fixed: wallet evidence (3) before the smoke (5), and the smoke is never
its own precondition. What the smoke proves is the model id, the effort, the receipts and the journal on one real
attempt. It proves nothing about the wallet: a 402 or an emptied wallet seen in step 5 or later changes no
evidence (6.2). Nothing is registered in global OMP at any step, and the isolated config is pinned and checked
before activation, so OMP has nothing to fingerprint or probe.

## 13. Open questions that still block a live pilot

None of these blocks the offline build or the tests. Each one keeps live use disabled until it is answered.

Facts only Infistar can give:

- **W1. Wallet as a hard limit.** The vendor's own statement, for this wallet, on conditions 1, 3, 4 and 5 of
  6.2: does it stop at zero, with no negative balance and no debt? Is auto top-up off, and is nothing charged or
  deducted automatically? Only the vendor's answer counts; no smoke and no 402 answers this.
- **W2. Requests in flight (condition 2 of 6.2).** Is the 402 enforced before generation starts, or only on the
  next request? Can a request in flight (long or streamed) finish below zero, and is that difference dropped or
  owed? Is a 402 or a 429 response ever charged, and does a 429 carry a reset time?
- **W3. Balance, money data and usage.** Is there a balance API, is a reading final as soon as a response has
  ended, and can it show top-up state and payment methods? Does the vendor give a cost per request, or a
  transaction list that names the response id? With a balance API and neither of those, every attempt reconciles
  as `unknown` and needs the owner (10.3). Does every response, streamed or not, carry a response id and usage?
  Without both in the response the broker revokes at the first request (4.2) and the pilot cannot run as designed.
- **W4. The pilot model.** Exact model id (does it contain `/` or `:`), context window, maximum output, endpoint
  shape (OpenAI-compatible or Anthropic-style), the request field and value for the chosen effort, the OMP `type`
  and thinking settings to pin (4.1), and where a response carries the model id: in a body, and in which chunks of
  a stream. If a streamed response carries no model id at all, every streamed request ends in
  `infistar_model_unproven` (4.2) and the pilot cannot run streamed.

Decisions and facts only the owner can give:

- **O1. Pilot choice.** Which model and effort, and which personal worktree (Orca id).
- **O2. Launch channel.** May an Orca agent be registered whose command is the launcher (or will Orca gain a
  per-launch hook)? Without one the capability cannot reach a worker.
- **O3. Broker identity.** Is a dedicated OS account and local service (admin install) acceptable, or should the
  broker run on another host? The same install puts the grant step and the launcher where the worker's user cannot
  write them, adds the one rule that lets a caller run the grant step under the broker account, and gives that
  account read access to the pilot file.

Verified offline during step 2. A negative result blocks live use, and none of them is turned into an owner
decision to proceed anyway:

- **V1.** Whether `omp usage --json` gives numeric, per-model windows for every Devin credential. If not, Devin
  can never be proven out and the tier never triggers.
- **V2.** Whether the transcript records the upstream response id, and whether every request OMP sends in a
  session has a transcript row. If not, attempts cannot reconcile.
- **V3.** Whether `PI_CODING_AGENT_DIR` isolates everything in 19.4.7.
- **V4.** Whether the broker can obtain the kernel-reported peer process on the data transport OMP supports, on
  this platform, from the broker account, and follow its parent links to the launcher (5.2, T-45). If not, the
  grant step issues nothing (`infistar_caller_unprovable`) and the pilot is not enabled.
- **V5.** Whether the grant step, under the broker account, can read the start receipt from Orca itself, and
  whether that receipt ties the start to the launcher process (5.2, 10.1). If not, nothing can be activated
  (`infistar_grant_unprovable`) and the pilot is not enabled.

Not blocking the smoke, blocking step 7: whether Infistar stores or trains on prompts.

Closed: the per-key hard cap and the amount, currency and expiry approval (owner event `e4998`: the wallet is the
limit, the approval is standing); the 429-count rule; reviewer roles on Infistar (never); scope of "personal" (the
one tuple of section 7); Keychain custody (replaced by O3).

## 14. Residual risks

- A gateway can serve another model while returning the requested id. No check here detects that.
- The wallet limit is the vendor's behaviour, verified once. If the vendor later allows a negative balance, turns
  on auto top-up or charges a stored payment method, local checks cannot see it; only the owner's account settings
  and a wallet that holds no more than the owner accepts to lose limit the exposure.
- The gate checks that the wallet evidence is complete and comes from the vendor; it cannot check that the
  vendor's statement is true. The owner vouches for it by recording it.
- One request in flight can complete after a revoke, past an advisory stop or past a zero balance. Whether that
  overshoot is owed is W2 and condition 2 of 6.2; until the vendor has answered it the tier is disabled, and
  afterwards the exposure is at most one request.
- A model mismatch found in a later chunk of a stream is found after earlier chunks were relayed. A response with
  no model id is never relayed, but its request was sent and may be charged.
- There is no per-key cap: a leaked key can spend the whole wallet before it is revoked.
- Without a balance API the first sign of an empty wallet is a 402 in the middle of a task; the task parks with
  its checkpoint and the request that hit it is not resent.
- The key can leak through root, the broker account, a broker bug or the vendor. Tests show absence in named sinks
  only.
- Caller proof is kernel-reported process identity: which process, in which tree, from which executable. It does
  not show that a proven process is untampered; a process of the same user that can inject code into the worker
  acts as the worker. A caller without that proof is always refused (5.2); there is no exception to list here.
- The decision that Devin is proven out is made by `bin/dispatch` under the owner's user. The grant step applies
  the rule of 3.2 again to the record it is handed but cannot re-fetch the reading, so it cannot tell a forged
  record with provider-shaped numbers from a real one. Such a caller is still held to the pilot tuple, the pinned
  config, an Orca-confirmed start and the proven launcher tree.
- A config changed after activation can send a probe-shaped completion that the broker cannot tell from a
  request. It is one journaled request, and the attempt reconciles as `unknown`: detected afterwards, not
  prevented.
- With a balance API and no cost per request and no transaction list, another spender on the wallet can be
  neither detected nor excluded; such attempts end `unknown` and need the owner.
- The broker and the grant step are new code in the request path; a fault in either parks the tier (fail closed)
  but can also end a healthy attempt. A broker restart always ends the running attempt.
- OMP facts come from the 19.4.7 bundled docs; an OMP upgrade is a deliberate step followed by T-19 to T-24, T-42.

## 15. Alternatives considered

- **`infistar` in `retry.fallbackChains`, or as a global provider with a gated key helper** (revision 1). Rejected:
  OMP has paths that never pass the gate (CLI, roles, subagents, catalogue refresh, probes), and a helper's output
  is cached and readable by the worker's user.
- **Per-dispatch `<worktree>/.omp/config.yml`.** Rejected: a repo-side config edit, bound to cwd, visible to every
  process in the worktree.
- **Local budget with reservations as the cap.** Rejected as a guarantee: estimates only. Kept as nothing more
  than the one-at-a-time grant state.
- **A per-key hard cap with an owner approval per amount and expiry** (revision 2). Dropped: the vendor has no
  per-key cap, and the owner's approval is "use the wallet until it is empty" (`e4998`).
- **Treating the documented 402 as the guarantee.** Rejected: it says nothing about requests in flight, debt or
  auto top-up.
- **An observed drain in the smoke as wallet evidence** (revision 3). Rejected: one drained wallet shows one case,
  it cannot exclude a debt for a request in flight, and it made the smoke a precondition of itself.
- **An owner decision to run when the caller cannot be proven** (revision 3). Rejected: one result, refused; a
  platform that cannot prove the caller does not get the pilot.
- **Letting `dispatch` state the tuple, or relay the Orca receipt, to the broker.** Rejected: both are a caller's
  word. The grant step reads the pilot file and the receipt itself.
- **Issuing an active capability before the Orca receipt, and revoking on a bad receipt** (revision 3). Rejected:
  the worker could send in between.
- **Queueing parallel requests at the broker** (revision 3). Rejected: it contradicted the per-request rule of
  5.2, and a queue is a backlog that could still be sent after a revoke or a park. A busy broker refuses.
- **Blocking probes by route in the broker.** Rejected: a thinking probe can be a completion on the same route.
- **The wallet balance change as the spend of an attempt** (revision 3). Rejected: it cannot show who spent.
- **Topping up, or switching to another paid API, when the wallet is empty.** Rejected by the owner's rule: park.
- **Caller-side 429 counting.** Rejected: no provider evidence.
- **Postponed, not rejected:** more than one model, worktree or concurrent attempt; automatic notices to Nho;
  reviewers on Infistar.
