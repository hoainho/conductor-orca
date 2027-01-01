"""Read-only validation of archived evidence against durable source. No service or OS account needed."""
from pathlib import Path
import ast,contextlib,hashlib,io,json,re,sys
D=Path(__file__).resolve().parent
B=D.parent
sys.path.insert(0,str(B))
import fault_metrics
if sys.flags.optimize:sys.exit('Run with assertions enabled')
def read(name):
    return json.loads((D/(name+'.json')).read_text())
for p in D.rglob('*.json'):
    json.loads(p.read_text())
for p in [*B.glob('*.py'),Path(__file__)]:
    ast.parse(p.read_text())
manifest=read('manifest')
for name,expected in manifest['source_sha256'].items():
    assert hashlib.sha256((B.parent/name).read_bytes()).hexdigest()==expected,name
assert len(manifest['commands'])==24 and not any(v['embedded_python'] for v in manifest['commands'].values())
print('Source hashes and syntax OK, 24/24 manifest entries without CPython')
for doc in D.glob('*.md'):
    for link in re.findall(r'\]\(([^)]+)\)',doc.read_text()):
        assert (doc.parent/link).exists(),(doc,link)
assert read('release')['candidate']['selected']==1555 and len(read('release')['differences'])==385
for name in ['uid-v9','uid-receipts']:
    data=read('causes')[name]
    assert len(data['details'])==383 and sum(data['blocks'].values())==801
assert not read('uid-receipts')['differences']
assert len(read('causes')['differing_failure_categories'])==2
assert len(read('latest/account_boundary'))==26
for row in read('latest/account_boundary').values():
    assert row['v9-bin']==row['release-bin']==row['release-native-bin']
assert len(read('receipts'))==8
for label,row in read('receipts').items():
    for side,v in row.items():
        assert v['code']==9 and not v['ledger'] and not v['calls']
    assert row['direct']==row['public']
    assert (row['v9']==row['public'])==(label!='denied-empty')
print('UID control 383 matched method IDs, 801 events per side, 2 different messages. Receipt refusal 8/8 exits, 7/8 messages')
assert read('approved')['candidate']['totals']=={'ok':408} and not read('approved')['differences']
fault=read('comparison')
assert len(fault['launches'])==9 and sum(fault['launches'].values())==67
assert fault['final']['methods']=={'ok':9} and fault['final']['contract']=={}
assert {k:len(v) for k,v in fault['final']['dynamic_values_removed'].items()}=={'stdout':26,'stderr':1}
a,b=[read('trace-'+name)['observations'] for name in ('v9','final')]
assert len(a)==len(b)==67
for x,y in zip(a,b):
    for k in ('code','ledger_mode','ledger','decision','used','same_link','claims','test','subtest'):
        assert x[k]==y[k],k
print('Test-only 408/408. Faults 9/9, 67 launches, 26 stdout and 1 stderr difference after variable IDs')
for side in ('release','v9'):
    msg=(D/'latest'/('daily-'+side+'-complete.log')).read_text()
    assert 'Ran 2 tests' in msg and msg.strip().endswith('OK')
guards=read('latest/guard-upgrade')
assert len(guards)==6 and all(v['legacy_left']==0 and v['rollback'] and v['pre_blocks'] for v in guards.values())
assert read('latest/guard_cases')['assertions']==178
assert 'first mismatch 6' in (D/'latest/claude-original.txt').read_text()
assert (D/'latest/claude-controlled.txt').read_text().count('21 observations')==3
print('Daily complete 2/2 per side, guard upgrades 6/6, guard assertions 178/178. Original command mismatch retained')
for side in ('v9','bin','native-bin'):
    assert read('latest/frozen-'+side)['passed']==42
assert 'All seven installed routes' in (D/'latest/routes.txt').read_text()
proof=(D/'latest/memory_compat.txt').read_text()
assert json.loads(proof.splitlines()[0])['passed']==42 and 'blood 45 checks' in proof
assert len(read('latest/no_provider_cases')['public']['help'])==24
assert read('latest/threeway')['binary']==manifest['commands']['dispatch']['sha256']==read('latest/guard_cases')['binary']
assert read('latest/threeway')['inputs']==hashlib.sha256((B.parent/'tests/compatibility/expected.json').read_bytes()).hexdigest()
for folder in [D,D/'latest']:
    out=io.StringIO()
    with contextlib.redirect_stdout(out):fault_metrics.main(folder)
    assert out.getvalue()==(folder/'paired.md').read_text()
ack=read('latest/lost-ack')
assert ack['commits_confirmed_before_disconnect']==ack['server_rows_before']==ack['server_rows_after']==1 and ack['duplicate_rejected']
resume=read('latest/restart')
assert resume['prior_document_found'] and resume['recovered_document_found'] and resume['after_restart']['pending']==0
print('42 frozen, 24 help, 45 installed checks. Recomputed two series of 635 per arm, 33 writes, 11 queries, 21 isolation cases, lost ack and restart OK')
