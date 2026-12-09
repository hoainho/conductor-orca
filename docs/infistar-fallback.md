# Infistar: the last tier after native and Devin (item 237)

Scope set by the owner in `e5021`: no spending cap, use Infistar like Devin (about 200 CNY of credit a month; a plan
figure, **not a measured balance**), no broker and no billing subsystem. This replaces the brokered pilot designed on
`hoainho/infistar-design` (`86e8529`). Everything below was built and tested **offline**; nothing has been sent to
Infistar and no real key was read.

## Order and evidence

`native -> Devin (same model) -> Infistar (same model)`; for a GPT writer step with GPT out for the week the free
Claude flip comes before Infistar (below). Decided in `conductor_orca/quota.py`, only when native and Devin are both
out. A routing-table or receipt selector that is already Infistar is never started: the quota gate's last tier is the
only way in. The gate takes a table cell only on its own provider (native on the family's native pool, the fallback on
Devin); a cell naming Infistar or another provider is no lane (`table_lane_refused`). `--verbose` reports the tier that
chose (`detail.tier`), and dispatch refuses an Infistar target from any tier but `overflow`.

Infistar is chosen only if **all** of these hold:

| Condition | Otherwise |
| --- | --- |
| profile is `personal`, and its `providers_allowed` and `providers.json` list `infistar` for the role | wait (a request that names Infistar from another profile: exit 10, before any usage call, also with the tier turned off) |
| this `omp usage` reading shows every native account of the model, and every Devin account, at the weekly reserve (or `limitReached`) or over the 5h window. For native the caller's own `--rate-limited` / `--model-error` counts too (a handoff) | wait |
| that reading is complete and fresh for both pools: no account without usage or missing (also none last seen without a weekly number that the reading now leaves out, and every configured account, Codex A and B, present even on a fresh state), every bucket the model draws on reported for every account (Anthropic A and B in the Fable bucket: a missing bucket is unproven, not out), fetched within 15 minutes, no weekly window past its reset | wait (a GPT writer keeps the Claude flip on such a reading) |
| family is `claude` or `gpt`, the model is in `config/infistar-models.json`, and the context fits both Devin and the mapped Infistar limit | wait; `needs_split` over the Infistar limit |
| not parked, and this task is not held | wait |

The reading is judged at the time of the decision, after any wait for Orca or for the quota lock. A 5h window past its
reset by then is ignored altogether, so Devin is tried again: its number, and a `limitReached` beside a
weekly number once any window other than the weekly one has reset, whether that window carries a number or not (the
flag names no window). A `limitReached` with no weekly number next to a reset window waits.

Not evidence: a daily pacing threshold (native or Devin), `--rate-limited` or `--model-error` about Devin, an auth
refusal (`allowed: false` with no quota number), a 5xx, a context too big for Devin.

A task that is on Infistar stays there until it ends (or waits). The next task starts on native again.

Next to the other quota rules:

* An owner-released Devin reserve (`bin/reserve-override`, review roles) is used **before** Infistar. A task already on
  Infistar is never moved back by it mid-task.
* The GPT-out flip to Claude (owner 238/e5028) comes **before** Infistar. At a task boundary, with Codex A and B empty
  for the week and Devin under the writer reserve, a GPT writer step waits (`claude_flip_first`) and `dispatch` flips
  it. It uses Infistar for the same GPT model only when the Claude model it would flip to is out on native and Devin
  too, by the same evidence as above (`quota-gate --flip <selector>`; without it, every model of the flip table must be
  out). A Claude reading that is missing, stale or only paced is not "out". Roles that never flip (`verify`, `review`,
  `security`) and a task already running (a handoff never changes family) are not held back. A flipped Claude route may
  itself use Infistar.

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

Measured on omp 19.4.7 against a loopback fake, without the guard: a 408, 429 or 500 is sent six times, an empty answer
four times, slow response headers twice, and **no setting changes that**. An error answer that repeats the key back is
written to `~/.omp/logs`, the session transcript and stderr. Untyped custom providers also send extra "probe"
completions; in TUI mode one prompt sent four completions by default (title twice, composer prediction), which the
isolated config and `--no-title` bring to one.

So the attempt loads an in-process guard (`infistar-guard.ts`) that:

* sends one completion at a time and never the same body twice, writing `infistar-inflight.json` before it sends;
* latches the attempt (`infistar-latch.json`) on anything but a complete answer: any HTTP error, an error inside the
  stream, abort or timeout, network failure, cut, malformed or empty stream. The stream is read line by line as SSE;
