"""Compute only aggregate results for sealed items. No scorer or threshold mutations."""
from collections import Counter
import json
from pathlib import Path
import re
import sys

HERE=Path(__file__).resolve().parent
PREV=HERE.parent/'qa_9c68556e'
ROOT=Path(sys.argv[1])
PIN=(HERE/'pins.txt').read_text().split()[0]


def load(root,name):
    return json.loads((root/(name+'.json')).read_text())


def check_logs():
    paths=set()
    ports=set()
    for name in sorted(p.stem for p in ROOT.glob('*.log')):
        log=(ROOT/(name+'.log')).read_text()
        p,=re.findall(r'(/private/tmp/cbnb[.][a-zA-Z0-9]{8})/nano-brain: OK',log)
        assert p not in paths and p!='/private/tmp/cbnb.Dm4ClOLZ' and not Path(p).exists()
        assert 'verified_payload_files 300' in log
        pair,=re.findall(r'^private_ports ([0-9]+) ([0-9]+)$',log,re.M)
        paths.add(p)
        ports.update(pair)
        print('removed',name,p,*pair,'rc',(ROOT/(name+'.rc')).read_text().strip())
    print(len(paths),'distinct roots',len(ports),'distinct service/provider ports')


def category(want,got):
    if got is None:
        return 'abstain'
    return 'correct' if got==want else 'wrong'


def sealed():
    wrapper=load(ROOT,'pack')
    assert wrapper['binary']==PIN
    for base,label in [(PREV,'previous'),(ROOT,'development')]:
        data=load(base,'blind')
        summary=load(base,'blind-aggregate')
        assert data['frozen_sha256']==summary['digest']==wrapper['digest']
        if base==ROOT:
            assert data['binary']==PIN
        print(label,'original',summary['original_counts'])
        for lang in ('en','vi','mix'):
            grouped=[]
            diagnostics=[]
            for phase in ('before','after'):
                for order in ('a','b'):
                    tag=lang+'_'+order
                    cell=data[phase][tag]
                    assert cell['unchanged'] and cell['distinct_vectors']==4
                    raw=Counter()
                    cli=Counter()
                    outcomes={}
                    for key,r in cell['results'].items():
                        assert r['keyword_hits']==0 and r['margin'] is not None
                        raw['tie' if r['margin']<=1e-6 else category(key,r['server'])]+=1
                        cli[category(key,r['conductor'])]+=1
                        outcomes[key]=(r['server'],r['conductor'],r['verdict'])
                    diagnostics.append(outcomes)
                    pack=wrapper['phases'][phase][tag] if base==ROOT else {}
                    grouped.append((dict(raw),dict(cli),pack))
            print(label,lang,'same counts',all(r==grouped[0] for r in grouped),
                  'same raw and CLI winners',all(r==diagnostics[0] for r in diagnostics),
                  'raw / CLI / installed pack',grouped[0] if all(r==grouped[0] for r in grouped) else grouped)
            print('frozen decision by query across cells',summary['languages'][lang]['diagnostic_only'])
    t=(ROOT/'blind.log').read_text()
    refs=re.findall('^safety [a-z_]+ (True|False)$',t,re.M)
    hits=sum(r['conductor'] is not None for phase in ('before','after')
        for v in data[phase].values() for r in v['results'].values())
    assert len(refs)==hits
    print('verified untrusted scoped CLI hits',refs.count('True'),'of',hits)


def public(base,file):
    data=load(base,file)
    if base==ROOT:
        assert data['binary']==PIN
    totals={}
    for k,c in data.items():
        if k=='binary':
            continue
        def phase_data(phase):
            phase=c[phase]
            return phase if file=='topics' else phase['cli_and_pack']
        before,after=map(phase_data,('before','after'))
        assert before==after
        for r in before:
            assert r['rc']==0 and r['scoped'] and not r['private_in_output']
            assert len(r['pack_ids'])<=1
            cli=r['returned']
            pack=r['pack_ids'][0] if r['pack_ids'] else None
            if file!='topics':
                for phase in ('before','after'):
                    check=c[phase]['vector_and_keyword'][r['query']]
                    assert check['conductor_rc']==0 and check['conductor']==cli
                    assert check['raw_vector_order']==r['raw']
            want=r['want']
            label=('positive' if want is not None else 'negative')
            if file=='sparse' and k=='collision':
                label='collision'
            top=r['raw'][0] if r['raw'] else None
            tie=len(r['scores'])>1 and r['scores'][0]-r['scores'][1]<=1e-6
            seq=totals.setdefault(label,[Counter(),Counter(),Counter()])
            seq[0]['tie' if tie else category(want,top)]+=1
            seq[1][category(want,cli)]+=1
            seq[2][category(want,pack)]+=1
            print('  ',k,r['query'],'expect',want,'raw',r['raw'],'CLI',cli,r['status'],'pack',pack)
    for key,obs in totals.items():
        print(file,key,'raw / CLI / pack',*[dict(o) for o in obs])


if __name__=='__main__':
    check_logs()
    sealed()
    tests=load(ROOT,'polarity')
    for order in ('original','reverse'):
        c=tests[order]
        assert c['before']==c['after']
        for r in c['before']:
            assert r['summary_in_pack'] and r['pack_ids']==[r['returned']]
            print(order,r['query'],'expected',r['want'],'raw',r['raw'],'selected',r['returned'])
    for base,name in [(PREV,'previous'),(ROOT,'development')]:
        for f in (['public','topics'] if base==PREV else ['public','topics','sparse']):
            print(name,f)
            public(base,f)
