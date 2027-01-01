"""Cold, same-path restore in a private fixture. No host services or production paths."""
import hashlib, json, os, subprocess, sys, tempfile
from contextlib import contextmanager
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from run import Trial, row, digest, snapshot, HERE
from outage import until
from controls import proof
from retrieval import raw

@contextmanager
def cold_instance(pg, kit):
    # Only this fixture's own child shell can stop its three private processes.
    os.umask(0o077)
    root=Path(tempfile.mkdtemp(prefix='cb-cold-',dir='/private/tmp'))
    script=root/'cold.sh'
    first, sep, commands=(HERE/'instance.sh').read_text().partition('/usr/bin/sandbox-exec')
    assert sep and commands.endswith('wait "$brain"\n')
    script.write_text(first+'launch() {\n'+sep+commands.removesuffix('wait "$brain"\n')+'''
}
launch
read -r action
[ "$action" = pause ] || exit 21
stop
provider= brain=
: > "$P/brain.log"
echo ok > "$P/cold"
read -r action
[ "$action" = resume ] || exit 22
pg_ctl -D "$P/db" -l "$P/db.log" -w start
trap stop EXIT
launch
wait "$brain"
''')
    proc=subprocess.Popen(['/bin/sh',script,pg.parent,kit/'libexec/conductor-memory'],
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
    try:
        n=Path(proc.stdout.readline().strip())
        assert n.parent==Path('/private/tmp') and n.name.startswith('cbnb.')
        ready=lambda:(n/'brain.log').exists() and 'embed-queue' in (n/'brain.log').read_text()
        assert until(ready)
        def signal(action):
            proc.stdin.write(action+'\n')
            proc.stdin.flush()
            if action=='pause':
                assert until(lambda:(n/'cold').exists()) and not (n/'db/postmaster.pid').exists()
            else: assert until(lambda: (n/'db/postmaster.pid').exists() and ready())
        yield n,signal
    finally:
        if proc.poll() is None:proc.terminate()
        proc.wait(timeout=20)

def matched_copy(t,n,p,signal):
    signal('pause')
    safe=t.tmp/'private'
    safe.mkdir(mode=0o700)
    def run(*args,ok=0):
        c=subprocess.run(args,cwd=safe,env=t.env,capture_output=True)
        assert c.returncode==ok,(args[0],c.returncode)
        return c.stdout
    def check(spec,path,ok=0):
        assert not run('/usr/sbin/mtree','-f',spec,'-p',path,ok=ok) or ok!=0
    sources={'project':p,'database':n/'db','profile':n/'home/.nano-brain'}
    for name,path in sources.items():
        spec=safe/(name+'.mtree')
        spec.write_bytes(run('/usr/sbin/mtree','-c','-k','type,uid,gid,mode,link,sha256digest','-p',path))
        run('/usr/bin/ditto',path,safe/name)
        check(spec,safe/name)
    files=['project.mtree','database.mtree','profile.mtree']
    (safe/'SHA256').write_bytes(run('/usr/bin/shasum','-a','256',*files))
    run('/usr/bin/shasum','-a','256','-c','SHA256')
    for name,path in sources.items():
        # Keep original private data intact. All paths were created above.
        path.rename(path.with_name('original-'+path.name))
        run('/usr/bin/ditto',safe/name,path)
        check(safe/(name+'.mtree'),path)
    ledger=p/'.conductor-orca/state/orca-ledger.jsonl'
    ledger.rename(t.tmp/'saved-ledger')
    check(safe/'project.mtree',p,2)
    signal('resume')

def refresh_code(t,kit,p):
    profile=f'''(version 1)(allow default)(deny network*)
        (allow network-outbound (remote ip "localhost:{t.port}"))
        (deny file-read* (subpath "/Users"))(deny process-exec (subpath "/Applications/Orca.app"))
        (deny file-read-data (regex #"[Pp]ython") (regex #"\\.py[co]?$"))
        (deny process-exec (regex #"[Pp]ython"))
        (deny file-write*)(allow file-write* (subpath "{t.tmp}") (literal "/dev/null"))'''
    ws=hashlib.sha256(os.fsencode(p)).hexdigest()
    return subprocess.run(['/usr/bin/sandbox-exec','-p',profile,kit/'libexec/conductor-memory','refresh',ws],
                          env=t.env,cwd=p,capture_output=True,timeout=10)

def exercise(kit,pg,baseline):
    with cold_instance(pg,kit) as (n,signal):
        t=Trial(n,kit/'libexec/conductor-memory',package=kit)
        p=t.tmp/'project'
        t.old_install(t.main,p)
        mark=p/'.conductor-orca'
        events=mark/'state/orca-ledger.jsonl'
        append=mark/'bin/ledger-append'
        doc=mark/'state/documents.jsonl'
        t.call(append,'-',data=json.dumps(row()),native=False,offline=True)
        obj=dict(kind='document',topic='storage',fact='policy',approved=True)
        doc.write_text(json.dumps(obj)+'\n')
        t.git('-C',t.main,'update-index','--force-write-index','--refresh')
        up=['--upgrade-from',t.main]
        def act(op,*args,**kw):
            return t.call(t.cmd,op,'--target',p,*args,**kw)
        assert act('install',*up)['memory']['embedded']==2
        assert act('plan','--status',readonly=True)['verdict']=='ready'
        assert act('verify')['verdict']=='pass'
        state=snapshot(mark/'state')
        counts=proof(t,n,p,pg)
        assert counts[:3]==[2,0,2]
        matched_copy(t,n,p,signal)
        assert proof(t,n,p,pg)==counts
        data=dict(binary=digest(kit/'libexec/conductor-memory'),before=counts,
                  cold_copy='project, database and profile matched mtree, omitted ledger rejected')
        def blocked(name):
            before=snapshot(p)
            result={}
            def backend():
                ws=hashlib.sha256(os.fsencode(p)).hexdigest()
                ids=sorted((x['document_id'],x['source_path'],x['snippet']) for x in raw(t,ws,'information'))
                assert len(ids)==counts[0]
                return hashlib.sha256(json.dumps(ids).encode()).hexdigest()
            identity=backend()
            checks=[] if baseline else [('plan','plan',[],2)]
            for tag,op,args,code in checks+[('status','plan',['--status'],2),('verify','verify',[],1),
                    ('install','install',[],2),('upgrade','install',up,2)]:
                expected=0 if baseline else code
                out=act(op,*args,code=expected,readonly=op=="plan")
                result[tag]=[expected,out['verdict'],out.get('memory',{}).get('eligible')]
                if not baseline:assert 'restore' in json.dumps(out).lower(),tag
                if name.startswith('missing_history'):
                    message=json.dumps(out).lower()
                    assert 'matching private backup' in message and 'do not reset or reinstall' in message
                    assert 'rerun install' not in message and 'run install with' not in message
                assert snapshot(p)==before and backend()==identity and proof(t,n,p,pg)==counts
            if name.startswith('missing_history'):
                refused=refresh_code(t,kit,p)
                assert refused.returncode==3 and b'Incomplete restore' in refused.stderr
                assert snapshot(p)==before and backend()==identity and proof(t,n,p,pg)==counts
                result.update(worker=3,backend_digest=identity,files_preserved=True,action='matching private backup')
            data[name]=result
        blocked('omitted')
        if not baseline:
            damaged=snapshot(p)
            refresh=refresh_code(t,kit,p)
            assert refresh.returncode==3 and b'Incomplete restore' in refresh.stderr and not refresh.stdout
            assert act('plan','--status',offline=True,code=2)['verdict']=='refused'
            assert snapshot(p)==damaged and proof(t,n,p,pg)==counts
            data['worker_refused']=3
        (t.tmp/'saved-ledger').rename(events)
        assert snapshot(mark/'state')==state
        assert act('verify')['verdict']=='pass'
        data['full_restore']=act('plan','--status',readonly=True)['memory']['embedded']
        assert data['full_restore']==2
        if baseline:return data
        receipt=mark/'.blood-sources'
        assert receipt.stat().st_mode&0o777==0o600
        assert all(x not in receipt.read_text() for x in ('task_old','ctx_old','policy','storage','fixture'))
        original=events.read_bytes()
        events.write_bytes(b'')
        blocked('empty_ledger')
        events.write_bytes(original[:-12])
        blocked('partial_line')
        events.write_bytes((json.dumps(row(89))+'\n').encode())
        blocked('different_event_same_count')
        events.write_bytes(original)
        for name,file in [('missing_typed_source',doc),('missing_receipt',receipt),('missing_index',mark/'.blood-index')]:
            keep=t.tmp/name
            file.rename(keep)
            blocked(name)
            keep.rename(file)
        missing=[events,receipt,mark/'.blood-index']
        for f in missing:f.rename(t.tmp/f.name)
        blocked('missing_history_and_index')
        doc.rename(t.tmp/doc.name)
        blocked('missing_history_no_sources')
        (t.tmp/doc.name).rename(doc)
        for f in missing:(t.tmp/f.name).rename(f)
        before=snapshot(p)
        assert act('plan','--status',offline=True,code=3)['verdict']=='missing_prerequisite'
        assert act('verify',offline=True,code=1)['verdict']=='fail'
        assert act('install',offline=True,code=3)['verdict']=='missing_prerequisite'
        assert before==snapshot(p)
        data['offline']=[3,1,3]
        assert act('install')['verdict']=='unchanged'
        t.call(append,'-',data=json.dumps(row(18)))
        def ready():
            reply=act('plan','--status',readonly=True,code=(0,1,2))
            return reply['verdict']=='ready' and reply['memory']['embedded']==3
        assert until(ready)
        assert events.read_bytes().startswith(original)
        full=events.read_bytes()
        assert len(full.splitlines())==2
        counts=proof(t,n,p,pg)
        assert counts[:3]==[3,0,3]
        data['append']=counts
        events.write_bytes(original)
        blocked('missing_tail')
        events.write_bytes(full)
        active=mark/'.blood-index'
        active.rename(t.tmp/'current-index')
        subprocess.run(['/usr/bin/ditto',t.tmp/'private/project/.conductor-orca/.blood-index',active],check=True,env=t.env)
        blocked('older_index')
        active.rename(t.tmp/'older-index')
        (t.tmp/'current-index').rename(active)
        assert ready()
        doc.write_text(json.dumps(dict(obj,fact='procedure'))+'\n')
        preview=act('plan','--status',readonly=True,code=1)
        assert preview['memory']['pending']==1
        assert act('install')['memory']['embedded']==3
        assert act('verify')['verdict']=='pass'
        assert events.read_bytes()==full
        data['typed_update']=3
        assert act('install','--rollback-to',t.main,offline=True)['verdict']=='rolled_back'
        assert t.call(t.main/'bin/conductor-install','verify','--target',p,native=False,offline=True)['verdict']=='pass'
        assert events.read_bytes()==full
        data['rollback_rows']=2
        return data

if __name__=='__main__':
    print(json.dumps(exercise(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3:]==['--baseline']),indent=2))
