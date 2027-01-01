"""Exercise only a disposable local copy, keeping sealed inputs under the original scorer."""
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
runner.SRC=Path('/private/tmp/cbrecovery.jztygdql/corrected/frozen/toolkit')
runner.BINARY='9c68556ed78620fedac798b9a37480b1ca4296e4077a7e17de80d22b5c7decbb'
runner.GUIDE='088f96ba010cf2d0935df27a82cc15f7e1cdb3e0ae2242076f270530898d0404'
runner.REV='4ccf502dd8efea161ee434bd1cf34797230ec6c5'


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
    from verify import verify
    assert verify()['commit']==runner.REV
    release.Release.prepare=prepare
    suite=sys.argv.pop(1)
    if suite in ('additional','origin','public_cases'):
        runpy.run_path(str(HERE/(suite+'.py')),run_name='__main__')
    elif suite=='blind':
        observe()
        sys.argv=[sys.argv[0],'blind','--release',str(runner.SRC),'--sha',runner.BINARY,'--docs-sha',runner.GUIDE]
        runner.package.main()
    else:
        path=PRIOR_QA if suite in ('refresh','controls','targeted') else HERE.parent/'qa_1f1ed3a0'
        assert suite in ('refresh','controls','targeted','loss','scope','edge','direct','checkpoint','topics')
        runpy.run_path(str(path/(suite+'.py')),run_name='__main__')
