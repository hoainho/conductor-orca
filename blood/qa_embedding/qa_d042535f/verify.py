"""Check package provenance and test dependencies before starting a service."""
import json,hashlib,subprocess,sys
from pathlib import Path
N=Path(__file__).resolve().parent
F=Path('/private/tmp/cb-coverage.3aAFBSrS/dev/.scratch/candidate-6htduuy0/toolkit')
C='b65a84b6194709c9771eb642bd8bbd6e2e0e8eda'
T='4e85acb88a2d6c48f94b90613403f463f83bb940'
P='9139041cdc654cbec38e391e98aa972fa24ebb94'
B='d042535f63043a3c6e999d803ef799c171eae8892bfde8b13c3caa37da01a5c7'
S='1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9'
D='cdb0c4c66d1ec8016ef45c5fa9106c25994c94385b70d545dece32f4b301758e'
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def git(path,*args):
    return subprocess.check_output(['/usr/bin/git','-C',path,*args],env=dict(PATH='/usr/bin:/bin',GIT_CONFIG_NOSYSTEM='1',GIT_OPTIONAL_LOCKS='0',GIT_NO_REPLACE_OBJECTS='1')).decode().strip()
def inventory(root):
    return {str(f.relative_to(root)):(sha(f),bool(f.stat().st_mode&0o111)) for f in root.rglob('*') if '.git' not in f.parts and f.is_file()}
def verify(r):
    assert __debug__ and r.resolve()==r and r.parent.parent==Path('/private/tmp') and r.parent.name.startswith('qa-r7-') and not r.parent.stat().st_mode&0o077
    assert not any(f.is_symlink() for f in r.rglob('*'))
    paths={r/'native-bin/conductor-install':B,r/'libexec/conductor-memory':B,r/'bin/conductor-install':S,r/'docs/blood-upgrade.md':D}
    for line in (N/'deps.txt').read_text().splitlines():
        digest,p=line.split(maxsplit=1)
        paths[Path(p)]=digest
    for path,expected in paths.items():assert sha(path)==expected,path
    for repo in (F,r):
        assert git(repo,'log','-1','--format=%H %T %P',C if repo==Path('.') else 'HEAD').split()==[C,T,P]
    assert git(r,'rev-parse','HEAD~4')=='9d712b80add528def0fa15ec51761e6c4a6ab5fb'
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
    return dict(history=git(r,"log","-5","--format=%H %P %s").splitlines(),commit=C,tree=T,parent=P,files=len(inv),pins={str(k):v for k,v in paths.items()},packaging_deltas=changed)
if __name__=='__main__':print(json.dumps(verify(Path(sys.argv[1])),indent=2))
