"""Rotating, process-inclusive timings using isolated toolkit copies and test policies."""
from pathlib import Path
import sys,json,math,statistics,platform,os
sys.path.insert(0,str(Path(__file__).parent.resolve()))
from run import Trial,row,digest

def dist(values):
    return dict(n=len(values),p50=statistics.median(values),p95=sorted(values)[math.ceil(.95*len(values))-1],ms=values)

def bench(t,control):
    control=t.package('Blood control',control)
    builds=dict(v9=t.old,control=control,release=t.kit)
    fx=t.old/'tests/fixtures'
    inputs=['--policy-dir',fx/'policy','--omp-config',fx/'omp.yml']
    times={};projects={}
    paths=['help','plan','fresh','repeat','policy','verify']
    for side,kit in builds.items():
        times[side]={key:[] for key in paths}
    for i in range(32):
        names=list(builds)
        for side in names[i%3:]+names[:i%3]:
            kit=builds[side]
            cmd=kit/'bin/conductor-install'
            project=t.tmp/f'{side}-{i}'
            projects[side]=project
            t.git('init','-q',project)
            options=['--target',project,*inputs]
            for key,args in zip(paths,[[cmd,'--help'],[cmd,'plan',*options],[cmd,'install',*options],[cmd,'install',*options],
                 [project/'.conductor-orca/bin/policy-check','--json'],[cmd,'verify','--target',project]],strict=True):
                reply=t.call(*args,native=side!='v9' and key!='verify',raw=key=='help',readonly=key in ('help','plan','policy'))
                if key!='help':
                    expected={'plan':'planned','fresh':'installed','repeat':'unchanged','policy':'pass','verify':'pass'}[key]
                    assert reply['verdict']==expected,(side,key,reply)
                if i:times[side][key].append(t.ms)
    return dict(platform=platform.platform(),order='rotate each round, one warm-up, sandbox-exec plus wall-clock child runtime',
        inputs='same fixture policy, OMP configuration and empty Git project. Verify allows shipped v9 Python fixture programs in every arm.',
        identity={side:digest(kit/('bin/conductor-install' if side=='v9' else 'native-bin/conductor-install')) for side,kit in builds.items()},
        metrics={k:{p:dist(rows) for p,rows in v.items()} for k,v in times.items()})
if __name__=='__main__':
    source=Path(sys.argv[2])
    trial=Trial(Path(sys.argv[1]),source,package=source if source.is_dir() else None)
    print(json.dumps(bench(trial,Path(sys.argv[3])),indent=2))
