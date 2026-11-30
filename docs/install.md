# Installing conductor-orca (agent recipe)

Entrypoint for agents: [`AGENTS.md`](../AGENTS.md). Tool: `bin/conductor-install` (stdlib Python, `conductor_orca/install.py`). It adds no platform: it copies nothing, installs no package, and reuses the existing gates, schemas and JSON outputs.

## Components and data flow

```
                 read-only inputs                        project-local install (the only writes)
  policy dir  ──┐ providers.json aliases.json            <project>/.conductor-orca/
  (owner-owned) │ profiles/ playbook.md                    bin/<gate>      sh wrapper: sets env, execs <toolkit>/bin/<gate>
  omp config  ──┤ modelRoles, fallbackChains               manifest.json   schema install-manifest/1 (paths, sha256, toolkit commit)
                ▼                                          state/          ledger, judge.log, otel.log (created by gates at run time)
  TOOLKIT  (this checkout, never modified)               <project>/.omp/rules/*.md  symlinks to <toolkit>/rules/ttsr (opt-in)
   policy-check  pick  alias-guard  report-check ──► JSON on stdout + exit code (the decision)
   ledger-append ──► state/orca-ledger.jsonl          context-pack, jev-ask ──► advisory only
                │
  ORCA/OMP ADAPTER (optional, external)   Orca app + `orca` CLI run workers; omp resolves `@role` models and loads .omp/rules
                │  read-only detection: orca status / worktree current / orchestration worker-list|worker-show, omp ttsr list
  PHOENIX (optional, external)            docker compose ops/observability: Collector 127.0.0.1:4318 → Phoenix 127.0.0.1:6006
                                          metadata-only spans; nothing here is required by, or started by, the installer
```

| Component | Source of truth | Installed by this tool | Needed for |
|---|---|---|---|
| Toolkit | this repo; contracts in `schemas/` | yes: wrappers + manifest | every gate; works without Orca, omp or Phoenix |
| Policy | owner's policy dir | never | `policy-check`, `pick`, `alias-guard`, `ledger-append` |
| Orca/omp adapter | Orca app, `~/.omp/agent/config.yml` | never; only `rules/ttsr` symlinks, opt-in, project scope | dispatching workers; TTSR early warnings |
| Phoenix | `docs/observability.md` | never | optional trace viewing |

Authority order is unchanged: exit codes of `policy-check`, `pick`, `alias-guard`, `report-check` decide; Jev, TTSR and context packs only advise.

## Prerequisites and inputs

| Need | Check | Missing means |
|---|---|---|
| Python >= 3.8 (tested 3.12) with PyYAML | `python3 -c 'import yaml'` | exit 3, nothing written |
| git on PATH; toolkit is a git checkout | `git -C <toolkit> rev-parse HEAD` | exit 3 |
| Policy dir with `providers.json`, `aliases.json` | `--policy-dir` / `POLICY_DIR` (default `~/.orca/bots/nho/policy`) | exit 3 |
| omp config with a `modelRoles` object | `--omp-config` / `OMP_CONFIG` (default `~/.omp/agent/config.yml`) | exit 3 |
| Target: top level of an existing git work tree | you create it (`git init`) | exit 2 |

Nothing needs secrets, accounts or network. Rehearse with `--policy-dir tests/fixtures/policy --omp-config tests/fixtures/omp.yml`.

## Recipe

```sh
TK=/path/to/toolkit-checkout; P=/path/to/project-git-root
export POLICY_DIR=$TK/tests/fixtures/policy OMP_CONFIG=$TK/tests/fixtures/omp.yml   # rehearsal inputs; omit for real policy
$TK/bin/conductor-install plan    --target $P --with-omp-rules   # 0 = planned/unchanged; lists all 17 writes
$TK/bin/conductor-install install --target $P --with-omp-rules   # 0 = installed|unchanged
$TK/bin/conductor-install verify  --target $P                    # 0 = pass; manifest + synthetic smoke
$TK/bin/conductor-install detect  --probe --target $P --require toolkit:usable
$P/.conductor-orca/bin/policy-check --json                       # the installed gate, live policy
```

