"""Additional controls outside the original denominators. Run on saved, unsealed receipts."""
from pathlib import Path
import json
import sys
root=Path(sys.argv[1])
refresh=json.loads((root/'refresh.json').read_bytes())
controls=json.loads((root/'controls.json').read_bytes())
assert refresh['binary']==controls['binary']=='927b5644da09eb8f9648745e08dde07a34870fdcf9fce757e08e0418e43ac75b'
results=[]
def check(label,ok):
    results.append(bool(ok))
    print('PASS' if ok else 'FAIL',label)


for name,c in controls['cases'].items():
    a=c['audit']
    assert a['workspace_mappings']==a['exact_self_hits']==a['padded_768']==a['documents']
    assert a['server_min_cosine']>.999 and not a['pending_chunks']
    for i,row in enumerate(c['before']):
        pair=[row,c['after'][i]]
        assert pair[0]['query']==pair[1]['query'] and pair[0]['want']==pair[1]['want']
        key=f'{name} {i+1}'
        if row['want'] is None:
            check(key+' CLI collision',all(v['cli'] is None and v['status']=='ambiguous'
               and v['scores'][0]==v['scores'][1] for v in pair))
            check(key+' pack collision',all(v['passed'] for v in pair))
        else:
            check(key+' CLI intended ID',all(v['cli']==v['want'] and v['status']=='matched' for v in pair))
            check(key+' pack expected evidence',all(v['passed'] for v in pair))
for name in ('missing_provider','wrong_provider'):
    obs=controls[name]
    check(name,obs['status']['rc']==obs['recall']['rc']==3 and obs['verify']['rc']==1
          and not obs['recall']['memory'].get('nearest') and obs['context_absent'] and obs['state_unchanged'])
check('correct provider restored',controls['recovered']['rc']==0)
check('refresh preview',refresh['plan']['memory']['pending']==3 and refresh['read_only'])
check('refresh coverage',refresh['refreshed']['exact_self_hits']==3 and refresh['verify']['rc']==0
      and refresh['v2_profiles'] and refresh['refreshed']['server_min_cosine']>.999)
check('refresh identity and retention',all(refresh[k] for k in
      ('ledger_intact','same_source_paths','same_index_names','prior_retained')))
check('repeat and replay',refresh['dedup_paths'] and all(refresh[label]['memory'][k]==0
      for label in ('dedup','repeat') for k in ('new_documents','new_vectors')))
check('distinct new append',refresh['append']['complete'] and refresh['preserved_prefix']
      and refresh['final_verify']['rc']==0 and refresh['final_audit']['exact_self_hits']==4
      and refresh['final_audit']['distinct_db_vectors']==3 and refresh['tie']['memory']['nearest'] is None
      and refresh['tie']['memory']['recall_status']=='ambiguous')
print(f'{sum(results)}/{len(results)} passed')
sys.exit(int(not all(results)))