* gives OMP a fixed 422 instead of what Infistar answered (body and headers are never passed on), and removes the key
  from the stream before OMP sees it: each streamed text field (`content`, `refusal`, reasoning, per choice) is
  filtered as one joined string, holding back a tail that could still begin the key until the next piece, the choice's
  `finish_reason` or `[DONE]`. Tool-call and function-call arguments are JSON that OMP decodes before the tool runs, so
  a `\uXXXX` escape can spell the key: each call is held back whole until its choice finishes, its arguments are
  decoded, every decoded string (object keys too) is filtered, and the call reaches OMP once, complete, re-encoded.
  Arguments that do not decode as JSON pass only if they hold no `\` at all; otherwise the stream fails and latches
  `unchecked_arguments`, so the tool never runs;
* runs `bin/infistar-check held` before every request: that is `infistar.blocked()`, the same park/hold decision the
  dispatch makes (latches, unfinished requests and transcript errors of every attempt), so an attempt that was already
  prepared or running stops too, also when the failure is known only from a transcript. Anything but "clear" sends
  nothing.

| Left behind | Effect | Cleared by |
| --- | --- | --- |
| 402, or an unreadable latch | **parked**: no attempt sends anything to Infistar | `bin/infistar-check release` |
| any other latch, or a request nobody finished | that task is **held** (the request may have been charged) | `bin/infistar-check release --task <id>` |

A latched session stays latched after a release; dispatch the task again. Interrupting a turn (Esc) is a request with
an unknown outcome, so it holds the task too. The task is named by `task.json`'s `lineage`, else its `id`; without
either, `dispatch` refuses Infistar.

## One writer, same scope

**Infistar never starts in a new worktree** (owner e5113). `bin/dispatch` exits 2 when the route is Infistar and
`--worktree` is `new-child` (the default) or `new-top-level`: create the worktree first, then pass `--worktree
id:<worktree-id>`. This holds for the selector that would run, whether or not the quota gate changed it. This is a
recorded exception, not a fix: a worktree that `dispatch` creates itself still skips the
open-agent check, so the refusal keeps Infistar away from that path.

An existing worktree must have **no open agent of any kind** (`orca agent list`, under the lock the Claude lane uses)
before the terminal is created; a handoff also asks before it stops the predecessor. The other direction holds too: in
a worktree an Infistar writer was ever started in (an attempt's `meta.json` names it), every launch (Claude, Codex,
Devin, a handoff) waits until Orca lists no open agent there, the predecessor a handoff proved exited aside. One
per-worktree lock is held from before that writer history is read until Orca's start receipt, also on a worktree
`dispatch` has just created for a Claude writer, so a first Infistar start cannot land between a launch reading the
history and acting on it. A launch that finds the lock taken exits 7. `task.json` needs `scope` for a
writer role, exactly as on the Claude lane.

OMP starts with `--tools read,glob,grep,todo,write,edit,bash --no-lsp` (edits in `replace` mode). The guard sends every
`write`, `edit` and `bash` call through `hooks/claude-code/conductor_guard.py` (exact file list, test, push, merge and
identity rules; worktree diff afterwards) and blocks any other tool that could write. Allowed outside the worktree:
this attempt's `scratch/` and the one checkpoint its `run.json` (`CONDUCTOR_RUN_FILE`) names. As on the Claude lane,
neither may be written through a symlink or a file with several hard links.

The guard is verified on 19.4.7 only. On another version `dispatch` parks, and `InstalledOmpTest` in
`tests/test_infistar.py` fails until it is re-verified and `OMP_VERSION` is updated.

## Ledger and OTel

The dispatch row carries `provider: infistar` and the selector. `bin/infistar-check settle [--dispatch <ctx>]` appends
what is new since the last settle (`tokens`, `usage: reported|unknown`, `requests`, `flags`) and emits one
`conductor.ledger` span per appended row, so it can run at any time without counting a request twice. `model_actual` is
the model name the answer itself carried on the wire (or a `responseModel` OMP copied from a response), else
`unknown`: OMP fills `message.model` with the model it asked for, so that is never evidence; a different model than mapped adds `infistar_model_mismatch`.
If any answer in a row lacks usage its total is `unknown`; that never blocks a later run. Settling is not automatic.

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

* **Not verified live:** the Infistar API (endpoints, ids, limits, error codes, usage fields, `reasoning_effort`) and
  the real Keychain read. The tests use a fake transport and a fake Orca. One offline smoke ran the real Orca
  (1.4.271) and OMP 19.4.7 against a loopback fake: `worker-start --terminal` was accepted from a bot chat and one
  prompt sent one request. Orca refuses that call from a session that is itself a worker, so only a coordinator or
  bot can dispatch to Infistar.
* **The Infistar terminal stays open.** Orca did not close it: `worker-stop` answered `stop_unknown` ("the worker
  terminal is external"). Close it (`orca terminal close`) when the work is done, or every later launch in that
  worktree is refused for the open agent.
* If `worker-start` is refused, the idle OMP terminal also stays open; its handle is in the printed command.
* The ledger's dispatch row has `model_actual: unknown`, as on every lane; `settle` records the model from the wire.
  Its `bot` is the policy profile's `bot`, not the chat that ran `dispatch`.
* The worker runs as the same macOS user, so it could run the same `security` command and read the key. Without a
  broker (dropped in `e5021`) nothing prevents that; revoke the key at Infistar if in doubt.
* There is no spending limit in this toolkit. The wallet balance is whatever Infistar enforces.
* The guard covers requests OMP sends through `fetch` to the provider URL, and the tool calls OMP reports to it. A
  program the worker runs is not covered: a script can write outside the scope (seen afterwards by the worktree diff,
  inside the worktree only) or send its own request.
* If OMP could not load the guard it would send unguarded. `dispatch` pins the version the load was verified on.
* The key filter covers the streamed text fields named above, as text, and tool arguments as decoded values. A key
  spelt across two different fields (or two argument values), or inside a structured `content` array, is not matched.
  Re-encoded arguments lose what JSON cannot round-trip (duplicate keys, integer digits past double precision).
* A worktree counts as used by Infistar from its first attempt on; after that, a launch there needs Orca to list no
  open agent at all. An unreadable attempt `meta.json` counts as used everywhere.
* A hold follows the task's lineage or id. The same work under a new one is not held.
