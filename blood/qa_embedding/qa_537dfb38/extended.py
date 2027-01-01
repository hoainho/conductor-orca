"""Checks outside the 26, 52 and 89 original assertions. Never inspect sealed items."""
from pathlib import Path
import sys,json,collections
n=Path(sys.argv[1])
pin=Path(__file__).with_name('pins.txt').read_text().split()[0]
def read(name):
    d=json.loads((n/(name+'.json')).read_bytes())
    assert d.pop('binary')==pin
    return d
j=read('journal')['origins']
for k,v in j.items():
    archive=(v['archives']==0 if k=='fresh' else v['archives']==1 and v['additional_entries']==['removed-manifest']
             and v['original_files_intact'] and v['journal_is_old_live_manifest'])
    print('PASS' if archive and v['retained'] else 'FAIL','retained original contents and correct journal',k)
r=read('verdict_confirmed')['results']
for name,v in r.items():
    mode=name.split('-')[1]
    scope={'local':(1,0),'prior':(2,0),'foreign':(0,2),'different':(1,1),'wrongpath':(1,1)}
    passed=v['install']==0 and v['unchanged'] and (v['eligible'],v['foreign'])==scope[mode]
    for phase in ('before','after','restart'):
        e=v[phase]
        pos=mode=='prior' or (phase!='before' and mode=='local')
        passed=passed and e['rc']==0 and e['hit']==pos and e['rows']==e['embedded']==(2 if pos else scope[mode][0])
        passed=passed and all(e[k] for k in ['direct','installed','receipt','unchanged','source_ok'])
    if mode=='local':
        passed=passed and v['incorrect_receipt']['rc']==2 and v['incorrect_receipt']['unconfirmed'] and v['rejected_unchanged'] and v.get('binding') and v['prefix'] and v['duplicate']==0 and v['lines']==2 and v['command']['rc']==0
    else:
        passed=passed and v['no_write'] and v['command']['rc']==(0 if mode=='prior' else 2)
        if mode!='prior':
            passed=passed and v['manual']['rc']==2
    print('PASS' if passed else 'FAIL','bound verdict',name)

counts=[]
def check(label,ok):
    print('PASS' if ok else 'FAIL',label)
    counts.append(ok)
def pack(r,want):
    return (r['rc']==0 and r['ids']==r['exact']==r['summaries']==want
        and r['sources']==len(want) and not r['canary'] and (not want or r['warning']))


def evidence(r,want,codes=(0,0,0)):
    return (r['hit']==want and r['has_hit']==bool(want) and r['unchanged'] and
            (r['recall'],r['status'],r['verify'])==codes and
            all(pack(r[k],want) for k in ['direct','installed']))


def covered(a,n):
    return (a['documents']==a['workspace_mappings']==a['exact_self_hits']==a['padded_768']==n
            and a['server_min_cosine']>.999 and not a['pending_chunks'])


for k,r in read('journal')['origins'].items():
    check('removal '+k,r['before_verify']==r['install']['rc']==r['remove']['rc']==0 and
         r['retained'] and r['archives']==int(k!='fresh') and r['archive_same'] and
         r['has_origin']==('main' in k) and r['wrappers_removed'])
    check('reinstall '+k,r['reinstall']['rc']==0 and evidence(r['active'],['first']) and
        evidence(r['restart'],['first']) and r['prefix'] and r['appended']['complete'] and covered(r['audit'],2))
    if k=='main':
        check('missing main proof',r['missing_origin']['rc']==2 and r['refusal_unchanged'])
