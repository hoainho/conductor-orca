"""Stop and restart only the NanoBrain child of this fresh synthetic environment."""
from pathlib import Path
import sys,os,time,subprocess,json,socket,tempfile
from contextlib import contextmanager
sys.path.insert(0,str(Path(__file__).parent.resolve()))
from run import Trial,row,snapshot,digest,HERE

def until(check,seconds=15):
    deadline=time.monotonic()+seconds
    while not check():
        if time.monotonic()>deadline:return False
        time.sleep(.05)
    return True

@contextmanager
def restartable(pg,binary):
    # Reuse the same isolated startup profile on restart. Only the parent sh
    # holding this child handle can stop it. No PID from outside the script.
    os.umask(0o077)
    d=Path(tempfile.mkdtemp(prefix='cb-watch-',dir='/private/tmp'))
    sh=d/'instance.sh'
    original=(HERE/'instance.sh').read_text()
    one,sep,launch=original.rpartition('/usr/bin/sandbox-exec')
    assert sep and '"$P/nano-brain" serve' in launch and launch.endswith('wait "$brain"\n')
    sh.write_text(one+sep+launch.removesuffix('wait "$brain"\n')+'''
read -r action
[ "$action" = pause ] || exit 21
kill -TERM "$brain"
wait "$brain" || true
brain=
echo stopped
read -r action
[ "$action" = resume ] || exit 22
'''.replace('echo stopped','echo stopped > "$P/stopped"')+sep+launch)
    proc=subprocess.Popen(['/bin/sh',sh,pg.parent,binary],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
    try:
        n=Path(proc.stdout.readline().strip())
        assert n.parent==Path('/private/tmp') and n.name.startswith('cbnb.')
        ok=lambda:(n/'brain.log').exists() and 'embed-queue' in (n/'brain.log').read_text()
        assert until(ok)
        yield n,proc,ok
    finally:
        if proc.poll() is None:proc.terminate()
        proc.wait(timeout=20)
def trial(pg,binary):
    with restartable(pg,binary) as (n,proc,ok):
        t=Trial(n,binary)
        project=t.tmp/'restart'
        t.old_install(t.old,project)
        t.git('-C',t.old,'update-index','--refresh')
        opts=['--target',project]
        mark=project/'.conductor-orca'
        ledger=mark/'bin/ledger-append'
        t.call(ledger,'-',native=False,data=json.dumps(row(10)))
        t.call(t.cmd,'install',*opts,'--upgrade-from',t.old)
        def vectors():return len(list((mark/'.blood-index').glob('?'*64)))
        assert vectors()==1
        proc.stdin.write('pause\n');proc.stdin.flush()
        assert until(lambda:(n/'stopped').exists())
        with socket.socket() as guard:
            guard.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
            guard.bind(('127.0.0.1',t.port))
            t.call(ledger,'-',data=json.dumps(dict(row(11),outcome='failed')))
            start=time.monotonic()
            before=snapshot(mark/'state')
            reply=t.call(t.cmd,'verify',*opts,code=1,deny=f'(deny file-write* (subpath "{project}"))')
            time.sleep(max(0,55-(time.monotonic()-start)))
            assert vectors()==1 and snapshot(mark/'state')==before
        delay=time.monotonic()-start
        proc.stdin.write('resume\n');proc.stdin.flush()
        resume=time.monotonic()
        recovered=until(lambda:vectors()==2,10)
        elapsed=time.monotonic()-resume
        assert until(ok)
        status=t.call(t.cmd,'plan',*opts,'--status',readonly=True,code=(0,1,2))
        verified=t.call(t.cmd,'verify',*opts,deny=f'(deny file-write* (subpath "{project}"))')
        assert recovered and verified['verdict']=='pass' and status['memory']['embedded']==2
        assert snapshot(mark/'state')==before
        return dict(binary=digest(binary),outage_s=delay,automatic=recovered,reconnect_to_vector_s=elapsed if recovered else None,
            offline_verify=reply['verdict'],state_unchanged=True,online_verify=verified['verdict'],status=status.get('memory'))

if __name__=='__main__':
    print(json.dumps(trial(Path(sys.argv[1]),Path(sys.argv[2])),indent=2))
