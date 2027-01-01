"""Check package provenance and test dependencies before starting a service."""
import json,hashlib,subprocess,sys
from pathlib import Path
N=Path(__file__).resolve().parent
F=Path('/private/tmp/cb-r7.wSwMJIvz/retrieval-final')
C='f1ef88b976f70141c42441cac2664a782fdd2f93'
T='cd8a3b8fbbdb79ba4bc48eafcf741778f970720e'
P='05d5c1747abea9e231cb6e8208141233df936e0e'
B='7d1e583e4f9678b7698a35d60ad33ff5850cad6bf92cfdfd07f5db987071faa3'
S='1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9'
D='4e2e7e4702ef4ac9aa7059b4591a22b9235d37096d9388e8772f47c1c8d3b448'
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def git(path,*args):
    return subprocess.check_output(['/usr/bin/git','-C',path,*args],env=dict(PATH='/usr/bin:/bin',GIT_CONFIG_NOSYSTEM='1',GIT_OPTIONAL_LOCKS='0',GIT_NO_REPLACE_OBJECTS='1')).decode().strip()
def inventory(root):
    return {str(f.relative_to(root)):(sha(f),bool(f.stat().st_mode&0o111)) for f in root.rglob('*') if '.git' not in f.parts and f.is_file()}
def verify(r):
    assert __debug__ and r.resolve()==r and r.parent.parent==Path('/private/tmp') and r.parent.name.startswith('qa-r7-') and not r.parent.stat().st_mode&0o077
    assert not any(f.is_symlink() for f in r.rglob('*'))
    paths={r/'native-bin/conductor-install':B,r/'libexec/conductor-memory':B,r/'bin/conductor-install':S,r/'docs/blood-upgrade.md':D,Path('blood/upgrade/evidence/retrieval/final.patch'):'71418c28b032eb3ec44a1634248e4646f9ab20fc2291f3bc92a9cdcf34b59389'}
    for line in (N/'deps.txt').read_text().splitlines():
        digest,p=line.split(maxsplit=1)
        paths[Path(p)]=digest
    for path,expected in paths.items():assert sha(path)==expected,path
    for repo in (F,r,Path('.')):
        assert git(repo,'log','-1','--format=%H %T %P',C if repo==Path('.') else 'HEAD').split()==[C,T,P]
    ancestors=git(Path('.'),'rev-list',C).splitlines()
    assert not any(x.startswith(('a84df670','f58a969e','0d8d0c55')) for x in ancestors)
    m=json.loads((r/'blood-release.json').read_bytes())
    assert [m[k] for k in ('commit','tree','executable_sha256','shim_sha256','guide_sha256')]==[C,T,B,S,D]
    inv=inventory(r)
    assert inv==inventory(F)
    changed=[]
    for line in git(r,'ls-tree','-r','HEAD').splitlines():
        _,_,oid,name=line.split(maxsplit=3)
        data=(r/name).read_bytes()
        if hashlib.sha1(f'blob {len(data)}\0'.encode()+data).hexdigest()!=oid:
            changed.append(name)
    return dict(commit=C,tree=T,parent=P,files=len(inv),pins={str(k):v for k,v in paths.items()},packaging_deltas=changed)
if __name__=='__main__':print(json.dumps(verify(Path(sys.argv[1])),indent=2))
