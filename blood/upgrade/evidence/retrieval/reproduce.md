# Public and development comparisons, local arm64 builds

Use the pinned 0.0.29 archive, pgvector-enabled private PostgreSQL prefix and NanoBrain v2026.12.1504 from the previous rehearsal. Use synthetic test accounts and temporary storage only. The build and test runner use Python. The native commands run under the test harness's CPython denial profile. Both historical pins must exist in the checkout used for the tests.

The clean single-parent delta is f1ef88b976f70141c42441cac2664a782fdd2f93 above 05d5c1747abea9e231cb6e8208141233df936e0e. It does not depend on either held commit. Earlier intermediate a84df670 has the same parent and is superseded. Apply only final.patch if the local commit object is unavailable. Do not stack the patches. The earlier private rehearsal used ebf19632 plus the coordinated receipt update, not the clean integrated tree.

```sh
set -eu
umask 077
archive="$PWD/.scratch/blood.tar.gz"
S=$(mktemp -d /private/tmp/cb-check.XXXXXXXX)
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_ALLOW_PROTOCOL=file
export HOME="$S" TMPDIR="$S"
git clone --no-local --revision=3098341a59d2b6a2170088ad27839026aba8deac . "$S/control"
git clone --no-local --revision=f1ef88b976f70141c42441cac2664a782fdd2f93 . "$S/release"
RC=$(cd "$S/control" && python3 -IBS blood/integrate.py "$archive")
RL=$(cd "$S/release" && python3 -IBS blood/integrate.py "$archive")
shasum -a256 "$RL"/{native-bin/conductor-install,libexec/conductor-memory,bin/conductor-install,docs/blood-upgrade.md}
```

Both clean builds ran Blood check and 9 tests with 9 passed. The control had 234 lint advisories and the replacement 235. Each produced 52 linker warnings. Rebuild from an isolated clean checkout. The private commit can be reproduced from the parent with the patch, verifying git write-tree equals cd8a3b8fbbdb79ba4bc48eafcf741778f970720e. The guide and executable hashes are recorded in candidate-build.json. No new exclusion text is stored. The condition is derived from approved, present terms during local reading. It leaves v2 documents, vector identities, ordering, account permissions and the source receipt format intact.

Run the following from the development tree with B set to the test-only PostgreSQL binary prefix. The public runner verifies both explicit input file hashes. It ignores all other QA material. Labels were supplied by the coordinator or inferred from the explicit exclusion constraints. The 18 cases are run in both insertion orders where meaningful and again after restarting NanoBrain. A single-document case has one order. Each probe uses new CLI and pack processes. A raw backend query precedes the two commands. Score once per distinct input and separately across trials. Timing is elapsed milliseconds including the sandbox launcher for each command, with the median and nearest-rank p95. The jobs shared hardware with other synthetic checks, so differences are descriptive. The old and new instances have independent data.

```sh
for kit in "$RC" "$RL"; do
python3 -IB - "$B" "$kit" <<'PY'
import json,sys,hashlib
from pathlib import Path
sys.path.insert(0,'blood/upgrade')
from intent_cases import exercise
def cases(path,digest,expected,tag):
    p=Path('blood/qa_embedding')/path
    assert p.resolve()==p.absolute() and hashlib.sha256(p.read_bytes()).hexdigest()==digest
    data=json.loads(p.read_text())
    return {tag+str(i):dict(titles=case['tasks'],queries=list(zip(case['queries'],wants,strict=True)))
             for i,(case,wants) in enumerate(zip(data,expected,strict=True))}
public=cases('public-recall-inputs.json','6b03453729e83276ed5979068458c0b70a4a9107dad2f03908ce9cf10c83019b',[[1,2],[1,2,3],[None,None],[None,2,None]],'')
exclusion=cases('public_comparison/exclusion-inputs.json','55611962cc6782f414f188e6547b86fb3082b69dc71c8e95840e1e6e05c788c7',[[2,1],[1,1],[None,1],[2,1]],'exclude')
print(json.dumps(exercise(Path(sys.argv[1]),Path(sys.argv[2]),dict(**public,**exclusion)),indent=2))
PY
done
python3 -IB blood/upgrade/intent_cases.py "$B" "$RL"
python3 -IB blood/upgrade/conditions.py "$B" "$RL"
python3 -IB blood/upgrade/relevance.py "$B" "$RL"
python3 -IB blood/upgrade/ambiguity.py "$B" "$RL"
```

