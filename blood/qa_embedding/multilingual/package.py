"""Repeat the prior 41 black-box checks for an explicitly pinned, private release."""
import argparse
import json
from pathlib import Path
import shutil
import sys

HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parent)]
import release
from isolated import sha
from backlog import run as backlog
from recovery import publication
from revisions import run as revisions
from server import queue_tests

BUILD='cb97470a23d9bc0f6927509d29fc668c9eb30e9f5926780ffff7e81cbb4d4fee'
DOC='d1dd9ca4b04f73058b0592ef0091853ff9cdf1d19439b3f70a9512d1d94a020e'


def pin(src,digest,doc,wrapper):
    src=src.resolve(strict=True)
    release.PINS={k:v for k,v in release.PINS.items() if k.is_relative_to(release.BASE)}
    release.PINS.update({src/'native-bin/conductor-install':digest,src/'libexec/conductor-memory':digest,
                         src/'bin/conductor-install':wrapper,src/'docs/blood-upgrade.md':doc})
    release.SRC,release.BINARY,release.WRAPPER=src,digest,wrapper


def main():
    p=argparse.ArgumentParser()
    p.add_argument('suite',choices=['queue','backlog','recovery','revisions','models','native','blind'])
    p.add_argument('--release',type=Path,default=Path('/private/tmp/cb-upgrade-check-b6l4u753/release'))
    p.add_argument('--sha',default=BUILD)
    p.add_argument('--docs-sha',default=DOC)
    p.add_argument('--wrapper-sha',default=release.WRAPPER)
    args=p.parse_args()
    pin(args.release,args.sha,args.docs_sha,args.wrapper_sha)
    tests={'queue':queue_tests,'backlog':backlog,'recovery':publication,'revisions':revisions}
    if args.suite in ('native','blind'):
        from identity import run
        tests[args.suite]=lambda fx,pkg: run(fx,pkg,blind=args.suite=='blind')
    if args.suite=='models':
        from models import run
        tests['models']=run
    with release.release() as (fx,pkg):
        for name in ('docs/blood-upgrade.md','docs/install.md'):
            shutil.copy2(release.SRC/name,fx.kit/name)
        assert sha((fx.kit/'docs/blood-upgrade.md').read_bytes())==args.docs_sha
        data=tests[args.suite](fx,pkg)
        data['verified_sha256']={str(k.relative_to(release.BASE if k.is_relative_to(release.BASE)
                                 else release.SRC)):v for k,v in release.PINS.items()}
    assert not fx.root.exists()
    print(json.dumps(data,indent=2,ensure_ascii=False))
    if args.suite in ('native','blind') and not data['passed']:
        sys.exit(1)


if __name__=='__main__':
    main()
