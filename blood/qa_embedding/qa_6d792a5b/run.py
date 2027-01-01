"""Exercise only a disposable local copy, using only public synthetic tests."""
import json
from pathlib import Path
import runpy
import sys
import shutil
HERE=Path(__file__).resolve().parent
PRIOR_QA=HERE.parent/'qa_4363bb3d'
sys.path[:0]=[str(HERE),str(HERE.parent/'qa_1f1ed3a0'),str(PRIOR_QA)]
import runner
from runner import release,sha,cases,server
from verify import R,verify
runner.SRC=R
runner.BINARY='6d792a5b10b8d22dba3d781f64bf246581902037e2f18ac2a18fa2160b4abe67'
runner.GUIDE='0140d8f060f0aadc1131bf24d281a54b87306ff712c42f86446aa9dcff06de4f'
runner.REV='3098341a59d2b6a2170088ad27839026aba8deac'


def inventory(root):
    return {p.relative_to(root):(sha(p.read_bytes()),p.stat().st_mode&0o111!=0)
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
    print('verified_payload_files',len(original),file=sys.stderr)
    for doc in ('docs/blood-upgrade.md','docs/install.md'):
        (fx.kit/doc).chmod(0o600)
    print('private_ports',fx.port,fx.provider_port,file=sys.stderr)
    return manifest



if __name__=='__main__':
    assert __debug__ and verify()['commit']==runner.REV
    release.Release.prepare=prepare
    suite=sys.argv.pop(1)
    if suite in ('additional','origin'):
        directory=HERE.parent/'qa_9c68556e'
    elif suite in ('direct','loss','edge','scope'):
        directory=HERE.parent/'qa_1f1ed3a0'
    elif suite=='polarity':
        directory=HERE.parent/'qa_a5555c2b'
    else:
        assert suite in ('boundaries','retirement','pending','public','removal')
        directory=HERE
    runpy.run_path(str(directory/(suite+'.py')),run_name='__main__')
