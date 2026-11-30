# AGENTS.md: installing conductor-orca (start here)

Task "install / verify / roll back conductor-orca for a project": use `bin/conductor-install`. Full recipe, side-effect list and architecture: [`docs/install.md`](docs/install.md). Do not start from the README; it documents each gate, not installation.

```sh
bin/conductor-install detect --probe --target <project> --profile <p>   # read-only: available/configured/usable/proven per component
bin/conductor-install plan    --target <project> [--with-omp-rules]     # dry run: every write, nothing changed
bin/conductor-install install --target <project> [--with-omp-rules]     # idempotent
bin/conductor-install verify  --target <project>                        # manifest integrity + synthetic gate smoke test
bin/conductor-install uninstall --target <project>                      # removes only unmodified entries it wrote
```

Rules for you, the agent:

- `<project>` must be the top level of an existing git work tree that is not HOME or an ancestor, not under `~/.ssh ~/.omp ~/.orca ~/.config ~/Library ...`, not this toolkit and not a policy or omp-config directory. Otherwise exit 2 and nothing is written.
- Writes happen only under `<project>/.conductor-orca/` and, with `--with-omp-rules`, `<project>/.omp/rules/*.md` (symlinks into this checkout). Never HOME, global omp config, git config or hooks, accounts, PATH, or telemetry settings.
- Inputs are read-only: policy dir (`POLICY_DIR` or `--policy-dir`) and omp config (`OMP_CONFIG` or `--omp-config`). Rehearse with `tests/fixtures/policy` and `tests/fixtures/omp.yml`; use the owner's real policy only when the owner asked.
- Exit codes: 0 ok, 1 verify or `--require` failed, 2 refused (unsafe target or conflict), 3 missing prerequisite, 4 partial uninstall, 64 usage. Output is JSON on stdout.
- "Installed" is not "working". Report the level `detect` returns per component (`available` < `configured` < `usable` < `proven`) and never a higher one.
- Never push, merge, run `git config --local`, or add co-author trailers. `bin/alias-guard` and `rules/ttsr/` exist for that.
