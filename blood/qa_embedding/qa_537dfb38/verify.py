"""Fail closed on any different revision, file set, pinned dependency or archive."""
from pathlib import Path
import subprocess as sp
import hashlib
import json
import tarfile

HERE=Path(__file__).resolve().parent
F=Path('/private/tmp/cb-life.71inifey/provisional')
import sys
R=Path(sys.argv.pop(1)).resolve()
assert R.name=='toolkit' and R.parent.parent==Path('/private/tmp') and R.parent.name.startswith('qaint-') and R.parent.stat().st_mode&0o077==0
C='fa0b47c95d6cb85a267ed6137ff1ee6fb4d2215a'
TREE='1c86951d18da0ec3a73aa903160f57d75dcfdce1'
BASE='844e5a0427026e605097df9c1ef7f3b1f6049fee'


def git(*args):
    return sp.check_output(['/usr/bin/git','-C',R,*args],text=True,
        env=dict(PATH='/usr/bin:/bin',GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL='/dev/null',
                 GIT_OPTIONAL_LOCKS='0',GIT_ALLOW_PROTOCOL='none',GIT_NO_REPLACE_OBJECTS='1')).strip()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify():
    assert __debug__
    for path in (HERE/'archive-pins.txt',):
        for row in path.read_text().splitlines():
            digest,item=row.split('  ',1)
            assert sha(R.parent/item if item.startswith('toolkit/') else Path(item))==digest,item
    assert git('rev-parse','HEAD','HEAD^{tree}').split()==[C,TREE]
    assert git('rev-parse','HEAD^')=='04a1533ac26f512947a8756982cf908f1eb1de95'
    assert git('merge-base',BASE,C)==BASE
    for ancestor,commits,paths in [(BASE,43,197),('32cf07a131a00e4d087d0f2dce284fbbb2ef9821',12,24)]:
        assert git('merge-base',ancestor,C)==ancestor
        assert int(git('rev-list','--count',ancestor+'..HEAD'))==commits
        assert len(git('diff','--name-only',ancestor,C).splitlines())==paths
    release=json.loads((R/'blood-release.json').read_bytes())
    assert (release['commit'],release['tree'])==(C,TREE)
    for key,name in [('executable','native-bin/conductor-install'),('executable','libexec/conductor-memory'),
                     ('guide','docs/blood-upgrade.md'),('shim','bin/conductor-install')]:
        assert release[key+'_sha256']==sha(R/name)
    sums=(F/'SHA256SUMS').read_text().splitlines()
    listed={line[66:]:line[:64] for line in sums}
    assert len(listed)==len(sums)==326 and listed.pop('toolkit.tar')==sha(F/'toolkit.tar')
    assert not any(p.is_symlink() for p in R.rglob('*'))
    actual={str(p.relative_to(R.parent)):sha(p) for p in R.rglob('*') if p.is_file() and '.git' not in p.relative_to(R).parts}
    assert actual==listed
    archived={}
    with tarfile.open(F/'toolkit.tar') as tf:
        for member in tf:
            if member.isdir() or member.name.startswith('toolkit/.git/'):
                continue
            assert member.name in listed and member.name not in archived and (member.isfile() or member.islnk())
            archived[member.name]=hashlib.sha256(tf.extractfile(member).read()).hexdigest()
    assert archived==listed
    return dict(commit=C,tree=TREE,parent=git('rev-parse','HEAD^'),base_ancestor=BASE,
         commits_since_base=int(git('rev-list','--count',BASE+'..HEAD')),manifest_entries=len(sums),
         files_checked=len(listed),archive_payload=len(archived),release=release)


if __name__=='__main__':
    report=verify()
    report['fsck']=git('fsck','--full','--no-dangling') or 'passed'
    print(json.dumps(report,indent=2))
