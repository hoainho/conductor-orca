# Operator rehearsal on the MiniMac

2027-01-01, synthetic Git projects only. Counts below are CLI invocations whose observed result matched the assertion, including deliberate refusals. The two terminal calls compared JSON read from a pseudo-terminal with JSON from a pipe. Other commands ran with stdin closed. These results cover the checked commands and fixtures only. No live routing, dispatch, release or owner approval was tested.

| Native SHA-256 prefix | Run | Matched | Unexpected | Blocked |
|---|---|---:|---:|---:|
| `3da4e6d0` | Protocol double, real Apple embeddings, 115 scripted and 1 terminal | 116 | 0 | 0 |
| `3da4e6d0` | Regular NanoBrain, 56 scripted and 1 terminal | 57 | 0 | 0 |
| `3da4e6d0` | Serve-only negative control | 2 | 0 | 0 |
| `88cfe19d` | Previous behavior, 112 scripted and 1 terminal | 113 | 0 | 0 |

**Prior failures remain significant.** On both legacy revisions, replacing the original checkout in place, upgrading and rolling back with the same path returned `rolled_back` even though the installed historical wrapper attempted to exec native policy-check. Denying that executable in the private sandbox exposed the attempt. Restoring the pristine checkout made historical verify pass. Exit 5 after a blocked wrapper-directory creation suggested repeating install, which returned 2 on the pending manifest. The previous release counted document plus local checkpoint as embedded without checking the server. Its pending advice also depended on verify passing while the memory check was failing. The prior audit explicitly expects this behavior. It provides no positive queue evidence.

**Current package.** Same-path plan and install and a mixed historical checkout returned 2 without project changes. Restoring each pinned checkout, verifying with it and planning with a separate Blood checkout succeeded. Help names the separate checkouts and queue. The injected exit 5 now instructs uninstall, conflict review, reinstall and verify. A modified wrapper triggered exit 4 and was preserved. Simulating a switch immediately before the final manifest exchange allowed the approved upgrade to finish. Offline rollback and historical verify preserved post-upgrade state. Both legacy installers returned usage 64 for status. Installed policy-check JSON matched before, during and after migration. The v9 Vietnamese handoff dry-run prompt, quota JSON, changed notice and silent repeat matched.

- Real NanoBrain returned healthy PostgreSQL, provider `ollama` and queue capacity 10000. One synthetic summary progressed from pending 1 to 0. Direct get and vsearch confirmed the same workspace, document ID, source, collection, summary and score ≥0.99. One local vector and one server embedding were reported. The separate serve-only process returned capacity 0. Plan and install refused with exit 3 and no install directory.
- The protocol double exercised a missing document, missing local vector, queued server work, stale ID/source/summary and low score. These yielded attention 1 and no unsupported recall. Wrong workspace, content conflict and damaged checkpoint returned 2. Service unready returned 3. Pending install returned 3 with local 1, server 0, pending 1, failed 0. Private content and raw query canaries stayed out of operator output and service payloads. The direct Blood unit test also exercised absent fields, null server count, mismatched counts and reported errors.
- A separate source build with Blood 0.0.29 passed check, 6/6 tests and offline release build. Full lint exited 1 with 11 warnings in other modules. The required two-boolean signature received advice only. This source build is independent of the lead package. The first staged `9cbdf054` executable was identified only. Earlier local integration runs used separately built binaries.

## Inputs and commands

Each CLI run copied required launchers, the native executable, rules, routing config and small fixtures into disposable clones. Local Git objects supplied `844e5a0427026e605097df9c1ef7f3b1f6049fee` and `39f3e3b432c0abaca352bc638798f39101717fdb`. Test children used sandbox-exec, private HOME and TMPDIR, and a single allowed loopback service port. The provider and NanoBrain used distinct ports. PostgreSQL used a private Unix socket with no TCP listener.

| Input | SHA-256 |
|---|---|
| Native installer and conductor-memory at `/private/tmp/cb-upgrade-check-txvru9tz/release` | `3da4e6d021708c9f689dc8e9ae3daf3421d13b516cc6f5dec8dbd7413c651d09` |
| Public installer | `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9` |
| Previous native installer at `/private/tmp/cb-upgrade-check-_z86qi8u/release` | `88cfe19d67f4a5b43d110dffd6d000447a450dd5f17f423e83876ecd783e7fd5` |
| NanoBrain v2026.12.1504 | `40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae` |
| PostgreSQL 16.16 postgres | `f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d` |
| psql | `95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7` |

These were the run-specific commands. Temporary paths are historical. For another rehearsal substitute new private copies and freshly printed instance directories. The negative launcher was a private copy of the same script with only `serve` changed to `serve --serve-only`. Start the two launchers in separate terminals. Stop both after the checks.

```sh
w=/private/tmp/conductor-ops.cq4YQkoe
python3 -IB blood/ops_ux/communication.py "$w/release" --baseline
python3 -IB blood/ops_ux/communication.py "$w/3da4e6d0"
sh blood/upgrade/instance.sh /private/tmp/cbnb.Dm4ClOLZ /private/tmp/cb-upgrade-check-txvru9tz/release/libexec/conductor-memory
sh "$w/negative.sh" /private/tmp/cbnb.Dm4ClOLZ "$w/3da4e6d0/libexec/conductor-memory"
python3 -IB blood/ops_ux/queue_check.py "$w/3da4e6d0" /private/tmp/cbnb.PxgsvsNe --serve-only
python3 -IB blood/ops_ux/queue_check.py "$w/3da4e6d0" /private/tmp/cbnb.Doh0ngVa
```

Both launchers exited 0 on interrupt. Both PostgreSQL logs reported shutdown, their PID files disappeared and both pairs of private NanoBrain and provider processes stopped.
