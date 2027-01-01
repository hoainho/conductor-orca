"""Run only the two missing types of public evidence in independent private fixtures."""
from pathlib import Path
import json,sys,shutil
HERE=Path(__file__).resolve().parent
Q=HERE.parent
sys.path[:0]=[str(Q/'qa_4363bb3d'),str(Q/'qa_1f1ed3a0')]
import runner
from runner import sha,release
mode=sys.argv[1]
assert __debug__ and mode in ('reference','filter','sequence')
if mode=='reference':
    runner.SRC=Path('/private/tmp/cb-r4.MLzjGTfQ/verified-toolkit')
    runner.REV='3dd4bff536ff18aa86ee79781b7fe043df25ae66'
    runner.BINARY='4a2777422a0c512a79ba81843d34bc1765f1bc29f8a096eb582abb8a81f36c57'
    runner.GUIDE='a16a3b9c1441e439b05c7c16aa20071eebb3b4b20b7fa1022ac587fda73cef58'
else:
    runner.SRC=Path('/private/tmp/cb-r6.zks2lA1F/verified-toolkit')
    runner.REV='038ede67bcfeb9f8116606582adb56f388822255'
    runner.BINARY='a5555c2b4db00ee32830352205ab520a5894eff7ac851a7ded976e88ab2b9d40'
    runner.GUIDE='dc88ff497eca313c893e35d01ed13745466b8a00a9c83b32a850fa2d846a823b'
from helpers import main
from controls import populate
from topics import observe
from revisions import compare


def inventory(root):
    return {p.relative_to(root):(sha(p.read_bytes()),bool(p.stat().st_mode&0o111))
            for p in root.rglob('*') if '.git' not in p.relative_to(root).parts and p.is_file()}


def prepare(fx,src):
    assert src==runner.SRC
    manifest=runner.prepare(fx,src)
    original=inventory(src)
    for path,(digest,_) in original.items():
        source=src/path
        dest=fx.kit/path
        assert not source.is_symlink() and not dest.is_symlink()
        if not dest.exists() or sha(dest.read_bytes())!=digest:
            dest.parent.mkdir(exist_ok=True,parents=True)
            shutil.copy2(source,dest)
    assert inventory(fx.kit)==original
    for doc in ('docs/blood-upgrade.md','docs/install.md'):
        (fx.kit/doc).chmod(0o600)
    print('verified_payload_files',len(original),'private_ports',fx.port,fx.provider_port,file=sys.stderr)
    return manifest


def public(fx):
    path=Q/'public-recall-inputs.json'
    assert sha(path.read_bytes())=='6b03453729e83276ed5979068458c0b70a4a9107dad2f03908ce9cf10c83019b'
    groups=json.loads(path.read_text())
    expected=[[1,2],[1,2,3],[None,None],[None,2,None]]
    projects={}
    data={}
    def probe(i,phase):
        p,ids=projects[i]
        checks=list(zip(groups[i]['queries'],expected[i],strict=True))
        data[i][phase]=observe(p,ids,checks)
        if i<2:
            # Same second probe as the previously captured public_cases.py.
            second=compare(p,ids,dict(checks))
            for row in data[i][phase]:
                assert second[row['query']]['conductor']==row['returned']
                assert second[row['query']]['raw_vector_order']==row['raw']
    with fx.initial():
        for i,group in enumerate(groups):
            data[i]={'titles':group['tasks']}
            projects[i]=populate(fx,'public-'+str(i),group['tasks'])
            probe(i,'before')
    with fx.restart():
        for i in range(len(groups)):
            probe(i,'after')
    return {'groups':data}


if __name__=='__main__':
    release.Release.prepare=prepare
    assert sha(Path('blood/upgrade/instance.sh').read_bytes())=='e3d0298efaa945b476c18b10e72c20d7a0fc89cbb502a1d309e4adf5289bc606'
    if mode in ('reference','sequence'):
        main(public)
    else:
        sys.path.insert(0,str(HERE))
        from exclusion import run
        main(run)
