"""Separate focused observations. No historical scorer or blind fixture changes."""
from pathlib import Path
import json
import sys

root=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else Path(__file__).resolve().parent
def read(name):
    obs=json.loads((root/(name+'.json')).read_bytes())
    assert obs['binary']=='1150cf247c713c24d6f0ae07a4bb06383c3bbe743d2c44b99f93d61d08e0dc13'
    return obs


a,b,c,d,e=map(read,['backup','safety','queries','diagnostics','restricted-ipc'])
grades=[]
def check(name,ok):
    grades.append(bool(ok))
    print('PASS' if ok else 'FAIL',name)


check('Backup rehearsal after missing mapping',a['missing']['rc']==a['missing_verify']['rc']==1
      and a['repeat_install']['rc']==3 and a['damaged_mappings']==1 and a['original_damaged_db_preserved']
      and a['restored']['workspace_mappings']==a['restored']['exact_self_hits']==2
      and a['status']['rc']==a['verify']['rc']==0 and a['ledger_preserved'] and a['rows_and_vectors_identical'])
check('Dummy sensitive tasks and private fields reduced to opaque metadata',
      b['rows']==7 and b['original_preserved'] and b['opaque_metadata_only']
      and not b['marker_in_index'] and not b['marker_count'])
check('Foreign workspace API fails closed',b['foreign_get']==404 and b['foreign_vsearch']==0)
check('Local model and preprocessing mismatch refused',all(
      b[field+'_status']['rc']==2 and b[field+'_verify']['rc']==1 for field in ('model','preprocessing'))
      and b['restored_verify']['rc']==0)
check('Independent query and document profile agreement',len(c['observations'])==4 and not c['downloads']
      and c['min_document_cosine']>.999 and all(
        x['provider_dimensions']==768 and x['zero_padded'] and x['max_error']<1e-6
        and x['local_score_error']<1e-6 and x['server_score_error']<1e-3
        and x['local_is_max'] and x['server_is_max'] for x in c['observations']))
check('Blocked translation refuses upgrade, keeps original, normal control works',
      e['english']['rc']==e['unrestricted_translation_control']['rc']==0 and e['vietnamese']['rc']==3
      and 'translation' in e['vietnamese']['error'] and e['legacy_unchanged'] and e['retained'])
check('Blocked translation refuses recall, status and verify without mutation',
      d['blocked_accented_query_en']['rc']==e['missing_query_translation']['rc']==d['blocked_status']['rc']==3
      and d['blocked_verify']['rc']==1 and d['translation_unchanged'] and d['control_en']['rc']==0)
check('Incorrectly mapped vector detected despite no pending SQL chunks',
      d['wrong_vector_coverage']['pending_chunks']==0 and d['wrong_vector_coverage']['workspace_mappings']==2
      and d['wrong_vector_coverage']['exact_self_hits']==1 and d['wrong_status']['memory']['pending']==1
      and d['wrong_status']['rc']==d['wrong_recall']['rc']==d['wrong_verify']['rc']==1
      and d['wrong_retry']['rc']==3 and d['ledger_retained'])
check('English historical intent IDs before and after restart',all(
      len(d[name])==2 and all(r['raw_vector_order'][0]==r['conductor']==r['expected']
      and not r['raw_keyword_order'] and r['raw_scores'][0]-r['raw_scores'][1]>1e-6
      and r['conductor_rc']==0 for r in d[name].values()) for name in ('english_before','english_after')))
check('Opaque titles keep separate identities and ledger bytes',
      d['opaque_original_preserved'] and d['opaque_coverage']['workspace_mappings']==2)
check('Opaque title representations remain distinguishable',d['opaque_unique_values']==2)
check('Recall abstains on identical unrelated scores',len(set(d['opaque_scores']))==1
      and not d['opaque_recall']['memory'].get('nearest'))
print(f'{sum(grades)}/{len(grades)} focused checks passed')
sys.exit(int(not all(grades)))
