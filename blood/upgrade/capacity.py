"""Full distinct input boundary, without publishing thousands of test vectors."""
import hashlib,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from run import Trial,digest,row,snapshot

def exercise(n,k,old):
    t=Trial(n,k/'libexec/conductor-memory',package=k)
    out=dict(binary=digest(k/'libexec/conductor-memory'))
    topics="quota routing storage ledger checkpoint installer reporting recovery permissions scheduling performance verification".split()
    for pin,path in [('main',t.main),('v9',t.old)]:
        p=t.tmp/pin
        t.old_install(path,p)
        t.git('-C',path,'update-index','--force-write-index','--refresh')
        state=p/'.conductor-orca/state'
        state.mkdir(mode=0o700)
        ledger=state/'orca-ledger.jsonl'
        files=['file-'+ledger.name]
        for name,kind,fact in [('documents','document','procedure'),('decisions','decision','defer'),
                               ('outcomes','outcome','passed'),('checkpoints','outcome','blocked')]:
            f=state/(name+'.jsonl')
            files.append('file-'+f.name)
            f.write_text(''.join(json.dumps(dict(kind=kind,topic=topic,fact=fact,approved=True))+'\n' for topic in topics))
        rec=out[pin]={}
        def check(key,payload,code):
            ledger.write_bytes(payload)
            before=snapshot(p)
            v=t.call(t.cmd,'plan','--target',p,'--upgrade-from',path,readonly=True,code=code)
            assert snapshot(p)==before
            count=v.get('memory',{}).get('eligible')
            rec[key]=dict(exit=code,eligible=count,bytes=len(payload))
            return count
        for lf in (0,1):
            one=json.dumps(row(100)).encode()
            repeated=(one+b'\n')*8192+one+b'\n'*lf
            check(f'repeated8193_lf{lf}',repeated,2 if old and lf else 0)
            for count in (8192,8193,8194):
                dense=b'\n'.join(json.dumps(row(i+100)).encode() for i in range(count))+b'\n'*lf
                result=check(f'dense{count}_lf{lf}',dense,2 if old or count>8193 else 0)
                if not old and count<=8193:assert result==count+48
            if not old:
                full=one+b' '*(16777216-len(one)-lf)+b'\n'*lf
                assert check(f'bytes_at_lf{lf}',full,0)==49
                check(f'bytes_over_lf{lf}',b' '+full,2)
    # All event IDs are 64 hex bytes, followed by sorted file markers.
    # Calculate exact wire size independently of the native implementation.
    lines=sorted([hashlib.sha256(str(i).encode()).hexdigest() for i in range(8193+48)]+files)
    encoded='\n'.join(['v1','0'*64,'0'*64,*lines]).encode()
    out['maximum_receipt_layout']=dict(bytes=len(encoded),parts=3+len(lines))
    assert len(encoded)<1048576 and len(lines)+3==8249
    return out
if __name__=='__main__':
    print(json.dumps(exercise(*map(Path,sys.argv[1:3]),'--baseline' in sys.argv),indent=2))
