# Blood candidate build for clean main integration

Use a dedicated clone based on main `844e5a0427026e605097df9c1ef7f3b1f6049fee` with the reviewed Blood sources and `blood/ops_ux/ops_status.blood` (SHA-256 `9d3cd3954c547440c2917babafde010c5d4b2a5165c583ee0c43a0fbb4f0f8ac`). The operator module is maintained separately. The source snapshot on the v9 development branch is for assembly only. Avoid importing its parent history or staging operator settings. Assembly clones committed HEAD into a new private directory. Keep the project, the Python toolkit in use and the new package separate.

## Inputs

* Tested locally on macOS 27.2 arm64 with Apple Swift 6.4.4 and Command Line Tools, Python 3.12 for build and fixtures and Git 2.54. Use the [anomalyco/Blood v0.0.29 arm64 archive](https://github.com/anomalyco/blood/releases/download/v0.0.29/blood-0.0.29-macos-arm64.tar.gz). SHA-256 must be `f9d08c66232ecf20ac9b57653e9556fd1f21e956e72cae2ba7cf829e303e7e86`.
* Supply libyaml 0.2.7 and PCRE2 10.50 under `$BLOOD_NATIVE_PREFIX/{libyaml,pcre2}/{include,lib}`. The default is the arm64 Homebrew opt directory. The build checks headers and static archives against the four SHA-256 values in `standalone_build.py`. The test libraries were built for macOS 27. Linker warnings about the compiler's lower deployment target do not establish older system support.
* Main supplies the base schemas, installer, fixtures, rules and launcher layout. `portable/` holds v9's expanded profile and ledger schemas, the extracted declarative report-glue patterns and four templates, routing rules without account order or labels, a per-run observer overlay and unapproved retention with no paths. No approval, scheduled job or host protection list is distributed. Review site-specific routing, durable repositories and protected worktrees before enabling any maintenance. Preserve all previous protections separately.

## Offline build

From the clean integration clone set ARCHIVE to the absolute verified compiler archive. All generated files stay under a new private `.scratch` directory. The scripts do not clone any external repository or need a v9 object for building. Custom local dependency prefixes are permitted when the byte hashes match.

```sh
umask 077
W=$(python3 -IBS blood/standalone_build.py "$ARCHIVE") || exit 1
R=$(python3 -IBS blood/integrate.py "$W") || exit 1
python3 -IBS blood/upgrade/offline.py "$R" || exit 1
TK="$R"
printf 'Blood toolkit: %s\n' "$TK"
"$R/bin/conductor-install" --help-management
shasum -a 256 "$R/native-bin/conductor-install" "$R/docs/blood-upgrade.md"
```

The offline check runs all 24 launchers and checks that a fresh plan and install stop without a NanoBrain port. It does not verify a running service. Keep the generated toolkit at the printed path for the lifetime of the installation, including rollback. Do not clean its parent `.scratch` directory. Use this `TK` for [NanoBrain setup, installation, upgrade, verification and removal](upgrade/guide.md).

The staged checkout includes the main reference modules and test data. Twenty-four normal command wrappers, the seven installed routes, the owned Claude guard and the embedding provider run native code. The Python-path shim exists for explicit interpreter callers. Configured external Python programs still require their interpreters. This procedure does not deploy or switch an installation.

## Synthetic acceptance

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
