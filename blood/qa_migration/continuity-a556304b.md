# Existing a556304b Python installations

**No supported transition through main preserves this installation's identity.** Keep the original checkout and manifest, continue using the verified Python commands and wait for explicit support. A new project can start with the verified native package or use the documented pinned-main Python checkout from the outset.

## Why the distinction matters

In the reviewed source, `docs/install.md:5–18` limits the main-pin recipe to new installations and explicitly forbids changing ownership by reinstalling or substituting the pin. The general Python move procedure on line 132 does not qualify an unsupported installation for Blood. Even if ledger data survived such a replacement, the resulting installation would have a different owner.

The native implementation checks the recorded commit before the original path and clean checkout in `blood/standalone/install_snapshot.blood:46–75`. The only qualified revisions are main `844e5a0427026e605097df9c1ef7f3b1f6049fee` and historical v9 `39f3e3b432c0abaca352bc638798f39101717fdb`. Rollback uses the exact pre-upgrade manifest in `.blood-v1/original` (`install_upgrade.blood:19–35,60–74`). A main-owned snapshot would restore main. It could not restore the original a556304b executable provenance.

## Focused reproduction

[Four cases passed](continuity-a556304b.json), with zero failures or blocks. Two passes are expected refusals. Each installation had its own exact clean checkout. After the genuine Python installer and writers produced two rows including one pending task, the harness retained each baseline offline and copied it back at its recorded path with identical bytes, ownership, modes and links. Only the copies received the experimental commands. No manifest or ID was edited.

| Authentic original | Plain | With OMP rules |
| --- | --- | --- |
| a556304bc2dd0de1a53e579e656d91571826079d | Both commands refused, 45 entries unchanged | Both commands refused, 54 entries unchanged |
| Separate new installation at 844e5a04 | Upgrade and rollback passed, four rows retained | Upgrade and rollback passed, four rows retained |

On the existing a556304b copies, `plan --target "$P" --upgrade-from "$OLD"` and `install --target "$P" --upgrade-from "$OLD"` from the separate verified package returned exit 2, unsupported recorded revision. No index or snapshot appeared. Original Python verify and another append succeeded. The original ledger prefix and pending task survived. On the main controls two original rows indexed automatically and the native append raised the verified server count to three. Rollback restored the exact main manifest and Python execution with native execution denied. A further historical append brought the total to four. Every row carried its actual original policy commit. All four baselines and all four source checkouts remained unchanged.

The source README and AGENTS line 3, installation guide and fresh plan and install responses clearly identify the choice for new users. An identical later Python plan reports unchanged without repeating the warning. Generic CLI help points to docs/install.md. Keep TK set to OLD when following the subsequent generic Python recipe. The source and native package share a Git ID, so use the verified package path for Blood.

**Narrow recommendation for a future package.** Qualify exactly the clean Python revision a556304bc2dd0de1a53e579e656d91571826079d as an additional origin in a subsequent reviewed release, subject to full compatibility tests. Across bin, conductor_orca, rules, schemas and tests/fixtures the only difference from main is four added advisory lines in conductor_orca/install.py. Identical launcher hashes cannot prove ownership. Require the original path, exact commit and clean tracked Python tree, original manifest and valid owned entries, and reject packaged overlays. Keep the original snapshot for rollback. Test both rule modes, post-upgrade writes, modified sources and wrong checkout refusals. Retain the explicit PR 10 refusal. No product changes or unqualified conversion were exercised.

## Exact rerun

```sh
F=/private/tmp/cbpack.nbnChX3Z
R="$F/release/.scratch/candidate-9acqvvq8/toolkit"
B=/private/tmp/cbnb.Dm4ClOLZ
export QA_MIGRATION_MANIFEST="$F/package.sha256" QA_MIGRATION_ARCHIVE="$PWD/.scratch/blood.tar.gz"
git -C "$F/release" diff 844e5a0427026e605097df9c1ef7f3b1f6049fee HEAD -- bin conductor_orca schemas rules tests/fixtures
python3 -IB blood/qa_migration/continuity.py "$F/release" "$R" "$B"
```

All 293 package hashes matched before and after testing. The private service used the pinned matching provider and dedicated queue, then stopped. No external calls, PR 10 runs, rebuilds or broad acceptance suites were needed. Prior QA compiler extractions used temporary qamig roots. None remained before or after this run, so retained duplicate extractions total 0 bytes. The shared compressed input remains untouched at 131,539,117 bytes.
