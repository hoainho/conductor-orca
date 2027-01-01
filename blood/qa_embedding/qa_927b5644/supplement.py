"""Extra synthetic assertions. Never read sealed data here."""
import sys,json
from pathlib import Path
n=Path(sys.argv[1])
pin=Path(__file__).with_name('pins.txt').read_text().split()[0]
def read(name):
    data=json.loads((n/(name+'.json')).read_text())
    assert data['binary']==pin
    return data
d=read('copied')
print('Counts',d['counts'])
assert d['db_unchanged']
assert d['raw_tie'][0]==d['raw_tie'][1]>d['raw_tie'][2]
assert d['counts']['equal_content']==dict(source_path=2,doc=2,chunk=2,mapping=2,vector=1,values=1,content=1)
assert d['counts']['combined']==dict(source_path=5,doc=5,chunk=5,mapping=5,vector=3,values=3,content=3)
healthy=['unique_local','unique_remote','restored','healthy_restart','healthy_other_restart']
tie=['tie','tie_restart']
for k,r in d['tests'].items():
    assert r['cli_ok'] and r['unchanged'] and all(x['ok'] and not x['foreign'] for x in r['packs']),k
    if k in healthy:
        assert r['cli_rc']==0 and r['hit'] and r['status']=='matched'
    elif k in tie:
        assert r['cli_rc']==0 and not r['hit'] and r['status']=='ambiguous'
    else:
        assert r['cli_rc']==2 and not r['hit'] and 'restore' in r['error'].lower()
    print('PASS',k)
assert len(d['tests'])==17
for name in ('public','extra','paraphrase'):
    data=read(name)['results']
    previous=json.loads((Path(__file__).resolve().parents[1]/'qa_7d1e583e'/(name+'.json')).read_text())['results']
    rows=[]
    print(name,'all public rankings, outcomes and scores identical to development',previous==data)
    for tag,r in data.items():
        if tag.startswith('reverse'):continue
        alt=data[tag.replace('forward','reverse')]
        for phase in ('before','after'):
            assert r['before']==r[phase]==alt[phase]
        rows.extend(r['before'])
    for layer in ['raw','cli','pack']:
        good=wrong=miss=reject=false=0
        for r in rows:
            hit=r[layer] if layer!='raw' else r[layer][0][0]
            if r['want'] is None:
                if hit is None:reject+=1
                else:false+=1
            elif r['want']==hit:good+=1
            elif hit is None:miss+=1
            else:wrong+=1
        print(name,layer,'right',good,'wrong',wrong,'positive abstentions',miss,'negative abstentions',reject,'negative candidates',false)
