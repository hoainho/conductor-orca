"""Compare the original UID classifications with isolated replays. No VM or guest writes."""
import hashlib,json,os,stat,subprocess,sys
from pathlib import Path

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
OLD=HERE.parent/'faults'
BASE='39f3e3b432c0abaca352bc638798f39101717fdb'
def load(path):
    return json.loads(path.read_text())
def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def verify(kit,logs):
    assert sys.flags.isolated and not sys.flags.optimize
    assert kit.is_relative_to((ROOT/'.scratch').resolve())
    assert logs.is_relative_to((ROOT/'.scratch').resolve())
    original=load(OLD/'manifest.json')
    def git(*args):
        return subprocess.check_output(['/usr/bin/git','-C',ROOT,*args],env=dict(PATH='/usr/bin:/bin',GIT_CONFIG_GLOBAL='/dev/null',GIT_CONFIG_NOSYSTEM='1',GIT_OPTIONAL_LOCKS='0'))
    assert git('rev-parse','HEAD').decode().strip()==original['reference']==BASE
    git('diff','--exit-code',BASE)
    paths=('bin','conductor_orca','config','schemas','tests/quota_fixtures.py','tests/__init__.py','tests/fixtures/policy','tests/fixtures/omp.yml')
    checked={}
    for row in git('ls-tree','-r',BASE,'--',*paths).decode().splitlines():
        info,name=row.split('\t')
        mode,kind,blob=info.split()
        p=ROOT/name
        assert kind=='blob' and mode in ('100644','100755') and p.is_file() and not p.is_symlink()
        assert git('hash-object','--',str(p)).decode().strip()==blob
        assert bool(p.stat().st_mode&stat.S_IXUSR)==(mode=='100755')
        checked[name]=blob
    verified={}
    assert len(original['commands'])==24
    for name,entry in original['commands'].items():
        for folder,field in [('bin','public_launcher'),('native-bin','sha256')]:
            path=kit/folder/name
            assert path.is_file() and not path.is_symlink() and os.access(path,os.X_OK)
            assert sha(path)==entry[field],name
            verified[folder+'/'+name]=entry[field]
    for sub in ('conductor_orca/launch','libexec/conductor-memory','hooks/claude-code/conductor-guard'):
        assert sha(kit/sub)==original['commands']['dispatch']['sha256']
    denied=load(HERE/'denied.json')
    assert len(denied)==26 and denied==load(OLD/'latest/account_boundary.json')
    for case,row in denied.items():assert row['v9-bin']==row['release-bin']==row['release-native-bin'],case
    now=load(logs/'uid.json')
    original_uid=load(OLD/'uid-receipts.json')
    for k in ('v9','candidate'):
        assert now[k]['id_status_sha256']==original_uid[k]['id_status_sha256']
        assert now[k]['totals']=={'ok':25,'FAIL':380,'ERROR':3}
    assert now['differences']=={}
    causes=load(logs/'causes.json')
    prior=load(OLD/'causes.json')
    assert all(causes[k]==prior[k] for k in ('uid-v9','uid-receipts','differing_failure_categories'))
    raw=load(OLD/'release.json')['differences']
    names=set(causes['uid-receipts']['details'])
    assert len(names)==383 and names=={k for k in raw if k.split('.')[1] in ('test_dispatch','test_quota_cli')}
    return dict(environment='host, sandbox denied /Users, synthetic providers only',guest_run=False,
        reference=BASE,v9_git_blobs=checked,release_sha256=verified,archived_manifest_sha256=sha(OLD/'manifest.json'),
        denied_checks=len(denied),denied_hash=sha(HERE/'denied.json'),original_385_remaining=sorted(set(raw)-names),
        control={k:{f:now[k][f] for f in ('selected','totals','id_status_sha256')} for k in ('v9','candidate')},
        mismatched_methods=now['differences'],categories={k:{f:v for f,v in causes[k].items() if f!='details'} for k in ('uid-v9','uid-receipts')},
        differing_messages=causes['differing_failure_categories'],same_383_ids_as_original=True,classification_identical_to_archived=True)
if __name__=='__main__':
    print(json.dumps(verify(*[Path(v).resolve() for v in sys.argv[1:]]),indent=2,sort_keys=True))
