"""Check independent public fixtures. The held-out scorer runs separately, unchanged."""
import json
from pathlib import Path
import sys

root=Path(sys.argv[1])
pin=Path(__file__).with_name('pins.txt').read_text().split()[0]
counts=[]


def read(name):
    data=json.loads((root/(name+'.json')).read_bytes())
    assert data['binary']==pin
    return data


def check(label,ok):
    print('PASS' if ok else 'FAIL',label)
    counts.append(bool(ok))


for i in [2,3]:
    r=read(f'damage-{i}')
    repeat=read(f'full-{i}')
    assert r['damaged_row']==repeat['row']==i
    actions=repeat['refusals']
    for j,action in enumerate(['plan','install']):
        step=actions[j]
        old=r['damaged_preview' if not j else 'damaged_install']
        flags=['preview_local_unchanged','preview_server_unchanged'] if not j else [
              'state_intact','index_intact','server_intact']
        check(f'checkpoint {i} {action} refuses without changes',
            step['action']==action and old['rc']==step['rc']==2 and all(r[k] for k in flags)
            and step['docs']==3 and step['unchanged'] and not step['changed']
            and not r['after_refusal']['doc_v2'] and not r['after_refusal']['local_v2'])
    check(f'checkpoint {i} restored',repeat['recovered']==r['after_restore_verify']['rc']==0
        and r['recovered_audit']['exact_self_hits']==3 and r['recovered_audit']['server_min_cosine']>.999)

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

for key,v in read('topics').items():
    if key=='binary':
        continue
    for i,row in enumerate(v['before']):
        want=row['want']
        both=[row,v['after'][i]]
        check(key+' '+row['query'],all(r['rc']==0 and r['scoped'] and not r['private_in_output']
          and r['returned']==want and r['pack_ids']==([want] if want else []) for r in both))

print(sum(counts),'passed',len(counts)-sum(counts),'failed',0,'blocked')
sys.exit(int(not all(counts)))
