"""Checks outside the 26, 52 and 89 original assertions. Never inspect sealed items."""
from pathlib import Path
import sys,json,collections
n=Path(sys.argv[1])
pin=Path(__file__).with_name('pins.txt').read_text().split()[0]
def read(name):
    d=json.loads((n/(name+'.json')).read_bytes())
    assert d.pop('binary')==pin
    return d
for name in ['public','extra','paraphrase','topics','formats','novel','typed']:
    earlier=Path(__file__).resolve().parents[1]/'qa_d042535f'/(name+'.json')
    d=json.loads(earlier.read_bytes())
    d.pop('binary')
    print(name,'receipts identical to b65a84b6',read(name)==d)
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
if (n/'public_direct.json').exists() and (n/'public_direct.json').stat().st_size:
    direct=read('public_direct')['groups']
    original=read('public')['results']
    correct=0
    for k,g in direct.items():
        for side in ('forward','reverse'):
            for phase in ('before','after'):
                for a,b in zip(g[side][phase],original[side+k][phase],strict=True):
                    assert all(a[name]==b[name] for name in ('query','want','raw','cli','status','pack'))
                    assert a['direct']==a['pack']==a['cli']
                    correct+=int(a['direct']==a['want'])
    print('matched direct pack',correct,'correct of 72 observations')
