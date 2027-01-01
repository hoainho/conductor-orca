# Local project and growth trials

Use a clean development source at a002006018c7d82affca16749bba05dadd46e7b6 plus local assembly objects. No peer checkout is needed. Use zsh and the binary-only PG prefix B documented in the previous rehearsal. The clean combined build uses the exact ebf1963252a55e05da066eb4f841dcc2cc8d70ae tree. It includes the coordinated receipt limit in origin_ids. The patch context only keeps the old query signature. The held retrieval changes are excluded. The two assembly trees are synthetic private Git commits. Commit metadata may vary on reproduction. Compare trees and native hashes.

```sh
J=$(mktemp -d /private/tmp/cb-scope.XXXXXXXX)
(
set -eu;umask 077; T=$(mktemp -d "$J/combined.XXXXXXXX");echo "$T" > "$J/latest"
mkdir "$T/code";git archive ebf1963252a55e05da066eb4f841dcc2cc8d70ae | tar -x -C "$T/code"
git diff -U1 --binary f58a969e a002006 -- blood/standalone blood/upgrade |sed '/^ fn index_run(/s/supported:bool,term:str/supported:bool,filter:str/' >"$T/delta"
( cd "$T/code"; git apply -C1 "$T/delta"
python3 -IB - <<'PY'
from pathlib import Path
p=Path('blood/standalone/install_history.blood')
assert p.read_text().count('parts.len()<=520')==1
p.write_text(p.read_text().replace('parts.len()<=520','parts.len()<=source_parts_limit()'))
PY
)
ARCH="$PWD/.scratch/blood.tar.gz"; export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_ALLOW_PROTOCOL=file HOME="$T" TMPDIR="$T" GIT_AUTHOR_NAME=Fixture GIT_AUTHOR_EMAIL=fixture@example.invalid GIT_COMMITTER_NAME=Fixture GIT_COMMITTER_EMAIL=fixture@example.invalid
cd "$T/code";git init -q;git add -- .;git commit -qm 'Synthetic combined rehearsal';git log -1 --format='%H %T'
python3 -IBS blood/integrate.py "$ARCH" >"$T/kit-path" 2>"$T/build.log" || { tail -15 "$T/build.log";exit 1; }
kit=$(cat "$T/kit-path");ditto "$kit" "$J/verified-toolkit";shasum -a256 "$J/verified-toolkit"/{native-bin/conductor-install,bin/conductor-install,libexec/conductor-memory,docs/blood-upgrade.md};echo "$T" >"$J/cleanbuild"
)
```

Expected tree fc7aebd562497f1fcf38f2536bc0b15319d51f92, executable b3730557. Blood 0.0.29 check passed, 8 tests executed and passed with 0 skipped. There were 234 lint suggestions and 52 linker warnings. The four file hashes are in rehearsal.json. The before package used the same pinned archive and integrate command from a clean local clone at 4ccf502dd8efea161ee434bd1cf34797230ec6c5, binary 9c68556ed78620fedac798b9a37480b1ca4296e4077a7e17de80d22b5c7decbb.

Use the isolated local test instance from instance.sh, not an account service. Run each command from the development checkout with both historical Git objects present. N points to the fresh synthetic instance root. R7 points to the combined toolkit. E is a new local evidence directory. No dispatch, external access or operational state.

```sh
R7="$J/verified-toolkit"
E="$J/proof"
mkdir -m700 "$E"
umask 077;set -eu;function test_set { key="$1";shift;python3 -IB "blood/upgrade/$1.py" "$N" "$R7" "${@:2}" >"$E/release-$key.json"; echo "$key ok"; }
test_set project project_cases "$B"
test_set note note_cases
test_set origin origin_cases
test_set capacity capacity
test_set limits growth "$B"
test_set batch growth "$B" --batch
test_set scale growth "$B" --scale
test_set cost recall_cost "$B"

```

Before controls use the same first two commands with --baseline, then capacity.py and growth.py with and without --scale and --baseline. The origin trial uses only the combined release. Raw files for the earlier development run are separate. PG SELECT checks use only the synthetic Unix socket. The four proof entries are chunk count, pending, mapped chunks and distinct vector IDs. Identical projections may legitimately share one vector. The limits trial uses true duplicate events independently of the dense distinct-event plan. The maximum layout is calculated from fixed-width IDs. Full real publication and recovery were exercised through 640, not 8,241. Partial generations are deliberately unavailable as evidence until the durable receipt advances. All prior receipts and server identities are checked before publication. Explicit verify is linear and network intensive. Recall above eight checks local generation completeness and only the selected server document.
