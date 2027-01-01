"""Public startup-inclusive measurements. Only dispatch consumes the new project context."""
import json,os,sys,hashlib,time,tempfile,subprocess
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from compare import ROOT,fixture,distribution
from memory_cases import Client,setup,document
import gitbench,wrapper_bench

def run(work,kit,root):
    os.umask(0o077)
    base=Path(tempfile.mkdtemp(dir=root))
    client=Client(base,root,setup(root))
    client.approve([document('quota')])
    memory={k:v for k,v in client.env.items() if k.startswith('CONDUCTOR_MEMORY')}
    memory['CONDUCTOR_MEMORY_TOPIC']='quota'
    raw=(fixture.HERE/'expected.json').read_bytes()
    expected=json.loads(raw)
    result=dict(inputs=hashlib.sha256(raw).hexdigest(),binary=hashlib.file_digest((kit/'native-bin/dispatch').open('rb'),'sha256').hexdigest(),cases={})
    names=('v9','candidate','memory')
    home=client.project
    env=fixture.setup(home)
    initial=fixture.snapshot(home)
    for key in ('startup','pick','alert-stub','report','report-many','gate-preview'):
        count=201 if key=='pick' else 31
        if key!='startup':step=next(s for s in fixture.cases()['read'] if s[0]==key)
        times={k:[] for k in names}
        ref=None
        for i in range(count+3):
            for k in range(3):
                idx=(i+k)%3
                folder=ROOT if idx==0 else kit
                trial=dict(env,**memory) if idx==2 else env
                fixture.ROOT=folder
                try:
                    if key=='startup':
                        t=time.perf_counter_ns()
                        r=subprocess.run([folder/'bin/report-check','--help'],env=trial,cwd=home,stdin=subprocess.DEVNULL,capture_output=True,timeout=10)
                        ms=(time.perf_counter_ns()-t)/1e6
                        obs=[r.returncode,r.stdout,r.stderr]
                        if ref is None:ref=obs
                        assert obs==ref and r.returncode==0,(key,idx,obs)
                    else:
                        obs,ms=fixture.invoke(home,trial,folder/'bin',initial,*step)
                        assert obs==expected[key],(key,idx,obs)
                finally:fixture.ROOT=ROOT
                if i>=3:times[names[idx]].append(round(ms,4))
        result['cases'][key]={k:distribution(v) for k,v in times.items()}
        print(key,file=sys.stderr,flush=True)
    result['cases']['report-git']=gitbench.main(kit,memory=memory)
    for k,v in wrapper_bench.main(work,kit,memory=memory)['cases'].items():
        result['cases']['installed '+k]=v
    for v in result['cases'].values():
        for idx in ('candidate','memory'):
            v[idx]['delta_vs_v9_percent']={k:round(100*(v[idx][k]/v['v9'][k]-1),3) for k in ('p50','p95')}
        v['memory']['delta_vs_candidate_ms']={k:round(v['memory'][k]-v['candidate'][k],4) for k in ('p50','p95')}
    return result
if __name__=='__main__':
    print(json.dumps(run(*[Path(x).resolve() for x in sys.argv[1:]]),indent=2))
