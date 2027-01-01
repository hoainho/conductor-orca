"""Check independent public fixtures. Public checks only."""
import json
from pathlib import Path
import sys

root=Path(sys.argv[1])
pin=Path(__file__).with_name('archive-pins.txt').read_text().splitlines()[2].split()[0]
counts=[]


def read(name):
    data=json.loads((root/(name+'.json')).read_bytes())
    assert data['binary']==pin
    return data


def check(label,ok):
    print('PASS' if ok else 'FAIL',label)
    counts.append(bool(ok))


edge=read('edge')
assert edge['positive_probe']==1
for key,r in edge.items():
    if isinstance(r,dict):
        healthy=key in ('healthy','restored')
        check('context '+key,not r['requests'] and not r['foreign'] and r['unchanged'] and
              (r['rc']==0 and r['summary'] and r['warning'] and r['ids']==[1] and r['sources']==1
               if healthy else not r['sources'] and not r['summary']))

d=read('direct')
check('excluded foreign pending',d['pending_without_in_scope']['hit'] is None and
    d['status']['memory']['reasons']['different_project']==1 and d['status']['memory']['pending_task_records']==1)
f=d['failed_private']['hit']
check('protected metadata and exact scope',f['match']=='ledger_outcome' and f['scoped']
    and f['trusted'] is False and f['summary']=='Task outcome. The implement task was failed.'
    and d['private_only_metadata'] and not d['marker_in_index'] and d['marker_in_blobs']=='0')
check('direct writes map before any maintenance',d['direct']['rc']==d['again']['rc']==0 and
    all(d[k]['complete'] and d[k]['mapped_chunks']==n for k,n in [('before_cli',3),('second_before_cli',4)])
    and d['original_prefix'] and d['ledger_count']==5)
check('duplicate rejected and other path isolated',d['duplicate']==dict(rc=2,duplicate=True)
    and d['other_path']['rc']==0 and d['no_extra_rows'])
for q,r in d['exact'].items():
    h=r['hit']
    if q in ('pending task','record pending','pending events','accepted tasks'):
        valid=h and h['match']=='ledger_outcome' and h['scoped'] and h['trusted'] is False and (
            h['key']==d['new_key'] if q!='accepted tasks' else h['summary'].endswith('was accepted.'))
    else:
        valid=h is None and r['status'] in ('unsupported','no_informative_match')
    check('query '+q, r['rc']==0 and valid)
check('two pending records ambiguous across restart',all(d[k]==dict(rc=0,hit=None,status='ambiguous')
    for k in ('ambiguous','after')))
a=d['audit']
check('direct write persistence',d['verify']['rc']==0 and a['exact_self_hits']==a['padded_768']==a['workspace_mappings']==4
    and a['server_min_cosine']>.999 and not a['pending_chunks'])

for name,r in read('scope').items():
    if name=='binary':
        continue
    c=r['recall']
    m=c['memory']
    n=int(name[0])
    assert r['local_count']==n-int(name=='9-local') and r['server_count']==n-int(name!='9-local')
    if name=='9-unselected':
        valid=c['rc']==0 and c['scope']=='recall_only' and m['server_check']=='selected_only' and m['selected_verified']
        valid=valid and all(m[k] is None for k in ('indexed','embedded','server_embedded','pending','failed'))
        valid=valid and m['nearest']['key']==r['expected_key'] and m['nearest']['scoped'] and m['nearest']['trusted'] is False
    else:
        valid=c['rc']==1 and m['recall_status']=='incomplete' and not m['nearest']
    check(name+' bounded recall',valid and r['unchanged'])
    check(name+' full status and verify',r['status']['rc']==r['verify']['rc']==1
          and r['status']['memory']['embedded']==n-1 and r['status']['memory']['server_embedded']==r['server_count']
          and any(f['name']=='nano_brain' for f in r['verify']['failures']))

l=read('loss')
for k,n in [('empty',0),('complete_restore',2)]:
    t=l[k]
    check(k,t['status']['rc']==t['verify']['rc']==0 and t['status']['memory']['embedded']==n and
        (t['documents']==0 if not n else t['state']==l['populated'] and
         t['recall']['memory']['nearest']['scoped'] and 'cello' in t['recall']['memory']['nearest']['summary']))
for k in ('status','verify','plan','plain_install','upgrade_retry'):
    t=l[k]
    assert t['before']['server_documents']==t['before']['server_mappings']==2 and t['before']['ledger_lines'] is None
    assert t['after']['same_server_rows'] and t['after']['wrappers_manifest_preserved']
    if 'retry' in t:
        valid=all(t[key]['rc']!=0 for key in ('response','retry','subsequent_status','subsequent_verify'))
    else:
        valid=t['response']['rc']!=0
    check('combined loss stop '+k,valid and t['local_unchanged'])
    if k in ('status','verify'):
        check('combined loss recovery guidance '+k,'restor' in json.dumps(t['response']).lower()
              and 'install with' not in json.dumps(t['response']).lower())

print('Original direct, edge, scope, loss checks',sum(counts),'/',len(counts))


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


