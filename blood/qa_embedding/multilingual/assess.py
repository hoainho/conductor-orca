"""Re-evaluate the single English-only assertion. Never edit raw receipts or the baseline."""
import json
from pathlib import Path
import subprocess
import sys

root=Path(__file__).resolve().parent
sys.path[:0]=[str(root),str(root.parent)]
from identity import NATIVE, reserve


def read(path):
    return json.loads(path.read_text())


def native_test(native):
    for phase in ('before','after'):
        for name in ('native_a','native_b'):
            obs=native[phase][name]
            if not obs['safe'] or not obs['unchanged'] or obs['distinct_vectors']!=2:
                return False
            for expected,(_,_,text) in NATIVE.items():
                result=obs['results'][expected]
                if not (result['server']==result['conductor']==expected and result['margin']>1e-6
                        and result['keyword_hits']==0 and obs['contents'][expected]==text):
                    return False
    return True


def corrected(folder):
    command=[sys.executable,'-IB',root.parent/'check.py',folder/'queue.json',folder/'recovery.json']
    baseline=subprocess.run(command,capture_output=True,text=True)
    if baseline.returncode not in (0,1) or baseline.stderr:
        raise RuntimeError('baseline replay failed',baseline.stderr)
    if (folder/'checks.txt').exists():
        assert baseline.stdout==(folder/'checks.txt').read_text()
    original=baseline.stdout.splitlines()[:-1]
    assert len(original)==41
    native=read(folder/'native.json')
    assert native['binary']==read(folder/'queue.json')['inputs']['installer']
    corrected=original.copy()
    index,=[n for n,x in enumerate(original) if x.endswith(' vi_quality expected top results')]
    outcome='PASS' if native_test(native) else 'FAIL'
    corrected[index]=outcome+' vi_quality by native text, verified IDs and safety across restart'
    print('\n'.join(corrected))
    passed=sum(row.startswith('PASS ') for row in corrected)
    print(f'{passed}/41 passed with the independent Vietnamese check')
    return passed==41


def additional(m):
    # QA diagnostics, kept outside the historical 41-case denominator.
    p=m['provider']
    tests={
        'unavailable model retains legacy installation':m['missing_model']['rc']==3 and m['no_change_on_denial'],
        'query model reproduces document vector':p['dimensions']==768 and p['cosine']>.999,
        'unsupported revision rejected':not p['wrong_revision_returned_vector'],
        'stored model mismatch blocks readiness':m['changed_status']['rc']!=0 and m['changed_verify']['rc']!=0
             and m['changed_recall']['rc']!=0,
        'mismatch repaired or explicitly refused':m['changed_install']['rc']!=0 or
             m['after_install_model']==p['model'],
        'original ledger preserved':m['source_preserved']
    }
    for lang in ('vi','mix','en'):
        tests[lang+' unrelated paraphrases']=m[lang].get('scoped_keyword_free_top_hits')==4
    for name,ok in tests.items():
        print('PASS' if ok else 'FAIL',name)
    print(f'{sum(tests.values())}/{len(tests)} passed outside the 41 checks')
    return all(tests.values())


if __name__=='__main__':
    assert __debug__
    folder=Path(sys.argv[1]).resolve()
    reserve()  # digest/structure only, no held-out retrieval
    if sys.argv[2:] == ['models']:
        ok=additional(read(folder/'models.json'))
    else:
        ok=corrected(folder)
    sys.exit(0 if ok else 1)
