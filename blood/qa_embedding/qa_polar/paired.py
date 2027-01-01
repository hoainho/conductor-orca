"""Run balanced ABBA blocks, always one driver, cluster and translation case at a time."""
from pathlib import Path
import fcntl,json,sys,os,subprocess,time,stat,shutil,re
t=Path(__file__).resolve().parent
directory=Path(sys.argv[1])
directory.mkdir(mode=0o700)
a=t.parent/'qa_polar_reference'
b=t.parent/'qa_df885a5e'
blocks=[(a,'forward'),(b,'forward'),(b,'reverse'),(a,'reverse')]
with os.fdopen(os.open('/private/tmp/aya-502-translation.AbmnnQq8',os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC),'rb') as lock:
    assert stat.S_ISREG(os.fstat(lock.fileno()).st_mode) and os.fstat(lock.fileno()).st_size==0
    start=time.monotonic()
    fcntl.flock(lock,fcntl.LOCK_EX)
    (directory/'wait.txt').write_text(str(time.monotonic()-start))
    for i,(source,order) in enumerate(blocks):
        available=shutil.disk_usage('/private/tmp').free
        assert available>4*1024**3
        r=Path(sys.argv[2 if source==a else 3]) if len(sys.argv)==4 else Path((source/'root.txt').read_text().strip())
        key=('a' if source==a else 'b')+'-'+order
        print(i,key,'available',available,'load',os.getloadavg(),flush=True)
        log=directory/(key+'.log')
        with log.open('x') as err,(directory/(key+'.json')).open('x') as receipt:
            p=subprocess.run([sys.executable,'-IB',t/'vi_trial.py',source,order,r],
                             stdout=receipt,stderr=err,close_fds=True)
        (directory/(key+'.rc')).write_text(str(p.returncode)+'\n')
        assert p.returncode==0
        instance,=re.findall(r'^(/private/tmp/cbnb\.[A-Za-z0-9]{8})/nano-brain: OK$',log.read_text(),re.M)
        assert not Path(instance).exists()
        print(key,'removed',instance,flush=True)