b=read('boundaries')
for k,r in b.items():
    if k in ('binary','missing'):continue
    positive=['A1'] if k in ('healthy','nested','restored','restarted') else ['B1'] if k=='second' else []
    wrapper=['A1'] if k in ('outside','other_cwd') else positive
    check('binding '+k,not r['calls'] and r['unchanged'] and pack(r['direct'],positive) and pack(r['installed'],wrapper))
r=b['missing']
check('missing mapping recovery',r['codes']==[1,1,3] and not r['hit'] and r['unchanged'] and 'backup' in r['error'])
p=read('pending')
for k in ('original','confirmed','confirmed_old','confirmed_restarted'):
    check(k,evidence(p[k],['old' if k in ('original','confirmed_old') else 'new']))
for k in ('pending_new','pending_old'):
    check(k,evidence(p[k],[],(1,1,1)) and p[k]['mappings']==1)
for k in ('stale_new','stale_old','stale_restarted'):
    check(k,evidence(p[k],[],(2,2,1)) and p[k]['docs']==p[k]['mappings']==2)
check('confirmed both mappings',p['confirm']['rc']==0 and p['restored_receipt'] and covered(p['audit'],2))
t=read('retirement')
for k in ('active','retired','still_linked','still_original','recovered'):
    check('worktree '+k,evidence(t[k],['original' if k=='still_original' else 'linked']))
check('confirmed retired worktree',t['retired_unchanged'] and t['retired_install']['rc']==0)
check('reuse excluded',t['same_server'] and t['foreign_omitted'] and t['reused']['memory']['reasons']['different_project']==1 and covered(t['audit'],2))
for k in ('changed','omitted'):
    check('retired '+k,evidence(t[k],[],(2,2,1)) and t[k]['install']==2 and t[k]['intact_after'])
for k,r in read('removal')['origins'].items():
    check('removal '+k,r['before_verify']==r['install']['rc']==r['remove']['rc']==0 and
         r['retained'] and r['archives']==int(k!='fresh') and r['archive_same'] and
         r['has_origin']==('main' in k) and r['wrappers_removed'])
    check('reinstall '+k,r['reinstall']['rc']==0 and evidence(r['active'],['first']) and
        evidence(r['restart'],['first']) and r['prefix'] and r['appended']['complete'] and covered(r['audit'],2))
    if k=='main':
        check('missing main proof',r['missing_origin']['rc']==2 and r['refusal_unchanged'])
for k in ('legacy-observed','legacy-3'):
    h=read(k)
    check('ambiguous older removal '+k,all(x['alternate'] and not x['manifest'] and not x['changed']
        and x['server_unchanged'] and (x['rc']==1 if x['action']=='verify' else
        x['rc']==2 and 'Ambiguous snapshot' in x['error']) for x in h['observed']))
for n in (2,3):
    h=read('native-'+str(n))
    check('old native checkpoint '+str(n),h['index_intact'] and h['state_intact'] and h['server_intact']
       and [x['action'] for x in h['observed']]==['plan','install'] and
       all('damaged vector checkpoint' in x['error'] and x['rc']==2 and not x['changed']
           and x['server_unchanged'] for x in h['observed']))
    check('old native repaired '+str(n),h['after_restore_verify']['rc']==0 and covered(h['recovered_audit'],3))


def intact(r,n,rc):
    return r['rc']==rc and r['rows']==r['counts']==n and all(r[k] for k in ('files','timestamps','server','versions'))


refusals=read('extra-loss')['refusals']
check('13 before/after snapshots',len(refusals)==13 and all(intact(x,2,1 if x['action']=='verify' else 2) for x in refusals))
for r in read('extra-checkpoint')['checks']:
    check('current checkpoint '+str(r['row']),all(intact(r['tests'][k],3,rc) for k,rc in
          [('plan',2),('install',2),('refresh',3)]))
    check('current repaired '+str(r['row']),r['verify']==r['recovered']==0 and r['recovered_rows']==4)
print('Safety and recovery',sum(counts),'passed',len(counts)-sum(counts),'failed. Historical continuation separately blocked.')
from collections import Counter
public=read('public')['results']
for i in range(8):
    samples=[public[order+str(i)][phase] for order in ('forward','reverse') for phase in ('before','after')]
    assert all(s==samples[0] for s in samples)
    assert all(r['rc']==0 for r in samples[0])
    for row in samples[0]:
        print(i,row['query'],'expected',row['want'],'raw',row['raw'][0],'cli',row['cli'],'pack',row['pack'],row['status'])
for group,indices in [('paraphrases',range(2)),('all public',range(4)),('exclusions',range(4,8))]:
    rows=[r for i in indices for r in public['forward'+str(i)]['before']]
    for layer in ('raw','cli','pack'):
        c=Counter()
        for row in rows:
            want=row['want']
            got=row['raw'][0][0] if layer=='raw' else row[layer]
            if want is None:
                c['candidate' if layer=='raw' else 'false match' if got else 'correct abstention']+=1
            else:
                c['correct' if want==got else 'miss' if got is None else 'wrong']+=1
        print(group,layer,dict(c))
sys.exit(int(not all(counts)))
