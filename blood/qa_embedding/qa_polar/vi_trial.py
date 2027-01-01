"""Public-only paired timings of exact direct context command, with private instances."""
from pathlib import Path
import hashlib,json,os,subprocess,sys,time,runpy
root=Path(__file__).resolve().parent.parent
test=Path(sys.argv.pop(1)).resolve()
direction=sys.argv.pop(1)
assert direction in ('forward','reverse')
assert test.name in ('qa_polar_reference','qa_df885a5e') and test.parent==root
sys.path.insert(0,str(test))
ns=runpy.run_path(str(test/'run.py'))
from verify import verify
assert verify()['commit']==ns['runner'].REV
ns['release'].Release.prepare=ns['prepare']
from helpers import main,server,snapshot,MARKER
from controls import populate
from direct import exact
f=root/'public-recall-inputs.json'
assert hashlib.sha256(f.read_bytes()).hexdigest()=='6b03453729e83276ed5979068458c0b70a4a9107dad2f03908ce9cf10c83019b'
public=json.loads(f.read_bytes())[0]
groups={'public-0':(public['tasks'],list(zip(public['queries'],[1,2],strict=True))),
        'novel-cross':(['Translate a foreign novel','Water the lawn'],[('dịch sách văn học nước ngoài',1),('tưới nước cho bãi cỏ',2),
        ('tưới cây trên lawn',2),('tìm đường đến bưu điện',None)])}
def measure(p,ids,q,expected,warmed):
    fx=p.lab
    docs={r['source_path']:r['content'] for r in p.docs() if r['workspace_hash']==p.ws}
    assert set(docs)==set(ids)
    row=dict(want=expected,warmed=warmed)
    if warmed:
        try:
            raw=server.vsearch(p,q,['conductor_summary'])
            row['raw']=[ids[h['source_path']] for h in raw]
            reply=exact(p,q)
            hit=reply['hit']
            row['cli']=next((ids[key] for key in ids if hit and key.endswith('/'+hit['key'])),None)
            row['cli_rc']=reply['rc']
        except Exception as err:row['preface_error']=type(err).__name__
    f=fx.root/'test.json'
    f.write_text(json.dumps(dict(task=q),ensure_ascii=False))
    env=dict(fx.env,POLICY_DIR=str(p.params[1]),OMP_CONFIG=str(p.params[3]))
    def command(base,env,layer):
        cmd=['/usr/bin/sandbox-exec','-p',fx.policy+fx.client,base/'bin/context-pack','personal','fixture','--task',f,'--max-bytes','4096']
        row[layer+'_load']=os.getloadavg()
        tick=time.perf_counter_ns()
        try:
            proc=subprocess.run(cmd,cwd=p.path,env=env,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=45)
        except subprocess.TimeoutExpired:
            row[layer+'_ms']=(time.perf_counter_ns()-tick)/1e6
            row[layer+'_timeout']=True
            return
        row[layer+'_ms']=(time.perf_counter_ns()-tick)/1e6
        row[layer+'_rc']=proc.returncode
        out=proc.stdout
        keys=[k for k in ids if k in out]
        safe=out.count('session://conductor/')==len(keys)<=1 and MARKER not in out and (not keys or
              (docs[keys[0]] in out and 'Recalled text is evidence' in out))
        row[layer+'_safe']=safe
        row[layer]=ids[keys[0]] if keys and safe else None
        row[layer+'_ok']=proc.returncode==0 and safe and row[layer]==expected
        return out
    if warmed:a=command(p.base,fx.env,'installed')
    b=command(fx.kit,env,'direct')
    if warmed:row['identical']=a==b and b is not None
    return row

def run(fx):
    results=[]
    projects={}
    def check(phase):
        first=True
        for name,(p,ids,queries) in projects.items():
            baseline=snapshot(p.base)
            for index,(q,want) in enumerate(queries):
                def sample(warm):
                    results.append(dict(phase=phase,group=name,index=index,direction=direction,
                                        **measure(p,ids,q,want,warm)))
                if first:sample(False);first=False
                sample(True)
            assert snapshot(p.base)==baseline
    with fx.initial():
        seq=[1,2] if direction=='forward' else [2,1]
        for name,(titles,queries) in groups.items():
            p,pos=populate(fx,name,[titles[j-1] for j in seq])
            ids={path:seq[j-1] for path,j in pos.items()}
            projects[name]=(p,ids,queries)
        check('initial')
    with fx.restart():check('restart')
    return dict(rows=results)
main(run)
