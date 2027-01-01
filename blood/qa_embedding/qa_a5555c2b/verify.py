"""Compare source files directly against the named repository commit, separately from package HEAD."""
from pathlib import Path
import subprocess as sp
import hashlib
import json
HERE=Path(__file__).resolve().parent
R=Path('/private/tmp/cb-r6.zks2lA1F/verified-toolkit')
C='f58a969eed66b2eb1bf3eaeb0593877a49ee8922'


def git(root,*args):
    return sp.check_output(['/usr/bin/git','-C',root,*args],text=True,
        env=dict(PATH='/usr/bin:/bin',GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL='/dev/null',
                 GIT_OPTIONAL_LOCKS='0',GIT_ALLOW_PROTOCOL='none',GIT_NO_REPLACE_OBJECTS='1')).strip()


def verify():
    assert __debug__
    for path in (HERE/'pins.txt',HERE.parent/'qa_1150cf24/pins.txt'):
        for row in path.read_text().splitlines():
            digest,item=row.split('  ',1)
            assert hashlib.sha256(Path(item).read_bytes()).hexdigest()==digest,item
    commit=git(R,'rev-parse','HEAD')
    assert commit=='038ede67bcfeb9f8116606582adb56f388822255'
    assert not any(p.is_symlink() for p in R.rglob('*'))
    source={}
    for row in git('.', 'ls-tree','-r',C).splitlines():
        meta,name=row.split('\t')
        source[name]=meta.split()[2]
    staged={}
    for p in R.rglob('*'):
        if p.is_file() and '.git' not in p.relative_to(R).parts:
            data=p.read_bytes()
            staged[str(p.relative_to(R))]=hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()
    diff=sorted(k for k in source if staged.get(k)!=source[k])
    blood=[k for k in source if k.startswith("blood/")]
    changed=[k for k in diff if k in blood]
    extras=sorted(k for k in staged.keys()-source.keys() if k.startswith("blood/"))
    assert not any(k.endswith('/install_rank.blood') for k in changed)
    assert staged['blood/standalone/install_rank.blood']==source['blood/standalone/install_rank.blood']
    return dict(commit=commit,source=C,source_tree=git('.','rev-parse',C+'^{tree}'),
        source_files=len(source),matched=len(source)-len(diff),omitted=len(source.keys()-staged.keys()),
        changed=sum(k in staged for k in diff),blood_files=len(blood),blood_differences=changed,
        ranking_file_matches=True,blood_extras=extras,
        package_files=len(staged),extras=len(staged.keys()-source.keys()))


if __name__=='__main__':
    print(json.dumps(verify(),indent=2))