Exit codes (JSON on stdout, one object):

| Code | Meaning | Written? |
|---|---|---|
| 0 | ok; `verdict` is `planned`, `installed`, `unchanged`, `uninstalled`, `not_installed`, `pass` | per verb |
| 1 | `verify` failed a check, or a `detect --require` is unmet | no |
| 2 | refused: unsafe target, conflicting or modified file, invalid manifest or manifest path escaping the target | no |
| 3 | missing prerequisite or unreadable input | no |
| 4 | partial `uninstall`: modified entries were kept | partly |
| 64 | usage error | no |

`verify` evidence (all `ok: true`): `manifest` status complete; `entries` every recorded file/symlink matches its sha256/target and none dangles; `toolkit_commit` equal to the commit recorded at install; `smoke:*` run the installed wrappers against bundled synthetic fixtures with temp state (policy validates, `pick` selects `anthropic/claude-sonnet-5-5:high`, `pick review` without `--against` exits 2, a fixture report passes `report-check`, `ledger-append` writes one line to a temp ledger). `--live` additionally runs `policy-check` on the real policy; with `--profile` also `pick` and `alias-guard`. `--omp` additionally runs `omp ttsr list` in the target and requires every installed rule to resolve to this toolkit.

## Owned writes and side effects (complete list)

At `install` (all inside `<project>`; verified `plan` shows the same list):

1. `.conductor-orca/`, `.conductor-orca/bin/` directories.
2. `.conductor-orca/bin/{policy-check,pick,alias-guard,report-check,context-pack,jev-ask,ledger-append}`: generated `sh` wrappers, mode 0755. Each exports `POLICY_DIR`, `ALIASES_JSON`, `OMP_CONFIG`, `ORCA_LEDGER`, `JEV_LOG`, `CONDUCTOR_OTEL_LOG` (caller values win; ledger and logs default to `.conductor-orca/state/`, not `~/.conductor/`) and `exec` the toolkit script.
3. `.conductor-orca/manifest.json`: written first with `status: pending`, last with `complete`; atomic replace.
4. Only with `--with-omp-rules`: `.omp/`, `.omp/rules/`, six symlinks `.omp/rules/<rule>.md` → `<toolkit>/rules/ttsr/<rule>.md`.

At run time of an installed gate: `state/orca-ledger.jsonl` (`ledger-append`), `state/judge.log` (`jev-ask`), `state/otel.log` (dropped-span notes). Not run by `install`, `verify` or `detect`.

Deliberately not done: no write to HOME, `~/.omp`, `~/.orca`, `~/.conductor`, `~/.ssh`, git config or hooks (`install-pre-push` stays a separate, explicit step), no PATH or shell-profile edit, no `pip`/`npm`, no sudo, no Orca/omp/Docker state change, no provider call, no telemetry enablement, no policy or profile edit (`new-profile --apply` stays owner-approved). The wrappers of `jev-ask` and `context-pack` call Jev/NanoBrain when an agent runs them; `jev-ask` also emits a loopback-only metadata span when a Collector listens (existing behavior of the toolkit, unchanged). Add `.conductor-orca/state/` to the project's ignore list if you do not want ledger lines committed; the installer does not edit `.gitignore`.

Read-only probes by `detect --probe` / `verify --omp`: `omp ttsr list` (omp may create its own cache under its home on first use), `orca status`, `orca worktree current`, `orca orchestration worker-list --limit 1`, `orca orchestration worker-show --dispatch <id>`, `docker compose ps -q`, GET `127.0.0.1:6006/healthz` and `/v1/projects`, TCP connect to `127.0.0.1:4318`. No launch, stop, release, send or dispatch command is ever issued.

