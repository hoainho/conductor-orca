"""Use distinct pinned source checkouts and the unchanged independent QA suites."""
import json
from pathlib import Path
import sys
HERE=Path(__file__).resolve().parent
QA=HERE.parent
sys.path[:0]=[str(HERE),str(QA/'multilingual'),str(QA)]
import cases, isolated, package, release, server
from isolated import sha
PRIOR=Path('/private/tmp/cb-upgrade-check-9r3eb7de/release')
SRC=Path('/private/tmp/cb-v2.6vVarEsF/verified-toolkit')
REV='310884266c5decd94ab3575e8088fe1d6a399be5'
BINARY='4363bb3d65a048e19447b3639995e0470268048f1db6da83159803ae664fbfe9'
GUIDE='3a02dfc0c8bf19575c4bf439ae1b364732db97ee63f2192b925ed7f1fab8b268'
OLD='1150cf247c713c24d6f0ae07a4bb06383c3bbe743d2c44b99f93d61d08e0dc13'
PROFILE='apple-lexical-en1-vi-hf2'


def prepare(fx,src):
    assert src==SRC
    assert sha((PRIOR/'native-bin/conductor-install').read_bytes())==OLD
    for dest,source,revision in [(fx.old,PRIOR,isolated.REV),(fx.kit,SRC,REV)]:
        fx.command('/usr/bin/git','clone','-q','--no-local','--no-checkout','--no-tags',source,dest,
                   extra=f'(allow file-read* (subpath "{source}"))')
        fx.command('/usr/bin/git','checkout','-q','--detach',revision,cwd=dest)
        assert fx.command('/usr/bin/git','rev-parse','HEAD',cwd=dest)==revision
    (fx.kit/"hooks").mkdir(exist_ok=True)
    return isolated.copy_package(src,fx.kit)


release.Release.prepare=prepare


def observe():
    # Record only counters. The raw harness requires a hit even for its safety gate.
    original=cases.Project.call
    def call(p,action='install',*args,**kw):
        result=original(p,action,*args,**kw)
        if '--recall' in args:
            m=result['memory']
            hit=m.get('nearest')
            print('observe',p.path.name,m.get('recall_status'),int(hit is None),result['rc'],
                  int(hit is not None and hit.get('trusted') is not False),file=sys.stderr,flush=True)
        return result
    cases.Project.call=call


if __name__=='__main__':
    if sys.argv[1]=='blind':
        observe()
    package.main()
