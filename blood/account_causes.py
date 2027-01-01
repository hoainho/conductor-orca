"""Classify every failing method without reading the real account or changing an assertion."""
from pathlib import Path
from collections import defaultdict,Counter
import json,re,sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from service_results import parsed

def collect(logs,side):
    files=sorted(logs.glob(side+'-*.log'))
    rows,diagnostics=parsed(files)
    assert len(rows)==408
    events=defaultdict(Counter)
    for p in files:
        for block in re.split(r'^={50,}\n',p.read_text(),flags=re.M)[1:]:
            name=re.match(r'^(?:FAIL|ERROR): .*?\((tests\.[^)]+)\)',block)[1]
            assert rows[name] in ('FAIL','ERROR')
            if re.search(r'Operation not permitted: [^\n]*?\.conductor/route-decisions\.jsonl',block):
                key='history'
            elif re.search(r'Operation not permitted: [^\n]*?\.conductor/repair-rounds',block):
                key='repair'
            elif re.search(r'Operation not permitted: [^\n]*?\.conductor/route-decisions/',block):
                key='receipt'
            elif 'Operation not permitted' in block:
                key='denied_no_path'
            elif 'JSONDecodeError:' in block:
                key='json'
            elif 'dispatch: route decision not found' in block:
                key='absent_receipt'
            elif re.search(r'AssertionError: \d+ != \d+',block):
                key='status'
            else:
                key='other_assertion'
            events[name][key]+=1
    assert set(events)=={k for k,v in rows.items() if v!='ok'}
    summary=sum(events.values(),Counter())
    assert sum(summary.values())==sum(d['events'] for d in diagnostics)
    def cause(c):
        direct=set(c)&{'history','repair','denied_no_path','receipt'}
        assert len(direct)<=1
        return next(iter(direct),'secondary_only')
    causes={k:cause(v) for k,v in events.items()}
    return dict(status=Counter(rows.values()),blocks=summary,method_counts=Counter(causes.values()),
                modules=Counter(k.split('.')[1] for k in events),details=dict(sorted(events.items())))

def main(logs,report):
    raw=json.loads((report/'release.json').read_text())['differences']
    fixture=json.loads((report/'matched.json').read_text())
    assert fixture['candidate']['totals']=={'ok':408} and not fixture['differences']
    result={}
    for name in ('uid-v9','uid-release','uid-fixed','uid-receipts'):
        if list(logs.glob(name+'-*.log')):
            data=collect(logs,name)
            assert set(data['details'])=={k for k in raw if k.split('.')[1] in ('test_quota_cli','test_dispatch')}
            result[name]=data
    oracle=result['uid-v9']['details']
    candidate=result['uid-receipts']['details']
    result['differing_failure_categories']={k:[v,candidate[k]] for k,v in oracle.items() if v!=candidate[k]}
    assert all(k.startswith('tests.test_dispatch.DispatchTest.test_schema_one_')
               and pair==[{'absent_receipt':1},{'receipt':1}]
               for k,pair in result['differing_failure_categories'].items())
    print(json.dumps(result,indent=2,sort_keys=True))
if __name__=='__main__':main(*map(Path,sys.argv[1:]))
