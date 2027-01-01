# Reproducing the scoped review on a synthetic Mac

Use the development checkout at c3d0f20e with the two historic commit objects, the ops file and four recovery blobs available locally. Run in zsh with the verified compiler path in C and an isolated binary-only pg prefix in B as described in blood/BUILD.md and blood/upgrade/instance.sh. K is the prior 566775f0 toolkit, O is 4363bb3d. All builds below use new temporary directories. Never point N at an existing profile.

```sh
H=$(mktemp -d /private/tmp/cb-r4.XXXXXXXX)
R="$H/verified-toolkit"
E="$H/proof"
mkdir -m700 "$E"
set -eu; umask 077; set -o pipefail
S="$H/source"; mkdir "$S"
git archive 844e5a0427026e605097df9c1ef7f3b1f6049fee |tar -xf - -C "$S"
git diff --binary 39f3e3b432c0abaca352bc638798f39101717fdb c3d0f20e36472ddb6648b1627fa1980e5bf63b30 >"$H/local.patch"
git diff --name-only 133c1399 c3d0f20e36472ddb6648b1627fa1980e5bf63b30 >"$H/delta.txt";git diff --name-only 39f3e3b4 c3d0f20e36472ddb6648b1627fa1980e5bf63b30 >"$H/sources.txt"
(cd "$S";git apply --check "$H/local.patch";git apply "$H/local.patch")
mkdir -p "$S/blood/ops_ux"
git show 61b118af:blood/ops_ux/ops_status.blood >"$S/blood/ops_ux/ops_status.blood"
python3 -IB - "$S/blood/standalone" <<'PY'
from pathlib import Path
import subprocess,sys
base=Path(sys.argv[1])
for name in ['install_snapshot','install_manage','install_manifest','install_removal']:
 fn=name+'.blood'
 data=subprocess.check_output(['git','show','fc63d82ec0d8a3910992f4a2890d27fe625c6023:blood/standalone/'+fn]).decode()
 if name=='install_manage':
  old=(base/fn).read_text()
  a='    if status {';b='    let m=read_manifest'
  data=data[:data.index(a)]+old[old.index(a):old.index(b)]+data[data.index(b):]
 (base/fn).write_text(data)
PY
(
cd "$S"
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_ALLOW_PROTOCOL=file HOME="$H" TMPDIR="$H" GIT_AUTHOR_NAME=Fixture GIT_AUTHOR_EMAIL=fixture@example.invalid GIT_COMMITTER_NAME=Fixture GIT_COMMITTER_EMAIL=fixture@example.invalid
git init -q; git add -- .; git commit -qm 'Synthetic isolated package'; git rev-parse HEAD
mkdir -p .scratch/ready/{tmp,home,bin}
python3 -IBS - "$C" >"$H/build.log" 2>&1 <<'PY'
from pathlib import Path
import sys,os,subprocess,shutil
sys.path.insert(0,'blood')
import standalone_build as b
w=Path('.scratch/ready').resolve()
for name in ('config','ops'):shutil.copytree(b.HERE/'portable'/name,w/name)
src=b.prepare(w)
env=dict(HOME=str(w/'home'),TMPDIR=str(w/'tmp'),CLANG_MODULE_CACHE_PATH=str(w/'clang'),BLOOD_OFFLINE='1',PATH='/usr/bin:/bin:/usr/sbin:/sbin')
out=w/'bin/report-check'
for cmd in [['--version'],['check'],['test'],['lint'],['build','conductor.main','--offline','--release','-o',out]]:
 subprocess.run([sys.argv[1],*cmd],cwd=src,env=env,check=True)
PY
kit=$(python3 -IBS blood/integrate.py "$S/.scratch/ready")
/usr/bin/ditto "$kit" "$R"
shasum -a 256 "$R"/{native-bin/conductor-install,libexec/conductor-memory,bin/conductor-install,docs/blood-upgrade.md}
grep 'passed=\|ok: check\|ok: built' "$H/build.log"
git status --short -uno

)
```

In a separate terminal run `sh blood/upgrade/instance.sh "${B%/pg}" "$R/libexec/conductor-memory"` in the same checkout. Use the new temporary directory it prints as N after its isolated embedding queue starts. Stop only that foreground instance after testing. Each of restore, outage and ambiguity creates its own independent database. Only diagnostics in disposable databases use SQL, with read-only transactions.

