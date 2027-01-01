"""Exercise a main-based packaged release in a new sandbox, with no host profiles."""
import sys,json,os,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from run import Trial,digest,snapshot,COMMANDS,row

def refusal(t,p):
    t.old_install(t.main,p)
    f=p/'.conductor-orca/manifest.json'
    old=f.read_bytes()
    forged=json.loads(old)
    forged['toolkit']['commit']='809c20f4ec81d464e9ec4474e11685ceeae48a18'
    f.write_text(json.dumps(forged))
    def refused(path,reason):
        before=snapshot(p)
        for op in ('plan','install'):
            reply=t.call(t.cmd,op,'--target',p,'--upgrade-from',path,code=2,readonly=True,offline=True)
            assert reply['verdict']=='refused' and all(x in reply['error'].lower() for x in reason),reply
            assert snapshot(p)==before
    refused(t.main,['unsupported recorded revision','exact original installation and checkout','manifest intact','never relabel','wait for a compatible release'])
    f.write_bytes(b'{')
    refused(t.main,['invalid','manifest','verified private backup'])
    f.write_bytes(old)
    guidance=['checkout moved','preserve edits','recorded path','historical verify','separate blood checkout']
    refused(t.old,guidance)
    missing=json.loads(old)
    missing['toolkit']['root']=str(t.tmp/'missing')
    f.write_text(json.dumps(missing))
    refused(t.tmp/'missing',guidance)
    f.write_bytes(old)
    custom=t.main/'synthetic-untracked'
    custom.write_text('local customization')
    try:
        refused(t.main,guidance)
        assert custom.read_text()=='local customization'
    finally:
        custom.rename(t.tmp/'synthetic-preserved')
    assert t.call(t.main/'bin/conductor-install','verify','--target',p,native=False,offline=True)['verdict']=='pass'
    return dict(simulated_unqualified_revision=[2,2],corrupt=[2,2],wrong_location=[2,2],
                missing=[2,2],modified=[2,2],target_unchanged=True,historical_verify=0)

def smoke(t):
    kit=t.kit
    evidence={}
    assert set(COMMANDS)==set(f.name for f in (kit/'native-bin').iterdir())
    assert len(set(digest(kit/'native-bin'/c) for c in COMMANDS))==1
    assert all(os.access(kit/'bin'/c,os.X_OK) for c in COMMANDS)
    assert digest(kit/'native-bin/conductor-install')==digest(kit/'hooks/claude-code/conductor-guard')
    evidence['binary']=digest(kit/'libexec/conductor-memory')
    evidence['guide']=digest(kit/'docs/blood-upgrade.md')
    evidence['launchers']=len(COMMANDS)
    target=t.tmp/'main project'
    t.git('init','-q',target)
    fx=kit/'tests/fixtures'
    def act(op,*args,**kw):return t.call(t.cmd,op,'--target',target,*args,**kw)
    before=snapshot(target)
    args=['--policy-dir',fx/'policy','--omp-config',fx/'omp.yml','--with-omp-rules']
    assert act('plan',*args,readonly=True)['verdict']=='planned' and snapshot(target)==before
    assert act('install',*args)['verdict']=='installed'
    assert act('install',*args)['verdict']=='unchanged'
    assert act('plan','--status',port=False,readonly=True)['verdict']=='ready'
    verified=act('verify',code=(0,1))
    assert verified['verdict']=='pass',[c for c in verified.get('checks',[]) if not c['ok']]
    evidence['fresh']=[x['name'] for x in verified['checks'] if x['name'].startswith('fixture:')]
    mark=target/'.conductor-orca'
    assert t.call(mark/'bin/policy-check','--json')['verdict']=='pass'
    t.call(mark/'bin/ledger-append','-',data=json.dumps(row(21)))
    state=snapshot(mark/'state')
    for _ in range(60):
        status=act('plan','--status',port=False,readonly=True,code=(0,1,2))
        if status.get('memory',{}).get('embedded')==1:break
        time.sleep(.1)
    assert status['memory']['embedded']==1
    vector=next((mark/'.blood-index').glob('?'*64))
    source=vector.read_bytes()
    for field in ('model','preprocessing'):
        data=json.loads(source)
        data[field]='unsupported-r0'
        vector.write_text(json.dumps(data))
        assert act('plan','--status',code=2,readonly=True)['verdict']=='refused'
        assert act('plan','--recall','project',code=2,readonly=True)['verdict']=='refused'
        assert act('verify',code=1)['verdict']=='fail'
        assert act('install',*args,code=2)['verdict']=='refused'
        assert snapshot(mark/'state')==state
        vector.write_bytes(source)
        assert act('verify')['verdict']=='pass'
        evidence['local_'+field]=dict(status=2,recall=2,verify=1,install=2,owner_restored=0)
    assert act('uninstall')['verdict']=='uninstalled'
    assert snapshot(mark/'state')==state
    evidence['uninstall_preserved_state']=True
    return evidence

if __name__=='__main__':
    assert __debug__
    historical=sys.argv[3:]==['--with-historical-pins']
    kit=Path(sys.argv[2]).resolve()
    assert kit.is_relative_to('/private/tmp') and (kit/'.git').is_dir()
    t=Trial(Path(sys.argv[1]),kit/'native-bin/conductor-install',package=kit,historical=historical)
    data=smoke(t)
    if historical:
        data.update(unsupported=refusal(t,t.tmp/'unsupported'),main=t.exercise(t.main),v9=t.exercise(t.old))
    print(json.dumps(data,indent=2))
