import sys,json,math,statistics as st
from pathlib import Path
from collections import Counter
def pct(v):
    return [round(st.median(v),3),round(sorted(v)[math.ceil(len(v)*.95)-1],3)] if v else []
def score(rows):
    pos=[r for r in rows if r['want']]
    neg=[r for r in rows if not r['want']]
    c=[r for r in pos if r['cli']==r['want']]
    w=[r for r in pos if r['cli'] and r['cli']!=r['want']]
    return dict(n=len(rows),positive=len(pos),raw_correct=sum(r['raw'][0][0]==r['want'] for r in pos),
      raw_top_cosine=pct([r['raw'][0][1] for r in rows]), correct=len(c),wrong=len(w),abstain=len(pos)-len(w)-len(c),
      negative=len(neg),false_accept=sum(bool(r['cli']) for r in neg),pack_agree=sum(r['cli']==r['pack'] for r in rows),
      status=dict(Counter(r['reason'] for r in rows)),ms={key:pct([r[key] for r in rows]) for key in ['raw_ms','cli_ms','pack_ms']})
def describe(path):
    payload=json.loads(path.read_text())
    rows=payload['results']
    keys={(r['group'],r['index']) for r in rows}
    result=dict(binary=payload['binary'],all=score(rows),
        inconsistent=sum(len({r['cli'] for r in rows if (r['group'],r['index'])==k})>1 for k in keys))
    if 'public' in path.name:
        first=[r for r in rows if r['order'][0]==1 and r['phase']=='initial']
        result['distinct']=score(first)
        result['passed']=sum(r['want']==r['cli'] for r in first)
        for label,group in [('paraphrases',{'0','1'}),('direct',{'3'}),('unrelated',{'2','3'}),('metadata',{'3'}),('exclusion',{'exclude0','exclude1','exclude2','exclude3'})]:
            cases=[r for r in rows if r['group'] in group]
            if label=='direct':cases=[r for r in cases if r['want']]
            if label=='unrelated':cases=[r for r in cases if not r['want'] and r['index']!=2]
            if label=='metadata':cases=[r for r in cases if r['index']==2]
            if cases:result[label]=score(cases)
    return result

if __name__=='__main__':
    root=Path(__file__).resolve().parent
    files=[p for p in root.glob('*.json') if p.name.startswith(('intent-','public-','constraint-')) and p.stat().st_size]
    scores={p.stem:describe(p) for p in files}
    pairs=json.loads((root/'paired.json').read_text())
    for h,rows in pairs.items():
        controls=next(json.loads(p.read_text()) for p in files if p.name.startswith('public-') and json.loads(p.read_text())['binary']==h)
        oracle={(r['group'],r['index']):r['cli'] for r in controls['results']}
        assert len(rows)==36 and all(r['cli']==r['pack']==oracle[r['group'],r['index']] for r in rows)
        scores['paired-'+h[:8]]=dict(all=score(rows),english=score([r for r in rows if r['group']!='0']),vietnamese=score([r for r in rows if r['group']=='0']))
    print(json.dumps(scores,indent=2))
