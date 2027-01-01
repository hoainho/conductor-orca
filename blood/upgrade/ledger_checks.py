"""Installed and direct ledger compatibility, without contacting any user service."""
import json,os,sys,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent.resolve()))
from run import Trial,row,digest,snapshot
from outage import until
from controls import proof

def exercise(n,k,pg,baseline):
    t=Trial(n,k/'libexec/conductor-memory',package=k)
    result=dict(binary=digest(k/'libexec/conductor-memory'))
    t.env.update(GIT_AUTHOR_NAME='Fixture',GIT_AUTHOR_EMAIL='local@example.invalid',
                 GIT_COMMITTER_NAME='Fixture',GIT_COMMITTER_EMAIL='local@example.invalid')
    for pin,old in [('main',t.main),('v9',t.old)]:
        p=t.tmp/pin
        t.old_install(old,p)
        other=t.tmp/(pin+'-foreign')
        linked=t.tmp/(pin+'-linked')
        t.git('init','-q',other)
        t.git('-C',p,'commit','--allow-empty','-qm','fixture')
        t.git('-C',p,'worktree','add','-qd',linked,'HEAD')
        t.git('-C',old,'update-index','--force-write-index','--refresh')
        mark=p/'.conductor-orca'
        writer=mark/'bin/ledger-append'
        ledger=mark/'state/orca-ledger.jsonl'
        def act(op,*args,**kw):return t.call(t.cmd,op,'--target',p,*args,**kw)
        def send(writer,record,native=True,code=0):
            return t.call(writer,'-',native=native,data=json.dumps(record),code=code,raw=code!=0)
        ordinary=json.loads((old/'tests/fixtures/ledger-record.json').read_text())
        originals=[dict(ordinary,task='Record an inventory of pottery',worktree_path=str(p)),
                   dict(ordinary,task='Plan wildlife photography',worktree_path=str(other),company='different'),
                   dict(ordinary,task='Inspect mountain railways',worktree_path=str(linked))]
        extensions=[dict(ordinary,run_id='historical-four'),dict(ordinary,run_id='historical-five',event_type='run'),
                    dict(ordinary,event_type='note'),dict(ordinary,dispatch='')]
        for v in originals+(extensions if pin=='main' else []):send(writer,v,native=False)
        initial=ledger.read_bytes()
        m=act('install','--upgrade-from',old)['memory']
        assert ledger.read_bytes()==initial
        foreign=act('plan','--recall','Plan wildlife photography')['memory']['nearest']
        leaked=bool(foreign and 'photograph' in foreign['summary'])
        report=dict(rows=len(initial.splitlines()),eligible=m['eligible'],excluded=m['excluded'],foreign_hit=leaked)
        if not baseline:
            assert not leaked and m['eligible']==len(initial.splitlines())-1 and m['reasons']['different_project']==1,report
            assert 'railway' in act('plan','--recall','Inspect mountain railways')['memory']['nearest']['summary']
        def ready(num):
            r=act('plan','--status',code=(0,1,2),readonly=True)
            return r['verdict']=='ready' and r['memory']['embedded']==num
        t.env.update(ORCA_LEDGER=str(ledger),POLICY_DIR=str(old/'tests/fixtures/policy'),OMP_CONFIG=str(old/'tests/fixtures/omp.yml'))
        direct=k/'bin/ledger-append'
        send(direct,dict(ordinary,item='next',task='Harvest red cherries'))
        if baseline:
            time.sleep(2.6)
            m=act('plan','--status',code=1)['memory']
            assert m['pending']==1
            report['direct_pending']=1
        else:
            num=m['eligible']+1
            assert until(lambda:ready(num))
            send(writer,dict(ordinary,item='after',task='Clean a bicycle'))
            num+=1
            assert until(lambda:ready(num))
            report['direct_and_override']=proof(t,n,p,pg)
            if pin=='main':
                for i,v in enumerate(extensions):
                    incoming=dict(v,item='fresh',**(dict(run_id='fresh-'+str(i)) if 'run_id' in v else {}))
                    send(direct,incoming)
                    num+=1
                    assert until(lambda:ready(num))
                report['main_extensions']=4
            # Help cannot cause a refresh of pending rows. Neither can writing
            # an unrelated ledger, even under an explicit ORCA_LEDGER.
            with ledger.open('a') as f:f.write(json.dumps(row(327))+'\n')
            current=snapshot(mark)
            del t.env['ORCA_LEDGER']
            t.call(writer,'--help',raw=True)
            t.env['ORCA_LEDGER']=str(other/'events')
            send(direct,row(333))
            time.sleep(.7)
            assert snapshot(mark)==current and act('plan','--status',code=1)['memory']['pending']==1
            report['help_and_other_preserved']=True
            del t.env['ORCA_LEDGER']
            assert act('install')['memory']['embedded']==num+1
        for key in ['ORCA_LEDGER','POLICY_DIR','OMP_CONFIG']:t.env.pop(key,None)
        result[pin]=report
    return result
if __name__=='__main__':
    print(json.dumps(exercise(*map(Path,sys.argv[1:4]),sys.argv[4:]==['--baseline']),indent=2))
