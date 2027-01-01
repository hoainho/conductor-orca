"""Fail closed on any different revision, file set, pinned dependency or archive."""
from pathlib import Path
import subprocess as sp
import hashlib
import json
import tarfile

HERE=Path(__file__).resolve().parent
F=Path('/private/tmp/cbuninstall.SgDvDvmf/frozen')
import sys
R=Path(sys.argv.pop(1)).resolve()
assert R.name=='toolkit' and R.parent.parent==Path('/private/tmp') and R.parent.name.startswith('qaint-') and R.parent.stat().st_mode&0o077==0
C='3098341a59d2b6a2170088ad27839026aba8deac'
TREE='2133add669a9f1e54aa43879b2722523a1aa98ec'
BASE='844e5a0427026e605097df9c1ef7f3b1f6049fee'


def git(*args):
    return sp.check_output(['/usr/bin/git','-C',R,*args],text=True,
        env=dict(PATH='/usr/bin:/bin',GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL='/dev/null',
                 GIT_OPTIONAL_LOCKS='0',GIT_ALLOW_PROTOCOL='none',GIT_NO_REPLACE_OBJECTS='1')).strip()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify():
    assert __debug__
    for path in (HERE/'pins.txt',):
        for row in path.read_text().splitlines():
            digest,item=row.split('  ',1)
            assert sha(R.parent/item if item.startswith('toolkit/') else Path(item))==digest,item
    assert git('rev-parse','HEAD','HEAD^{tree}').split()==[C,TREE]
    assert git('rev-parse','HEAD^')=='8e93b16ec3e8738db0c1bc6f26a0081738dfcb43'
    assert git('merge-base',BASE,C)==BASE
    release=json.loads((R/'blood-release.json').read_bytes())
    assert (release['commit'],release['tree'])==(C,TREE)
    for key,name in [('executable','native-bin/conductor-install'),('executable','libexec/conductor-memory'),
                     ('guide','docs/blood-upgrade.md'),('shim','bin/conductor-install')]:
        assert release[key+'_sha256']==sha(R/name)
    sums=(F/'SHA256SUMS').read_text().splitlines()
    listed={line[66:]:line[:64] for line in sums}
    assert len(listed)==len(sums)==312 and listed.pop('toolkit.tar')==sha(F/'toolkit.tar')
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
