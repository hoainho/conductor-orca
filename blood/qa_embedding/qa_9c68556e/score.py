"""Run the original assertions in separate directories, never mix prior origins."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

root=Path(sys.argv[1]).resolve()
here=Path(__file__).resolve().parent
prior=here.parent/'qa_1f1ed3a0'
binary=(here/'pins.txt').read_text().split()[0]
assert (here/'check.py').read_bytes()==(prior/'check.py').read_bytes()
old=(prior/'pins.txt').read_text().split()[0]
assert (here/'regressions.py').read_text()==(prior/'regressions.py').read_text().replace(old,binary)


def read(name):
    data=json.loads((root/(name+'.json')).read_text())
    assert data['binary']==binary
    return data


def run(script,folder,label):
    proc=subprocess.run([sys.executable,'-IB',here/script,folder],capture_output=True,text=True)
    (root/(label+'.txt')).write_text(proc.stdout+proc.stderr)
    print(label,'status',proc.returncode,'PASS',proc.stdout.count('PASS '),'FAIL',proc.stdout.count('FAIL '))
    return proc


for origin,file in [('legacy','legacy-observed'),('native','native-refresh')]:
    data=read(file)
    with tempfile.TemporaryDirectory(dir='/private/tmp',prefix='memory-score-') as folder:
        shutil.copyfile(root/'controls.json',Path(folder)/'controls.json')
        shutil.copyfile(root/(file+'.json'),Path(folder)/'refresh.json')
        proc=run('regressions.py',folder,'regressions-'+origin)
    if origin=='legacy' and data.get('blocked'):
        assert proc.stdout.count('PASS ')==21 and "KeyError: 'pending'" in proc.stderr
        assert data['plan']['rc']==data['upgrade']['rc']==data['repeat']['rc']==data['dedup']['rc']==2
        assert data['verify']['rc']==1 and not data['v2_profiles'] and not data['prior_retained']
        assert all(r['alternate'] and not r['manifest'] and not r['config'] and
                   not r['changed'] and r['server_unchanged'] for r in data['observed'])
        print('Original 26 adjudication: preview, coverage, retention and replay failed. New append blocked.')
        print('21 passed 4 failed 1 blocked. See original incomplete trace. No replacement values.')
    else:
        assert 'Traceback' not in proc.stderr

if (root/'scope.rc').exists():
    proc=run('check.py',root,'checks')
    assert 'Traceback' not in proc.stderr
    for i in (2,3):
        bad=read('damage-'+str(i))
        if 'Ambiguous snapshot' in bad['damaged_preview'].get('error',''):
            print('Row',i,'prior removal guard masks checkpoint validation, including after repair.')

def stable(row,n,code):
    return row['rc']==code and row['rows']==row['counts']==n and all(
        row[k] for k in ('files','timestamps','server','versions'))


declined=read('extra-loss')['refusals']
assert len(declined)==13
assert all(stable(r,2,1 if r['action']=='verify' else 2) for r in declined)
print('All 13 refused operations unchanged across 5 restored copies including retries.')
for r in read('extra-checkpoint')['checks']:
    assert all(stable(r['tests'][k],3,rc) for k,rc in [('plan',2),('install',2),('refresh',3)])
    assert r['verify']==r['recovered']==0 and r['recovered_rows']==4
    print('Current incomplete vector',r['row'],'plan, install, refresh unchanged, repair verified.')
for i in (2,3):
    native=read('native-'+str(i))
    assert len(native['observed'])==2
    assert native['index_intact'] and native['server_intact'] and native['state_intact']
    assert all(r['rc']==2 and not r['changed'] and r['server_unchanged'] and not r['alternate']
               for r in native['observed'])
    assert native['recovered_audit']['exact_self_hits']==3 and native['after_restore_verify']['rc']==0
    print('Native v1 damaged row',i,'plan and install unchanged, repair verified.')
