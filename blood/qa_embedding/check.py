"""Evaluate the captured results. Exit 1 for an unmet acceptance case, 2 for no coverage."""
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parent
failures = []
checks = []


def check(name, ok):
    checks.append(name)
    print('PASS' if ok else 'FAIL',name)
    if not ok:
        failures.append(name)


def load(name):
    return json.loads((root / name).read_text())


def staged():
    a=load('staged.json')
    check('ledger coverage',a['legacy_inventory']['verified_get_and_vectors']==5)
    check('logs accounted',a['logs_status']['memory']['excluded']==2)
    check('empty state',a['empty_status']['rc']==0 and a['empty_status']['memory']['eligible']==0)
    check('repeat no writes',a['legacy_repeat']['memory']['new_documents']==a['legacy_repeat']['memory']['new_vectors']==0)
    check('marker excluded',not a['marker_in_body_or_index'])
    check('workspace isolation',a['boundary']['cross_get']==404 and not a['boundary']['foreign_keyword_hits'])
    check('offline and unavailable fail closed',a['offline_upgrade']['rc']==a['model_denied']['rc']==3)
    check('missing vector repair',a['missing_vector']['rc']==1 and a['vector_repair']['memory']['new_vectors']==1)
    check('between-write resume',a['resumed_inventory']['verified_get_and_vectors']==24)
    check('publication resume',a['publication_kill']['rc']==-9 and a['publication_retry']['rc']==0)
    check('native server embeddings',a['totals']['embeddings']==a['totals']['chunks']>0)
    check('semantic paraphrases',all(x['matches'] for x in a['restart_semantic'].values()))
    check('one authoritative outcome',a['edit_retention']['keyword_hits']==1)


def legacy():
    a,b,c,d = [load(name+'.json') for name in ('staged','integrated','refresh','events')]
    assert a['inputs']['installer_sha256'] != b['inputs']['installer_sha256'] == c['binary'] == d['binary']
    check('five old rows produce five scoped documents and local vectors', all(
        x['legacy_inventory']['verified_get_and_vectors']==5 and x['legacy_inventory']['max_abs_error']<1e-6
        for x in (b,)))
    check('non-ledger logs counted as private', b['logs_status']['memory']['excluded']==2)
    check('empty state', b['empty_status']['rc']==0 and b['empty_status']['memory']['eligible']==0)
    check('no duplicate writes', all(b[k]['memory']['new_documents']==b[k]['memory']['new_vectors']==0
                                     for k in ('legacy_repeat','empty_repeat','edit_repeat','resumed_repeat')))
    check('rejected unapproved and malformed entries', b['typed_install']['memory']['excluded']==5
          and b['other_types_install']['memory']['excluded']==5 and not b['marker_in_body_or_index'])
    check('workspace boundaries', b['boundary']['cross_get']==404 and not b['boundary']['foreign_keyword_hits']
          and b['wrong_workspace']['rc']==2)
    check('model and endpoint fail closed',all(b[k]['rc']==3 for k in (
        'model_denied','fresh_model_denied','offline_upgrade','offline_recall','fresh_missing_port')))
    check('automatic online refresh', b['live_append']['vectors']==b['live_append']['documents']==1)
    check('offline and missing local vector fail verify', all(b[k]['rc']==1 and b[k]['nano_brain'] is False
                                                             for k in ('offline_verify','missing_verify')))
    check('unindexed row not ready after long outage', c['pending_status']['rc']==c['pending_verify']['rc']==1
          and c['pending_status']['memory']['pending']==1 and c['pending_verify']['nano_brain'] is False)
    check('operator recovery', c['repair']['memory']['new_vectors']==1 and c['recovered_verify']['rc']==0)
    check('between-write interruption resumes', all(x['interrupt']['rc']==-9 and x['resume']['rc']==0
          and x['resumed_inventory']['documents']==24 for x in (b,)))
    check('during publication interruption resumes',all(x['publication_kill']['rc']==-9 and
          x['publication_retry']['rc']==0 for x in (b,)))
    check('service has embeddings for all chunks', all(x['totals']['embeddings']==x['totals']['chunks']>0
                                                       for x in (b,)))
    check('both task intents distinguishable', c['collision']['distinct_winners']==2)
    check('all four paraphrases rank correctly after restart',all(x['matches'] for x in b['restart_semantic'].values()))
    check('format stable and replay deduplicated', d['stable_paths'] and d['replay_install']['memory']['eligible']==2)
    check('separate run and update',d['event_inventory']['documents']==2)
    check('no stale active fact on edit',b['edit_retention']['keyword_hits']==1)