```sh
python3 -IB blood/upgrade/restore.py "$R" "$B"
python3 -IB blood/upgrade/portability.py "$N" "$R" --with-historical-pins
python3 -IB blood/upgrade/large_history.py "$N" "$R" "$B"
python3 -IB blood/upgrade/preflight.py "$N" "$R" "$B" "$K"
python3 -IB blood/upgrade/ledger_checks.py "$N" "$R" "$B"
python3 -IB blood/upgrade/pack_checks.py "$N" "$R"
python3 -IB blood/upgrade/missing_proof.py "$N" "$R"
python3 -IB blood/upgrade/profile_refresh.py "$N" "$R" "$B" "$K"
python3 -IB blood/upgrade/ambiguity.py "$B" "$R"
python3 -IB blood/upgrade/outage.py "$B" "$R/native-bin/conductor-install"
python3 -IB blood/upgrade/recall_cost.py "$N" "$R" "$B"
python3 -IB - "$N" "$R" "$B" >"$E/controls.json" <<'PY'
import sys,json
from pathlib import Path
sys.path.insert(0,'blood/upgrade')
from controls import Trial,controls,digest
n,r=map(Path,sys.argv[1:3]);t=Trial(n,r,package=r)
print(json.dumps(dict(binary=digest(t.cmd.parent.parent/'native-bin/conductor-install'),**controls(t,n)),indent=2))
PY
python3 -IB - "$B" "$R" > "$E/language_controls.json" <<'PY'
import sys,json
from pathlib import Path
sys.path.insert(0,'blood/upgrade')
from ambiguity import CASES,exercise
CASES.clear()
CASES.update({
'english':(['Inspect garden paths flower beds benches fences signs gates and do not remove shrubs','Inspect garden paths flower beds benches fences signs gates and remove shrubs'],'do not remove garden shrubs'),
'vi':(['Không được mở cửa kính của nhà kho','Mở cửa kính của nhà kho'],'không mở cửa kính'),
'mix':(['Không dùng máy in laser trong văn phòng','Dùng máy in laser trong văn phòng'],'không dùng máy in laser')})
r=exercise(Path(sys.argv[1]),Path(sys.argv[2]),True)
print(json.dumps(dict(r,cases=CASES),indent=2,ensure_ascii=False))
PY
```

For the original failures use O instead of R with --baseline appended to restore, large_history, preflight, ledger_checks and pack_checks. Use an isolated instance serving O. Use recall_cost without that option. The additional timing run used R and then O against the same isolated R provider, separate workspace hashes.

## Test-only dispatch evidence probe

This builds a separate test executable in a private copy, calling the original dispatch_recall function directly with a synthetic Dispatch value. It cannot establish acceptance of an actual start or of the account-restricted full dispatch CLI. The release is unchanged.

```sh
(
set -eu;umask 077; T="$H/dispatch-scope"; mkdir "$T";ditto "$R" "$T/kit"; ditto "$H/source/.scratch/ready/src" "$T/src"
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
python3 -IB - "$N" "$H/dispatch-scope/kit" > "$E/dispatch_scope.json" <<'PY'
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
missing=call(host='remote')
assert 'Không có' in missing and 'session://' not in missing
assert all(x==missing for x in (call(project=''),call(repo='id:other'),call(workspace='e'*64),call(offline=True)))
idx=m/'.blood-index'
idx.rename(t.tmp/'kept')
assert call()==missing
(t.tmp/'kept').rename(idx)
assert result==call() and prior==snapshot(p)
print(json.dumps(dict(test_only_probe=digest(probe),package=digest(k/'libexec/conductor-memory'),real_dispatch=False,
    positive=2,unavailable=['remote','new_child','repo','workspace','offline','missing_index'],unchanged=True),indent=2))
PY
```


## Separate outage observations

The first unmodified outage run reached the assertion on the memory field after a successful verify but received a status without that field. Capture a repeat without changing the underlying test assertions. The standalone lock control demonstrates one reason this response is possible, without claiming it proves the original cause.

```sh
python3 -IB - "$B" "$R/native-bin/conductor-install" >"$E/outage-repeat.json" <<'PY'
from pathlib import Path
import sys,json,time
sys.path.insert(0,'blood/upgrade')
import outage
old=outage.Trial.call
observed=[]
def trace(t,*args,**kw):
    r=old(t,*args,**kw)
    if '--status' in args or 'verify' in args:
        observed.append([r.get('verdict'),r.get('memory',{}).get('embedded'),'busy' in str(r).lower()])
    return r
outage.Trial.call=trace
try: print(json.dumps(outage.trial(*map(Path,sys.argv[1:3])),indent=2))
finally: print(observed,file=sys.stderr)
PY
python3 -IB - "$N" "$R" > "$E/busy.json" <<'PY'
from pathlib import Path
import sys,os,json,fcntl
sys.path.insert(0,'blood/upgrade')
from run import Trial,row,snapshot,digest
n,r=map(Path,sys.argv[1:]); t=Trial(n,r/'libexec/conductor-memory',package=r,historical=False)
p=t.tmp/'busy';t.git('init','-q',p)
fx=r/'tests/fixtures'
t.call(t.cmd,'install','--target',p,'--policy-dir',fx/'policy','--omp-config',fx/'omp.yml')
def status(code):
    return t.call(t.cmd,'plan','--status','--target',p,code=code,readonly=True)
before=snapshot(p)
fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY)
try:
    fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    res=status(2)
    assert 'project busy' in str(res) and 'memory' not in res
finally:os.close(fd)
assert status(0)['verdict']=='ready'
assert t.call(t.cmd,'verify','--target',p)['verdict']=='pass' and snapshot(p)==before
print(json.dumps(dict(binary=digest(r/'libexec/conductor-memory'),fixture='synthetic exclusive lock',status=2,
   busy=True,memory_field=False,repeated_status=0,verified=0,preserved=True)))
PY
```

