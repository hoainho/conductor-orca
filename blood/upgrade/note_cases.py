"""Main extensions and duplicate protocol boundaries. Disposable old and new installs."""
import json,subprocess,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from run import Trial,digest
from outage import until

def reject(t,writer,event,fragment):
    profile=rf'''(version 1)(allow default)(deny file-read* (subpath "/Users"))
    (deny process-exec (subpath "/Applications/Orca.app") (regex #"[Pp]ython"))
    (deny file-read-data (regex #"[Pp]ython") (regex #"\.py[co]?$"))
    (deny network*)(deny file-write*)(allow file-write* (literal "/dev/null") (subpath "{t.tmp}"))'''
    r=subprocess.run(['/usr/bin/sandbox-exec','-p',profile,writer,'-'],input=json.dumps(event),
                     env=t.env,cwd=t.tmp,text=True,capture_output=True,timeout=20)
    assert r.returncode==2 and not r.stdout and fragment in r.stderr,(r.returncode,r.stderr[:180])
    return r.returncode

def exercise(n,k,old):
    t=Trial(n,k/'libexec/conductor-memory',package=k)
    out=dict(binary=digest(k/'libexec/conductor-memory'))
    for pin,path in [('main',t.main),('v9',t.old)]:
        p=t.tmp/pin
        t.old_install(path,p)
        t.git('-C',path,'update-index','--force-write-index','--refresh')
        mark=p/'.conductor-orca'
        writer=mark/'bin/ledger-append'
        ledger=mark/'state/orca-ledger.jsonl'
        template=json.loads((path/'tests/fixtures/ledger-record.json').read_text())
        def note(i):return dict(template,run_id='release-12',dispatch='',event_type='note',item=str(i))
        def act(op,*args,**kw):return t.call(t.cmd,op,'--target',p,*args,**kw)
        if pin=='main':
            for i in (1,2):t.call(writer,'-',native=False,data=json.dumps(note(i)))
            before=ledger.read_bytes()
        else:before=b''
        m=act('install','--upgrade-from',path)['memory']
        if pin=='v9':
            out['v9_reject']=reject(t,writer,note(1),'invalid ledger record')
            assert not ledger.exists()
            continue
        assert ledger.read_bytes()==before and m['embedded']==2
        if old:
            out['distinct_rejected']=reject(t,writer,note(3),'duplicate')
            assert ledger.read_bytes()==before
            continue
        t.call(writer,'-',data=json.dumps(note(3)))
        def ready():return act('plan','--status',code=(0,1,2),readonly=True)['verdict']=='ready'
        assert until(ready)
        assert act('plan','--status')['memory']['embedded']==3
        saved=ledger.read_bytes()
        assert saved.startswith(before) and len(saved.splitlines())==3
        out.update(distinct_stored=3,replay_rejected=reject(t,writer,note(3),'duplicate'))
        assert saved==ledger.read_bytes() and act('verify')['verdict']=='pass'
        run=dict(template,event_type='run',run_id='historical-run')
        t.call(writer,'-',data=json.dumps(run))
        assert until(ready)
        out['run_duplicate']=reject(t,writer,dict(run,item='different'),'duplicate')
        assert len(ledger.read_bytes().splitlines())==4 and act('verify')['verdict']=='pass'
    return out

if __name__=='__main__':
    print(json.dumps(exercise(*map(Path,sys.argv[1:3]),'--baseline' in sys.argv),indent=2))
