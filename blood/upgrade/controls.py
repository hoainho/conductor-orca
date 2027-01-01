"""Failure controls and event identity checks, using only synthetic projects."""
from pathlib import Path
import sys,json,os,hashlib,time,re,subprocess,http.client
sys.path.insert(0,str(Path(__file__).parent.resolve()))
from run import Trial,row,snapshot,digest

def proof(t,instance,project,pg=None):
    ws=hashlib.sha256(os.fsencode(project)).hexdigest()
    # Independent observer, SELECT only on this fresh synthetic Unix socket.
    q=f"""select count(*),count(*) filter(where c.embed_status='pending'),
              count(distinct e.chunk_id), count(distinct ev.id)
          from chunks c left join embeddings e on e.chunk_id=c.id
          left join embedding_vectors ev on ev.id=e.vector_id where c.workspace_hash='{ws}';"""
    base=pg or Path(sys.argv[3])
    assert base.parent.name.startswith('cbnb.') and base.name=='pg' and base.parent.parent==Path('/private/tmp')
    values=subprocess.check_output([base/'bin/psql','-X','-h',instance,'-d','postgres','-Atc',q],
                env=dict(t.env,PGOPTIONS='-c default_transaction_read_only=on'),cwd=t.tmp,text=True)
    return list(map(int,values.strip().split('|')))

def controls(t,n):
    data={}
    target=t.tmp/'fresh'
    t.git('init','-q',target)
    mark=target/'.conductor-orca'
    fx=t.old/'tests/fixtures'
    def act(cmd,*args,**kw):return t.call(t.cmd,cmd,'--target',target,*args,**kw)
    inputs=['--policy-dir',fx/'policy','--omp-config',fx/'omp.yml']
    assert act('plan',*inputs,port=False,code=3)['verdict']=='missing_prerequisite'
    assert not mark.exists()
    model='(deny file-read* (regex #"(?i).*NaturalLanguage.*") (regex #"(?i).*LinguisticData.*"))'
    assert act('plan',*inputs,code=3,deny=model)['verdict']=='missing_prerequisite'
    assert not mark.exists()
    failed=act('install',*inputs,code=5,deny=f'(deny file-write-create (subpath "{mark}/bin"))')
    assert 'uninstall' in failed['recovery'] and json.loads((mark/'manifest.json').read_text())['status']=='pending'
    assert act('uninstall')['verdict']=='uninstalled'
    empty=act('install',*inputs)
    assert empty['memory']['server_embedded']==0 and empty['memory']['server_check']=='vsearch'
    assert act('verify')['verdict']=='pass'
    data['fresh']=dict(interrupt=failed['verdict'],recovery=failed['recovery'],uninstall_install_verify=[0,0,0],empty=empty['memory'])
    target=t.tmp/'legacy'
    t.old_install(t.main,target)
    mark=target/'.conductor-orca'
    state=mark/'state'
    args=['--upgrade-from',t.main]
    for i in range(24):
        v=dict(row(i+100),dispatch=f'ctx_{i}',task='synthetic-private-'+str(i),outcome='pending',run_id=f'legacy-{i}')
        t.call(mark/'bin/ledger-append','-',native=False,offline=True,data=json.dumps(v))
    ledger=state/'orca-ledger.jsonl'
    before=snapshot(state)
    t.git("-C",t.main,"update-index","--refresh")
    assert act("plan",*args,readonly=True)["memory"]["eligible"]==24
    folder=mark/'.blood-index'
    def current():return sorted(f for f in folder.glob('*') if re.fullmatch('[0-9a-f]{64}',f.name))
    act('install',*args,interrupt=lambda:len(current())>=2)
    pre=len(current())
    assert 2<=pre<24 and all(f.stat().st_nlink==1 for f in current())
    assert snapshot(state)==before
    partial=act('plan','--status',code=(1,2),readonly=True)
    result=act('install',*args)
    assert result['memory']['embedded']==len(current())==24
    assert act('install',*args)['verdict']=='unchanged'
    assert act('plan','--status',readonly=True)['verdict']=='ready'
    assert act('verify')['verdict']=='pass'
    assert snapshot(state)==before
    counts=proof(t,n,target)
    assert counts[:3]==[24,0,24],counts
    data['interrupted']=dict(signal=9,legacy_rows=24,initial_vectors=pre,status=partial['verdict'],after=result['memory'],postgres=counts)
    # Re-create the old two-name window, reject it, then have the fixture
    # owner preserve both names privately outside the active index.
    vector=current()[0]
    twin=folder/('.record-'+'a'*64)
    os.link(vector,twin)
    assert act('install',*args,code=2)['verdict']=='refused'
    assert vector.stat().st_nlink==2
    safe=t.tmp/'preserved-pair'
    safe.mkdir(mode=0o700)
    for f in (vector,twin):f.rename(safe/f.name)
    recovery=act('install',*args)
    assert recovery['memory']['new_vectors']==1 and recovery['memory']['new_documents']==0
    assert act('verify')['verdict']=='pass' and proof(t,n,target)==counts
    assert snapshot(state)==before and (safe/vector.name).stat().st_nlink==2
    data['older_alias']=dict(refused=2,owner_fixture_preserved_both=True,new_vectors=1,new_documents=0,verify=0)
    # Both an update and an opening can have the same run ID.
    events=[dict(row(100),dispatch='ctx_event',task='Brief',outcome='pending',event_type=e,
                 run_id='00000000-0000-4000-8000-000000000123') for e in ('run','update')]
    more=[dict(row(12),task='Pay a restaurant bill',role='implement'),dict(row(13),task='Harvest fruit from orchard',role='fix')]
    for event in events+more:t.call(mark/'bin/ledger-append','-',data=json.dumps(event))
    timeout=time.monotonic()+35
    while True:
        status=act('plan','--status',code=(0,1,2))
        if status.get('memory',{}).get('embedded')==28:break
        assert time.monotonic()<timeout,status
        time.sleep(.1)
    paths=current()
    docs=[json.loads(x) for x in ledger.read_text().splitlines()]
    ledger.write_text(''.join(json.dumps(dict(reversed(list(v.items()))),ensure_ascii=False)+'\n' for v in docs+[docs[-1]]))
    report=act('install',*args)['memory']
    assert current()==paths and report['new_vectors']==report['new_documents']==0 and report['reasons']['duplicates']==1
    counts=proof(t,n,target)
    assert counts[:3]==[28,0,28],counts
    data['events']=dict(after_format_and_replay=report,postgres=counts)
    return data
if __name__=='__main__':
    n=Path(sys.argv[1])
    t=Trial(n,Path(sys.argv[2]))
    print(json.dumps(dict(binary=digest(t.cmd.parent.parent/'native-bin/conductor-install'),**controls(t,n)),indent=2))