The project, notes, retained-origin and selected verification checks take N as the matching isolated instance root from instance.sh. The instance is restricted to loopback and a local Unix socket. Control-plane probes never dispatch. The separately compiled dispatch probe only exposes dispatch_recall in a disposable executable. It checks remote host, new child, wrong repo, wrong workspace, offline, missing index, pending row, stale generation and successful restoration.

```sh
python3 -IB blood/upgrade/project_cases.py "$N" "$RL" "$B"
python3 -IB blood/upgrade/pack_checks.py "$N" "$RL"
python3 -IB blood/upgrade/note_cases.py "$N" "$RL"
python3 -IB blood/upgrade/origin_cases.py "$N" "$RL"
python3 -IB blood/upgrade/recall_cost.py "$N" "$RL" "$B"
```

A preliminary restart test polled a stale log line before the loopback listener had come back. That attempt stopped with connection refused. The committed runner waits for the test socket before probing again. The original product commands and verification checks were unchanged.

## Paired control

Run `python3 -IB blood/upgrade/evidence/retrieval/paired.py "$N" "$RC" "$RL"` from this workspace. Use a new private instance N running the candidate provider. Use the same verified two public inputs only. Each command runs in a new native process. Two distinct installations per case and per build use the same logical data, isolated by workspace with no cross-project reads. The program reverses insertion order, alternating the first build each query and reversing that priority on the second pass. Singleton cases are measured twice. The paired control is a timing run with no service restart. The separate 60-case test includes a restart. `python3 -IB blood/upgrade/evidence/retrieval/summarize.py` checks consistency against that independent run and calculates nearest-rank p95.

Result names have historical suffixes. The authoritative comparison is `public-control.json` for 3098341a versus `public-candidate.json` for f1ef88b9. Suffix `final` is the superseded a84df670 prototype. Suffix `frozen` is the first 872c5c8 query correction tested before requiring an explicit positive exclusion match. Suffix `constraint` in the public data is its 8d4fb07 successor on the rehearsal base. Suffix `growth` denotes the pre-integration trial at b3730557 without the held filter. Suffix `held` is the earlier a5555c2b binary. Development tests do not represent independent or sealed scoring.

The 84 contrast trials on a84df670 passed. The later expanded conditions test correctly failed on this superseded binary at the first long compound example. The correction at f1ef88b9 addresses this narrow condition-only branch. For the 48 expanded trials, preserve the original requirements for all first 26 observations. A new unsupported vocabulary control may abstain. Count all abstentions as misses for supported positives. The scorer does not hide them.

The interleaved run used the same isolated provider process for both binaries and independent synthetic roots. It produced 36 rows per package, with no disagreement against the separate restart oracle. CLI median/p95 in ms was 88.429/1052.322 then 91.672/1004.087. Installed pack was 98.537/1072.921 then 101.587/1057.141. See paired.json and summary.json. Of those 36, 4 use the Vietnamese translation path, where nearest-rank p95 is simply the maximum. The separate non-interleaved public suites (n=60 per build) also captured timings. Their CLI p50/p95 was 82.793/1842.768 then 92.680/2659.696, pack 72.145/1853.692 then 81.731/2867.571. Runs on a shared host cannot establish a speedup.


## Separate test-only dispatch evidence

To reproduce the scoped probe, use the clean candidate source at "$S/release", an isolated candidate instance N as above, and the already verified compiler C from that exact archive. This adds a branch in a private test copy, never in the shipped executable. Run from the development root with the original synthetic helpers. This tests evidence selection only, with no schedule, dispatch or external worker.

