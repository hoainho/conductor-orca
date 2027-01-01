# Operator retest of cb97470a

MiniMac, 2027-01-01. **224 CLI invocations matched expectations, zero unexpected results and zero blocked in the final runs.** Counts include intentional refusals and repeated steps across suites. They are invocation counts, not unique scenarios. Prior results remain in [EVIDENCE.md](EVIDENCE.md).

| Build | Protocol fixture | Real queue | Real serve-only | Additional linked-guide rehearsal | Total |
|---|---:|---:|---:|---:|---:|
| cb97470a | 115 scripted + 1 terminal | 56 scripted + 1 terminal | 2 | 49 | 224 |
| 3da4e6d0, earlier run | 116 | 57 | 2 | — | 175 |
| 88cfe19d, prior behavior audit | 113 | — | — | — | 113 |

The earlier audit reproduced unsafe same-path rollback and misleading recovery advice. Its passing assertions describe that old behavior. Neither earlier package was rerun here. Production, live routing, dispatch, ordinary guest-account acceptance, semantic quality in Vietnamese and performance were outside this test.

## What the operator sees

- **Discovery.** The first links in packaged AGENTS.md, README.md and docs/install.md all resolved to the hashed guide. The four help calls exited 0. Plain `--help` points to docs/install.md. Neither it nor `plan --help` or `install --help` advertises the management switches. A CLI-only user must know `--help-management` or follow the documentation link. The dedicated help names the two checkouts, port, provider, queue, status, recall, upgrade and rollback.
- **Prerequisites.** The installer does not provision the database or services. First set up the private database with pgvector, start the local provider, configure and start regular NanoBrain with its embedding queue, then export its port. Missing port, policy or OMP input gave 3. A separate healthy serve-only process had queue capacity 0 and refused both plan and install with 3 before creating an install directory.
- **Fresh project.** Plan, approved install and verify take three commands after setup. No interactive answers were needed. Denying creation of the wrapper directory in the disposable project forced exit 5 with a pending manifest. The JSON directed uninstall, preservation on exit 4, reinstall and verify. Verify failed with 1 and a direct retry refused with 2. Uninstall to exit 0, re-plan, reinstall with rules and verify passed. A separate edited-wrapper test retained the conflict with exit 4. The installed ledger append fixture automatically refreshed one summary without manual reindexing. The guide's recall query returned untrusted evidence. State and the private index remained after removal.
- **Before a legacy update.** Keep the original checkout unchanged. Historical verify, separate Blood plan and approved install with `--upgrade-from`, then Blood verify take four commands. Main `844e5a0427026e605097df9c1ef7f3b1f6049fee` and v9 `39f3e3b432c0abaca352bc638798f39101717fdb` both rejected legacy `plan --status` with 64. Use the separate package for management. Both preserved installed policy JSON and project state through an interrupted switch and offline rollback.
- **After an in-place replacement.** Both same-path plan and install refused with 2 without changing the project. A separate installer also refused the mixed original tree. The instructions to stop writers, preserve the replacement offline, restore the exact revision at its original path and run historical verify were actionable in both fixtures. From there the full separate-checkout migration, status, rollback plan, approved rollback and historical verify succeeded. Restoration is a manual prerequisite. There is no automatic reset or same-path switch.
- **Communication.** Terminal and scripted status agreed. A standalone status verb returned usage 64. The v9 dry-run handoff prompt, Vietnamese quota notice, JSON and silent repeat matched. These tests used fixture inputs and sent no notices.

## Memory evidence and limits

Regular NanoBrain reported v2026.12.1504, healthy PostgreSQL, provider `ollama` and queue capacity 10000. A fresh plan returned `server_embedded: null` with `server_check: unverified`. A typed approved summary moved status from attention 1 with one pending to ready 0 with one local vector, one server embedding and one confirmed pair. Direct get and vsearch matched workspace, source path, document ID, collection, exact summary and score ≥0.99. The real service also handled both historical migrations.

The protocol double separately held back server confirmation with a local vector present. Install reported 3 with local 1, server 0, pending 1, failed 0. Missing or stale hits, wrong document ID, changed snippet, low score and missing local checkpoint never produced confirmed recall. Cross-project hits, changed content and damaged checkpoints refused with 2. The initial suite stopped because the previous test expected the word “conflict”. The new reply was “unverified document revision; restore original inputs and review”. The regression now accepts exactly either known refusal and still checks exit 2, unchanged project state and absence of the private content canary. Aborted diagnostic attempts are excluded from the counts.

## Identities and replay

Hashes matched on the immutable input and the private release copy. The requested read-only service inputs also matched.

| Component | SHA-256 |
|---|---|
| native-bin/conductor-install and libexec/conductor-memory | `cb97470a23d9bc0f6927509d29fc668c9eb30e9f5926780ffff7e81cbb4d4fee` |
| bin/conductor-install | `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9` |
| docs/blood-upgrade.md | `d1dd9ca4b04f73058b0592ef0091853ff9cdf1d19439b3f70a9512d1d94a020e` |
| PostgreSQL 16.16 pg/bin/postgres | `f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d` |
| NanoBrain v2026.12.1504 | `40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae` |

Historical commands below used private copies of the required launchers, fixtures, rules, routing config, docs and executables. Use fresh private copies and newly printed service roots on any replay. The regular launcher copied the specified provider into its own instance before execution. For the negative control a private copy of the launcher changed only the NanoBrain invocation to `serve --serve-only`. Each foreground launcher ran in its own terminal.

```sh
w=/private/tmp/ops-cb97470a.mgIHy8lZ
t="$w/release"
python3 -IB blood/ops_ux/communication.py "$t"
sh blood/upgrade/instance.sh /private/tmp/cbnb.Dm4ClOLZ /private/tmp/cb-upgrade-check-b6l4u753/release/libexec/conductor-memory
sh "$w/negative.sh" /private/tmp/cbnb.Dm4ClOLZ "$t/libexec/conductor-memory"
python3 -IB blood/ops_ux/queue_check.py "$t" /private/tmp/cbnb.Cjz9qnoz
python3 -IB blood/ops_ux/queue_check.py "$t" /private/tmp/cbnb.TJgQFDIE --serve-only
python3 -IBu blood/ops_ux/guide_check.py "$t" /private/tmp/cbnb.Cjz9qnoz
```

Regular service and provider used loopback ports 50703 and 50704. Serve-only and its provider used 51104 and 51105. Each PostgreSQL cluster listened only on its private Unix socket. After interrupting both launchers, both exited 0, both PostgreSQL logs reported shutdown, both postmaster PID files were absent and neither service nor provider PID remained active.