def queued(a,b):
    folder=(root / sys.argv[1]).parent
    c,d=load(folder / 'backlog.json'),load(folder / 'revisions.json')
    assert a['inputs']['installer']==b['binary']==c['binary']==d['binary']
    check('empty fresh install',c['fresh']['rc']==0 and c['fresh']['memory']['eligible']==0)
    check('regular queue and PostgreSQL',a['backend']['queue_capacity']>0 and a['backend']['pg_status']=='healthy')
    check('duplicate install no writes',a['repeat']['memory']['new_documents']==a['repeat']['memory']['new_vectors']==0)
    check('literal search positive and semantic probes have zero keyword hits',c['positive_keyword']>0 and
          all(not r['keyword_hits'] for label in ('restart_semantic','restart_intents','restart_vi')
              for r in a[label].values()))
    check('online automatic refresh',a['online_append']['complete'] and a['auto_verify']['rc']==0)
    check('both genuine event types retained',d['history_status']['memory']['eligible']==len(d['history_texts'])==2)
    check('current-only Conductor recall',all(r['conductor']==r['expected'] for label in
          ('edit_before','edit_after') for r in d[label].values()))
    check('Vietnamese IDs unambiguous across restart',all(r['conductor']==r['expected'] and
          r['raw_vector_order'][0]==r['expected'] and len(set(r['raw_scores']))>1
          for label in ('vi_before','vi_after') for r in d[label].values()))
    check('unseen English intents retain distinct representations',c['holdout_audit']['distinct_db_vectors']==3)
    check('automatic recovery after 55s outage within 5s observation', c['before_cli']['complete'])
    check('long outage readiness matches coverage',c['before_cli']['complete']==(c['verify']['rc']==0)
          ==(c['status']['rc']==0))
    check('long outage eventual coverage',c['restored_verify']['rc']==0 and c['restored']['workspace_mappings']==2)
    check('missing server mapping fails both checks',c['missing_backend_verify']['rc']==1 and
          c['missing_backend_status']['rc']==1 and c['missing_backend_status']['memory']['pending']==1)
    check('reinstall repairs missing mapping',c['after_reinstall']['mapped_chunks']==2)
    check('no orphan temporary file after recovery',b['temp_leftovers']==0)
    check('serve-only blocked',a['serve_only']['rc']!=0 and a['negative_unchanged'])
    check('unverified preview',a['plan']['memory'].get('server_check')=='unverified'
          and a['plan']['memory']['server_embedded'] is None)
    check('legacy coverage',a['upgrade']['rc']==0 and all(a['upgrade']['memory'].get(k)==5
          for k in ('eligible','indexed','local_vectors','server_embedded','embedded')))
    for label, expected in [('coverage',5),('typed_audit',4),('intent_audit',2),('vi_audit',2),
                             ('formatted_scope',2),('paired_scope',2),('restart_audit',4),
                             ('post_restart_audit',2)]:
        r=a[label]
        check(label+' persisted, padded, self-retrievable',r['documents']==r['chunks']==r['workspace_mappings']
              ==r['padded_768']==r['exact_self_hits']==expected and r['server_min_cosine']>.999)
    check('cross-workspace exclusion',a['foreign_get']==404 and a['foreign_vector_hits']==0)
    check('no excluded content markers', a['marker_in_blobs']=='0')
    check('persisted across restart',a['db_unchanged'])
    for label in ('typed_quality','restart_semantic','intent_quality','restart_intents','vi_quality'):
        check(label+' expected top results',all(r['server_match'] and r['local_match'] for r in a[label].values()))
    check('stable normalized events',a['stable_paths'] and a['replay_install']['memory']['eligible']==2)
    check('automatic recovery before any CLI operation',a['automatic_restart']['complete']
          and a['post_restart_verify']['rc']==0 and 'operator_repair' not in a)
    for mode in ('temp','published'):
        check(mode+' kill and resume',b[mode+'_kill']['rc']==-9 and b[mode+'_partial']['original_link']
              and b[mode+'_retry']['rc']==0 and b[mode+'_verify']['rc']==0
              and b[mode+'_recovered']['workspace_mappings']==12)
    check('model unavailable refused',b['model_denied']['rc']==3)
    check('one missing vector fails checks',b['missing_verify']['rc']==b['missing_status']['rc']==1)
    check('edit retires outdated fact',b['edit_visible']['queries']==1)


if __name__=='__main__':
    if sys.argv[1:]==['staged']:
        staged()
    elif sys.argv[1:]==['legacy']:
        legacy()
    elif len(sys.argv)==3:
        queued(load(sys.argv[1]),load(sys.argv[2]))
    else:
        sys.exit(2)
    print(f'{len(checks)-len(failures)}/{len(checks)} passed')
    sys.exit(int(bool(failures)))