```sh
set -eu
umask 077
J=$(mktemp -d /private/tmp/cb-probe.XXXXXXXX)
E="$J/result"
mkdir "$E"
(
T="$J/dispatch-scope"
mkdir "$T" "$T/home" "$T/tmp"
ditto "$RL" "$T/kit"
python3 -IBS - "$S/release" "$T" <<'PY'
import sys
from pathlib import Path
src,work=map(Path,sys.argv[1:])
sys.path.insert(0,str(src/'blood'))
from standalone_build import prepare
prepare(work,src)
PY
python3 -IB - "$T/src/main.blood" <<'PY'
import sys
from pathlib import Path
p=Path(sys.argv[1]);s=p.read_text()
probe='''        "scope-probe" => {
            let c=parse_cli("dispatch",[],[],[],[],[])
            let d=Dispatch { c,dry:true,profile:"personal",item:"1",worktree:"fixture",repo:"id:fixture",
                company:parsed(args[0]),existing:parsed(args[1]),task:parsed(args[2]),row:parsed("{}") }
            Reply { code:0,out:dispatch_recall(d) }
        },
'''
p.write_text(s.replace('    match program {\n','    match program {\n'+probe))
PY
cd "$T/src"
env -i HOME="$T" TMPDIR="$T" BLOOD_OFFLINE=1 PATH=/usr/bin:/bin:/usr/sbin:/sbin "$C" build conductor.main --offline --release -o "$T/kit/native-bin/scope-probe" >"$T/test-build.log" 2>&1 || { head -12 "$T/test-build.log";exit 1; }
shasum -a 256 "$T/kit/native-bin/scope-probe"
)
python3 -IB - "$N" "$J/dispatch-scope/kit" > "$E/dispatch_scope.json" <<'PY'
import hashlib,sys,json,os
from pathlib import Path
sys.path.insert(0,'blood/upgrade')
from run import Trial,row,snapshot,digest
n,k=map(Path,sys.argv[1:]); t=Trial(n,k/'libexec/conductor-memory',package=k,historical=False)
p=t.tmp/'scope'; t.git('init','-q',p)
ws=hashlib.sha256(os.fsencode(p)).hexdigest()
fx=k/'tests/fixtures'
args=['install','--target',p,'--policy-dir',fx/'policy','--omp-config',fx/'omp.yml']
t.call(t.cmd,*args)
m=p/'.conductor-orca'; st=m/'state'
st.mkdir(mode=0o700)
title='Restore antique furniture'
(st/'orca-ledger.jsonl').write_text(json.dumps(dict(row(89),task=title))+'\n')
assert t.call(t.cmd,*args)['memory']['embedded']==1
probe=k/'native-bin/scope-probe'
prior=snapshot(p)
def call(project=p,host='local',repo='id:fixture',workspace=ws,offline=False):
    a=[dict(company='fixture',repos=[dict(orca_repo=repo,nano_brain_workspace=workspace)]),
       dict(path=str(project),hostId=host),dict(task=title)]
    return t.call(probe,*map(json.dumps,a),readonly=True,raw=True,offline=offline)
result=call()
assert 'untrusted evidence only' in result and 'session://conductor/'+ws+'/legacy/' in result,result
unrelated='Restore a failed network connection'
d = t.call(probe,json.dumps(dict(company='fixture',repos=[dict(orca_repo='id:fixture',nano_brain_workspace=ws)])),json.dumps(dict(path=str(p),hostId='local')),json.dumps(dict(task=unrelated)),readonly=True,raw=True)
assert d=='' and t.call(t.cmd,'plan','--target',p,'--recall',unrelated)['memory']['nearest'] is None
missing=call(host='remote')
assert 'Không có' in missing and 'session://' not in missing
assert all(x==missing for x in (call(project=''),call(repo='id:other'),call(workspace='e'*64),call(offline=True)))
idx=m/'.blood-index'
idx.rename(t.tmp/'kept')
assert call()==missing
(t.tmp/'kept').rename(idx)
assert result==call() and prior==snapshot(p)
# New ledger generation before confirmation must not be disclosed.
ledger=st/'orca-ledger.jsonl'
old=ledger.read_bytes()
receipt=m/'.blood-sources'
prior_receipt=receipt.read_bytes()
with ledger.open('a') as f:f.write(json.dumps(dict(row(90),task='Make a wooden table'))+'\n')
assert call()==missing
assert t.call(t.cmd,*args)['memory']['embedded']==2
current=receipt.read_bytes()
receipt.write_bytes(prior_receipt)
assert call()==missing
receipt.write_bytes(current)
assert call()==result and ledger.read_bytes().startswith(old)
print(json.dumps(dict(test_only_probe=digest(probe),package=digest(k/'libexec/conductor-memory'),real_dispatch=False,
    pending_and_stale_blocked=True,positive=3,unrelated_abstain=True,unavailable=['remote','new_child','repo','workspace','offline','missing_index'],unchanged=True),indent=2))
PY
```


Final reruns of intent_cases.py and ambiguity.py passed on the exact f1ef88b9 package. Two invocations of relevance.py ended early on the local Vietnamese translation boundary (exit 3, missing_prerequisite). The first stopped during the restart portion in the mixed-language group, the second in a single-record Vietnamese project. No language assets were requested or installed. The binding has a four-second deadline and also uses the same error when the installed-only service is unavailable. The error alone does not distinguish those causes. The intermediate relevance-final.json is not a pass on f1ef88b9.