Target refusals (exit 2, before any write): not an existing directory; filesystem root; HOME or an ancestor of HOME; inside `~/.ssh .gnupg .aws .omp .orca .claude .codex .conductor .nano-brain .config .local .cache Library`; inside `/System /usr /bin /sbin /etc /Library /Applications /opt`; overlaps the toolkit checkout, the policy dir or the omp config; not the top level of a git work tree (a subdirectory is refused). Symlinks are resolved first, and manifest paths may not escape the target or cross a symlink. An existing file at an owned path that the installer did not write, or that changed since, refuses the whole install; nothing is overwritten.

## Retry and rollback

- Rerun is safe: identical state returns `unchanged` and writes nothing. An interrupted install leaves `manifest.json` at `pending` (written before any other file) and possibly some owned files; `verify` fails, rerunning `install` completes it (tested by deleting owned files and marking the manifest pending).
- Options are additive: rerunning without `--with-omp-rules` keeps rules already installed.
- A toolkit update changes the recorded commit: `verify` reports `toolkit_commit` mismatch; run `install` again (wrappers are regenerated only if their content changed).
- `uninstall` removes exactly the files, symlinks and directories it created, only while they still match the manifest. Modified entries, `state/` and user files stay; exit 4 lists them and the manifest keeps the remaining entries. Directories that existed before install are never removed.
- Refusal (2) and missing prerequisite (3) need no cleanup. Fix the cause named in `error` (move or delete the conflicting file yourself, or choose another target) and rerun.

## Detecting Orca and validating the integration

`bin/conductor-install detect [--probe] [--target P] [--profile p] [--dispatch id] [--require component:level]` prints, per component (`toolkit`, `policy`, `orca`, `omp_adapter`, `phoenix`), a `level` and the checks behind it. A level is reached only when every check at it and below passed.

| Level | Meaning | Evidence |
|---|---|---|
| `available` | binary or file exists | `orca --version`, `omp --version`, `docker`, toolkit commit, policy files |
| `configured` | state is set up | manifest intact; `policy-check` verdict pass; `orca status` runtime reachable; omp `modelRoles.implement` set; Phoenix compose containers running |
| `usable` | a read-only call works | synthetic smoke passes; `orca worktree current` and `orchestration worker-list` return `ok` for the target; `omp ttsr list` loads and discovers the installed rules; Phoenix `/healthz` 200 and Collector port open; `alias-guard` pass for `--profile` |
| `proven` | independent evidence of use | `worker-show --dispatch <id>` returns `ok` (Orca recorded it); `effective.agent == "omp"` there (adapter proven); Phoenix lists project `conductor-<profile>` (ingestion happened at some time, freshness not checked); live `policy-check` exit 0 |

Without `--probe`, `detect` runs no external command beyond version checks and the synthetic smoke, so `orca`/`omp_adapter`/`phoenix` stay at most `available`. `null` checks mean "not attempted" and block the level. Rules for agents: an `orca` level of `usable` says the API answers, not that a worker will run; only a dispatch you did not fabricate (id from `orca orchestration worker-start`, then `--dispatch`) proves it. The toolkit gates never need Orca: `toolkit:usable` is enough to run them.

Typical gate: `detect --probe --target $P --dispatch $ID --require toolkit:usable --require orca:usable --require omp_adapter:proven`; exit 1 lists `requirements_unmet`.

## Known limits

- Installed gates still read live policy and omp config by absolute path; moving the policy dir needs a reinstall (or `POLICY_DIR` per call).
- `--with-omp-rules` rules are inert until omp's `judge` role resolves to Jev (see README); the installer does not change that role.
- `detect` cannot prove Phoenix freshness or that a worker obeyed a rule; those need a dated run (`docs/observability.md`, `scripts/validate_ttsr.py`).
- The live policy must pass `bin/policy-check` for `policy:configured`. A checkout whose `providers.schema.json` still requires `limits.max_workers_* >= 1` fails a live policy that sets them to `0` (a toolkit-version issue, not an install issue; fixture-based install and smoke are unaffected).
