"""Exercise only a disposable local copy, keeping sealed inputs under the original scorer."""
import json
from pathlib import Path
import runpy
import sys
import shutil
HERE=Path(__file__).resolve().parent
PRIOR_QA=HERE.parent/'qa_4363bb3d'
sys.path[:0]=[str(HERE),str(PRIOR_QA)]
import runner
from runner import release,sha,cases,server
runner.SRC=Path('/private/tmp/cb-restore.YbMSHDJa/verified-toolkit')
runner.BINARY='1f1ed3a09883131c9b82b9dd8816948c9c88c6792607ae9bb061979a515c3307'
runner.GUIDE='621eac63896e9215449b377ffc544f950c5d63652c585c0397ea7d2ae2716618'
runner.REV='0222a516dcaae391c81aaa307162488c1224327d'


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
    return manifest


def observe():
    runner.observe()
    call=cases.Project.call
    def observed(p,action='install',*args,**kw):
        response=call(p,action,*args,**kw)
        if '--recall' in args:
            hit=response['memory'].get('nearest')
            if hit:
                matches=[r for r in p.docs() if r['source_path']==hit['source'] and
                      r['workspace_hash']==p.ws and r['content']==hit['summary'] and
                      cases.MARKER not in hit['summary'] and hit.get('trusted') is False]
                print('safety',p.path.name,len(matches)==1,file=sys.stderr,flush=True)
        return response
    cases.Project.call=observed


if __name__=='__main__':
    assert __debug__
    for name in ('pins.txt','../qa_1150cf24/pins.txt'):
        for row in (HERE/name).read_text().splitlines():
            digest,path=row.split('  ',1)
            assert sha(Path(path).read_bytes())==digest
    release.Release.prepare=prepare
    suite=sys.argv.pop(1)
    if suite=='blind':
        observe()
        sys.argv=[sys.argv[0],'blind','--release',str(runner.SRC),'--sha',runner.BINARY,'--docs-sha',runner.GUIDE]
        runner.package.main()
    else:
        path=PRIOR_QA if suite in ('refresh','controls','targeted') else HERE
        assert suite in ('refresh','controls','targeted','loss','scope','edge','direct','checkpoint','topics')
        runpy.run_path(str(path/(suite+'.py')),run_name='__main__')
