"""Wrap only translation-sensitive QA commands in a non-inherited exclusive lock."""
from pathlib import Path
import fcntl,os,stat,subprocess,sys
n=Path(__file__).resolve().parent
r,out=map(Path,sys.argv[1:3])
label,suite,*args=sys.argv[3:]
private=out/'.sealed' if suite=='blind' else out
cmd=[sys.executable,'-IB',n/'run.py',r,suite,*args]
locked=suite in ('public','controls','blind','pack_blind','direct_blind','public_cases','public_direct') or (suite in ('origin','refresh') and '--damaged' not in args)
with (private/(label+'.json')).open('x') as result,(private/(label+'.log')).open('x') as log:
    def run():
        return subprocess.run(cmd,stdout=result,stderr=log,close_fds=True).returncode
    if locked:
        path='/private/tmp/aya-502-translation.AbmnnQq8'
        with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC),'rb') as f:
            assert stat.S_ISREG(os.fstat(f.fileno()).st_mode) and os.fstat(f.fileno()).st_size==0
            fcntl.flock(f,fcntl.LOCK_EX)
            print('exclusive translation lock acquired',file=log,flush=True)
            try:rc=run()
            finally:fcntl.flock(f,fcntl.LOCK_UN)
    else:rc=run()
(private/(label+'.rc')).write_text(str(rc)+'\n')
print(label,rc,flush=True)
