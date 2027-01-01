"""Validate the frozen manifest and run pinned inputs on a detached, independent copy."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import runner
from runner import sha, release, isolated
F=Path('/private/tmp/cbnext.eyeTFReL/frozen/toolkit')
HEAD='61b118af88c4d0ac9758e32be0d4a5139fa918cd'
TREE='74c9207d64f3584a6000b929793b2e7ee98ef1c6'


def git(*args):
    return subprocess.check_output(['/usr/bin/git','-C',F,*args],text=True,
        env=dict(PATH='/usr/bin:/bin',GIT_OPTIONAL_LOCKS='0',GIT_CONFIG_GLOBAL='/dev/null',GIT_CONFIG_NOSYSTEM='1',
                 GIT_ALLOW_PROTOCOL='none')).strip()


def inventory(src):
    return {str(p.relative_to(src)):(sha(p.read_bytes()),bool(p.stat().st_mode&0o111))
            for p in src.rglob('*') if '.git' not in p.relative_to(src).parts and p.is_file()}


def verify():
    assert git('rev-parse','HEAD','HEAD^{tree}').split()==[HEAD,TREE]
    manifest=F.parent/'SHA256SUMS'
    listed={}
    for entry in manifest.read_text().splitlines():
        digest,path=entry.split('  ')
        if path=='toolkit.tar':
            archive=sha((F.parent/path).read_bytes())
            assert digest==archive
            continue
        assert path.startswith('toolkit/') and '..' not in Path(path).parts
        assert path[8:] not in listed
        listed[path[8:]]=digest
    actual=inventory(F)
    assert listed=={k:v[0] for k,v in actual.items()}
    assert not any(p.is_symlink() for p in F.rglob('*'))
    dev=inventory(runner.SRC)
    return dict(commit=HEAD,tree=TREE,manifest_sha256=sha(manifest.read_bytes()),archive_sha256=archive,
       verified_files=len(actual),dev_files=len(dev),different=sorted(k for k in actual.keys()|dev.keys()
         if actual.get(k)!=dev.get(k)),native=listed['native-bin/conductor-install'],
       provider=listed['libexec/conductor-memory'],wrapper=listed['bin/conductor-install'],guide=listed['docs/blood-upgrade.md'])


def prepare(fx,src):
    assert src==F
    manifest=runner.prepare(fx,src)
    for rel in inventory(src):
        inp=src/rel
        dest=fx.kit/rel
        if not dest.exists() or sha(dest.read_bytes())!=sha(inp.read_bytes()):
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(inp,dest)
        dest.chmod(inp.stat().st_mode&0o777)
    assert inventory(fx.kit)==inventory(src)
    # The original QA driver recopies both docs, including the frozen read-only mode.
    for name in ("docs/blood-upgrade.md","docs/install.md"):
        (fx.kit/name).chmod(0o600)
    return manifest


if __name__=='__main__':
    proof=verify()
    name=sys.argv.pop(1)
    if name=='verify':
        print(json.dumps(proof,indent=2))
        sys.exit()
    runner.SRC=F
    runner.REV=HEAD
    release.Release.prepare=prepare
    if name=='runner':
        if sys.argv[1]=='blind':
            runner.observe()
        runner.package.main()
    else:
        assert name in ('profile_run','targeted','diagnostics','dispatch','unavailable','refresh','controls')
        runpy.run_path(str(HERE/(name+'.py')),run_name='__main__')
