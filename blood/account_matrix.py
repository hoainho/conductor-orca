"""Counterfactual for the v9 runpy mock. Only the copied test fixture changes."""
import concurrent.futures
from collections import Counter
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import sys
import tempfile

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from regression import ROOT, RUN, OMIT
from service_results import parsed

def shard(side, source, i, count, out):
    with tempfile.TemporaryDirectory(dir='/private/tmp',prefix='cb') as name:
        base=Path(name)
        repo=base/'repo'
        for folder in ('home','tmp','bin'):
            (base/folder).mkdir()
        (base/'bin/python3').symlink_to(sys.executable)
        env=dict(HOME=str(base/'home'),TMPDIR=str(base/'tmp'),PATH=f'{base}/bin:/usr/bin:/bin:/usr/sbin:/sbin',
                 PYTHONDONTWRITEBYTECODE='1',PYTHONNOUSERSITE='1',GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL='/dev/null',
                 GIT_ALLOW_PROTOCOL='file',LC_ALL='C',PYTHONUTF8='1')
        subprocess.run(['git','clone','-q','--no-local','--single-branch',ROOT,repo],check=True,env=env)
        if source!=ROOT:
            for d in ('conductor_orca','bin','native-bin'):
                shutil.copytree(source/d,repo/d,dirs_exist_ok=True)
        fixture=repo/'tests/route_cli_fixture.py'
        if side=='v9-uid':
            line='    pwd.getpwuid = lambda _: SimpleNamespace(pw_dir=home)'
            text=fixture.read_text()
            assert text.count(line)==1
            fixture.write_text(text.replace(line, '    if command != "model-route":\n    '+line))
        profile=f'''(version 1)(allow default)
            (deny file-read* (subpath "/Users"))
            (deny file-write*)
            (allow file-write* (subpath "{base}") (literal "/dev/null") (literal "/dev/tty"))
            (deny network-outbound)
            (allow network-outbound (remote ip "localhost:*") (remote unix-socket))
            (deny network-outbound (remote ip "localhost:4318") (remote ip "localhost:6006")
                 (remote ip "localhost:3101") (remote ip "localhost:31400"))
            (deny process-exec (subpath "/Applications/Orca.app"))'''
        log=out/f'{side}-{i}.log'
        with log.open('wb') as handle:
            run=subprocess.run(['/usr/bin/sandbox-exec','-p',profile,sys.executable,'-B','-s','-c',RUN,
                              str(i),str(count),r'^tests\.test_(dispatch|quota_cli)\.',*OMIT],
                              cwd=repo,env=env,stdin=subprocess.DEVNULL,stdout=handle,stderr=subprocess.STDOUT)
        assert run.returncode in (0,1)
        return log

def summarize(paths):
    results,diags=parsed(paths)
    shown=set()
    for file in paths:
        for block in re.split(r'^={50,}\n',file.read_text(),flags=re.M)[1:]:
            match=re.search(r'^(?:FAIL|ERROR): .*?\((tests\.[^)]+)\)',block)
            if match and re.search(r'Operation not permitted: [^\n]*?route-decisions[.]jsonl',block):
                shown.add(match[1])
    return results,shown,sum(row['account_denials'] for row in diags)

def main(kit,out):
    os.umask(0o077)
    assert ROOT in out.resolve().parents and '.scratch' in out.resolve().parts and not out.is_symlink()
    assert Path(pwd.getpwuid(os.getuid()).pw_dir).is_relative_to('/Users')
    out.mkdir(exist_ok=False)
    frozen=json.loads((HERE/'services/release.json').read_text())
    controlled=json.loads((HERE/'services/account.json').read_text())
    assert not controlled['differences']
    target=set(frozen['differences'])
    assert len(target)==336
    def stages(side):
        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            files=list(pool.map(lambda i:shard(side,kit if side=='release' else ROOT,i,5,out),range(5)))
        return summarize(files)
    uid,a,na=stages('v9-uid')
    release,b,nb=stages('release')
    assert set(uid)==set(release) and target<=set(uid)
    rows={name:dict(v9=frozen['v9']['nonpassing'].get(name,'ok'),v9_uid=uid[name],release=release[name],
                    fixture_account=controlled['candidate']['nonpassing'].get(name,'ok'),
                    v9_printed_denial=name in a,release_printed_denial=name in b) for name in sorted(uid)}
    print(json.dumps(dict(selected=len(rows),original_differences=len(target),
        original_modules=Counter(k.split('.')[1] for k in target),denial_mentions=[na,nb],
        direct_denials=[len(target&a),len(target&b)],secondary_only=sorted(target-b),
        reproduced=sum(uid[n]==release[n]==frozen['differences'][n][1] for n in target),
        residual=[n for n in rows if uid[n]!=release[n]],rows=rows),indent=2))
if __name__=='__main__':main(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve())
