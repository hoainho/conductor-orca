# Blood candidate build for clean main integration

Start at the root of a dedicated, trusted, clean Git clone of the reviewed release. The source installer runs Python. Use the generated toolkit for Blood. To start with Python and migrate later, [install from the pinned reference checkout](../docs/install.md#choose-the-toolkit-before-installing). Keep the project, original toolkit and new package separate.

## Inputs

* The tracked operator module `blood/ops_ux/ops_status.blood` has SHA-256 `9d3cd3954c547440c2917babafde010c5d4b2a5165c583ee0c43a0fbb4f0f8ac`. Keep the module in the reviewed source tree.
* Tested locally on macOS 27.2 arm64 with Apple Swift 6.4.4 and Command Line Tools, Python 3.12 for build and fixtures and Git 2.54. Use the [anomalyco/Blood v0.0.29 arm64 archive](https://github.com/anomalyco/blood/releases/download/v0.0.29/blood-0.0.29-macos-arm64.tar.gz). SHA-256 must be `f9d08c66232ecf20ac9b57653e9556fd1f21e956e72cae2ba7cf829e303e7e86`.
* Supply libyaml 0.2.7 and PCRE2 10.50 under `$BLOOD_NATIVE_PREFIX/{libyaml,pcre2}/{include,lib}`. The default is the arm64 Homebrew opt directory. The build checks headers and static archives against the four SHA-256 values in `standalone_build.py`. The test libraries were built for macOS 27. Linker warnings about the compiler's lower deployment target do not establish older system support.
* Main supplies the base schemas, installer, fixtures, rules and launcher layout. `portable/` holds v9's expanded profile and ledger schemas, the extracted declarative report-glue patterns and four templates, routing rules without account order or labels, a per-run observer overlay and unapproved retention with no paths. No approval, scheduled job or host protection list is distributed. Review site-specific routing, durable repositories and protected worktrees before enabling any maintenance. Preserve all previous protections separately.

## Offline build

Set ARCHIVE to the absolute path of the verified compiler archive outside the clone. Use Git with `clone --revision`. Assembly clones the exact local HEAD into private staging, builds from its tracked files and publishes under `.scratch` only after matching the native commands, installed launcher, guard and memory executable. It accepts no prebuilt directory. No external repository or v9 object is needed. Custom local dependency prefixes must match the pinned hashes.

```sh
umask 077
R=$(python3 -IBS blood/integrate.py "$ARCHIVE") || exit 1
python3 -IBS blood/upgrade/offline.py "$R" "$ARCHIVE" || exit 1
TK="$R"
printf 'Blood toolkit: %s\n' "$TK"
"$R/bin/conductor-install" --help-management
cat "$R/blood-release.json"
shasum -a 256 "$R/native-bin/conductor-install" "$R/libexec/conductor-memory" "$R/bin/conductor-install" "$R/docs/blood-upgrade.md"
```

Always run the offline check from the trusted clean source clone with the same toolchain. It independently rebuilds in temporary storage and checks Git identity, file set, executable bits and file bytes before running the 24 launchers and missing-port tests. The generated checkout has deliberate overlays and appears dirty. Neither its Git ID nor its release record alone proves its contents. On mismatch stop and preserve both copies for inspection. The standalone compiler driver alone produces development outputs only.

The offline check does not verify a running service. Keep the generated toolkit at the printed path for the lifetime of the installation, including rollback. Do not clean its parent `.scratch` directory. Use this `TK` for [NanoBrain setup, installation, upgrade, verification and removal](upgrade/guide.md). Use installed `verify` and `plan --status` for memory health. The `detect` toolkit level covers the commands and fixtures only.

The staged checkout includes the main reference modules and test data. Twenty-four normal command wrappers, the seven installed routes, the owned Claude guard and the embedding provider run native code. The Python-path shim exists for explicit interpreter callers. Configured external Python programs still require their interpreters. This procedure does not deploy or switch an installation.

## Synthetic acceptance

For packaging regressions use a disposable clean source clone with the main pin available and PyYAML installed. Set PRIOR_BUILD to a private older standalone directory with a different `bin/report-check`. The test reads those bytes without running them, checks mixed packages against a clean rebuild and exercises both Python installation routes on temporary Git projects with no NanoBrain port.

```sh
python3 -IB blood/upgrade/packaging.py "$R" "$ARCHIVE" "$PRIOR_BUILD"
```

Use private disposable storage and a synthetic package under the macOS temporary directory. Supply a freshly prepared, private fixture prefix named `cbnb.XXXXXXXX` directly under `/private/tmp` with only the verified NanoBrain v2026.12.1504 binary and `pg/` containing PostgreSQL 16.16 and pgvector 0.8.1. The fixture script checks the executable hashes and creates its own separate socket-only test database and sandboxed local workers. Never use a running installation. In one terminal run

```sh
sh blood/upgrade/instance.sh "$FIXTURE_PREFIX" "$R/libexec/conductor-memory"
```

Use the newly printed directory as N. In another terminal run

```sh
python3 -IB blood/upgrade/portability.py "$N" "$R"
```

Stop only this fixture with Control-C when done. Keep the fixture open if running additional checks. The historical comparison driver needs a separate private test checkout containing both exact historical Git objects (`844e5a04` and `39f3e3b4`). Only in that test checkout run

```sh
python3 -IB blood/upgrade/portability.py "$N" "$R" --with-historical-pins
python3 -IB blood/upgrade/outage.py "$FIXTURE_PREFIX/pg" "$R/native-bin/conductor-install"
python3 -IB blood/upgrade/retrieval.py "$N" "$R/native-bin/conductor-install" "$FIXTURE_PREFIX/pg"
```

The latter two scripts create their own private copies on the historical reference tree. Outage starts and stops its own service. The unsupported revision test substitutes a simulated manifest value only. Validate release identity, historical rollback, actual service mappings, credentials isolation, and account-path writes independently before accepting a release.
