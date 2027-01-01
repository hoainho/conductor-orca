"""Retain comparisons at three levels. Never edit or strip the source observations."""
from pathlib import Path
import collections, json, re,sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from service_results import parsed

def capture(path):
    text=path.read_text()
    statuses,details=parsed([path])
    return dict(methods=statuses,diagnostics=details,observations=json.loads(text.split('FAULT_TRACE ')[1]))

def normalize(record,implementation=False):
    def dynam(text):
        text=re.sub(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', '<uuid>',text)
        text=re.sub(r'/private/tmp/cb[A-Za-z0-9_]{8}/bin\b','<tools>',text)
        expires=record['fault'].get('FIXTURE_OWNER_EXPIRES')
        if expires:text=text.replace(expires,'<fixture-expiry>')
        return text
    out=json.loads(dynam(json.dumps(record)))
    if implementation:
        # The direct native command is visible in the printed preview too.
        out['stdout']=out['stdout'].replace(sys.executable+' -I -B <repo>/bin/install-claude-hooks','<repo>/bin/install-claude-hooks')
        wrapper="Exception ignored in: <_io.TextIOWrapper name='<stdout>' mode='w' encoding='utf-8'>\nBrokenPipeError: [Errno 32] Broken pipe\n"
        if record['code']==120 and record['fault'].get('FIXTURE_TERMINAL_FAULT')=='print':
            out['stderr']=out['stderr'].removesuffix(wrapper)
    return out

def compare(a,b,stage):
    left=a['observations'];right=b['observations']
    assert len(left)==len(right)
    keys=list(left[0])
    results={}
    for i,(x,y) in enumerate(zip(left,right)):
        assert x['test']==y['test'] and x['subtest']==y['subtest']
        if stage!='raw':
            x,y=[normalize(v,stage=='contract') for v in (x,y)]
        for key in keys:
            if x[key]!=y[key]:results.setdefault(key,[]).append(i)
    return results

def run(logs,out):
    captures={}
    for name in ('v9','red','after','ordered','final'):
        p=logs/(name+'.log')
        if not p.exists():continue
        data=capture(p)
        (out/('trace-'+name+'.json')).write_text(json.dumps(data,indent=2,ensure_ascii=False)+'\n')
        captures[name]=data
    baseline=captures['v9']
    cases=collections.Counter(r['test'] for r in baseline['observations'])
    results={'launches':cases,'exit_histogram':collections.Counter(r['code'] for r in baseline['observations'])}
    for name,t in captures.items():
        result=dict(methods=collections.Counter(t['methods'].values()),calls=len(t['observations']),assertion_failures=t['diagnostics'][0]['events'])
        if len(t['observations'])==sum(cases.values()) and name!='v9':
            for stage in ['raw','dynamic_values_removed','contract']:
                result[stage]=compare(baseline,t,stage)
        results[name]=result
    print(json.dumps(results,indent=2))
    if 'final' in results:
        assert results['final']['methods']=={'ok':9}
        assert results['final']['contract']=={},results['final']['contract']
        assert sum(cases.values())==67
if __name__=='__main__':run(*map(Path,sys.argv[1:]))
