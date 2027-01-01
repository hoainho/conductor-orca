"""Integration check requiring the separately assembled retained-origin reader."""
import json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from run import Trial,digest
from note_cases import reject
from outage import until

def exercise(n,k):
    t=Trial(n,k/'libexec/conductor-memory',package=k)
    data=dict(binary=digest(k/'libexec/conductor-memory'))
    template=json.loads((t.main/'tests/fixtures/ledger-record.json').read_text())
    def note(i):return dict(template,run_id='delivery-five',event_type='note',dispatch='',item=str(i))
    for initial in (0,2):
        p=t.tmp/f'origin-{initial}'
        t.old_install(t.main,p)
        t.git('-C',t.main,'update-index','--force-write-index','--refresh')
        mark=p/'.conductor-orca'
        writer=mark/'bin/ledger-append'
        ledger=mark/'state/orca-ledger.jsonl'
        def act(op,*args,**kw):return t.call(t.cmd,op,'--target',p,*args,**kw)
        def ready():
            r=act('plan','--status',code=(0,1,2),readonly=True)
            return r['verdict']=='ready'
        for i in range(initial):t.call(writer,'-',data=json.dumps(note(i)),native=False)
        assert act('install','--upgrade-from',t.main)['memory']['embedded']==initial
        fx=t.main/'tests/fixtures'
        opts=['--policy-dir',fx/'policy','--omp-config',fx/'omp.yml','--with-omp-rules']
        def remove():
            act('uninstall',offline=True)
            assert (mark/'.blood-main-origin').is_file()
        remove()
        rec=data[str(initial)]=[]
        for i in range(initial,initial+2):
            assert act('install',*opts)['memory']['embedded']==i
            t.call(writer,'-',data=json.dumps(note(i)))
            assert until(ready)
            assert act('verify')['verdict']=='pass'
            before=ledger.read_bytes()
            assert len(before.splitlines())==i+1
            reject(t,writer,note(i),'duplicate')
            remove()
            assert before==ledger.read_bytes()
            rec.append(i+1)
        # A fresh v9 installer owns the current writer, regardless of the
        # earlier verified main read authority retained in this project.
        fx=t.old/'tests/fixtures'
        t.call(t.old/'bin/conductor-install','install','--target',p,'--policy-dir',fx/'policy',
               '--omp-config',fx/'omp.yml',native=False,offline=True)
        t.git('-C',t.old,'update-index','--force-write-index','--refresh')
        assert act('install','--upgrade-from',t.old)['memory']['embedded']==initial+2
        reject(t,writer,note(100),'invalid ledger record')
        assert ledger.read_bytes()==before and act('verify')['verdict']=='pass'
        data[f'strict_{initial}']=True
    return data

if __name__=='__main__':
    print(json.dumps(exercise(*map(Path,sys.argv[1:3])),indent=2))
