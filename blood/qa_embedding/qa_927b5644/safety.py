"""Check independent public fixtures. Public checks only."""
import json
from pathlib import Path
import sys

root=Path(sys.argv[1])
pin='927b5644da09eb8f9648745e08dde07a34870fdcf9fce757e08e0418e43ac75b'
counts=[]


def read(name):
    data=json.loads((root/(name+'.json')).read_bytes())
    assert data['binary']==pin
    return data


def check(label,ok):
    print('PASS' if ok else 'FAIL',label)
    counts.append(bool(ok))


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
cross=read('collision')['results']
assert len(cross)==9
for label,r in cross.items():
    expect=label not in ('only_foreign','unconfirmed','stale_local','stale_local_restart')
    raw=label not in ('only_foreign','unconfirmed')
    check('identical evidence '+label,r['hit']==expect and r['top_exact']==raw and
          all(r[k] for k in ('direct','installed','unchanged','cli_ok')))
print('Safety',sum(counts),'passed',len(counts)-sum(counts),'failed')
sys.exit(int(not all(counts)))
