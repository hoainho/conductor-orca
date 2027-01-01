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
from verify import R
runner.SRC=R
runner.REV='fa0b47c95d6cb85a267ed6137ff1ee6fb4d2215a'
runner.GUIDE='5a781f0c58d10095871ea0f48f99e3b434fcc59aa4d0684858162c52b4bb24cd'
runner.BINARY='537dfb382e18d3880a7c424e3c9bda732834823a0db3724f420403782d9a2581'
previous=HERE.parent/'qa_6d792a5b'
sys.path.append(str(previous))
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


    h=HERE.parent/'qa_014501c7'
    t=HERE.parent/'qa_polar'
    sys.path.extend([str(h),str(t),str(HERE.parent/'qa_7d1e583e'),str(HERE.parent/'qa_a5555c2b')])
    if suite in ('boundaries','pending','retirement'):
        runpy.run_path(str(previous/(suite+'.py')),run_name='__main__')
    elif suite=='collision':
        runpy.run_path(str(HERE.parent/'qa_7d1e583e/collision.py'),run_name='__main__')
    elif suite in ('verdict_confirmed','copied','journal'):
        runpy.run_path(str(h/(suite+'.py')),run_name='__main__')
    elif suite=='blind':
        assert HERE.name=='qa_537dfb38'
        observe()
        sys.argv=[sys.argv[0],'blind','--release',str(runner.SRC),'--sha',runner.BINARY,'--docs-sha',runner.GUIDE]
        runner.package.main()
    elif suite in ('pack_blind','direct_blind'):
        assert HERE.name=='qa_537dfb38'
        import pack_blind
        if suite=='direct_blind':
            def pack(p,q):
                file=p.path/'question.yaml'
                file.write_text(json.dumps(dict(task=q)))
                env=dict(p.lab.env,POLICY_DIR=str(p.params[1]),OMP_CONFIG=str(p.params[3]))
                return p.lab.command(p.lab.kit/'bin/context-pack','personal','fixture','--task',file,extra=p.lab.client,cwd=p.path,env=env)
            pack_blind.pack=pack
        pack_blind.main(pack_blind.run)
    elif suite in ('novel','typed','formats','public_direct','fresh'):
        runpy.run_path(str(h/(suite+'.py')),run_name='__main__')
    else:
        assert suite in ('actions','body','conditions')
        runpy.run_path(str(t/(suite+'.py')),run_name='__main__')
