"""Isolated storage interface test. This does not replace the active hook."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).parent.resolve()))
from standalone_cases import Standalone, ROOT, snapshot
sys.path.insert(0, str(ROOT / 'hooks/claude-code'))
import flag_writer as oracle


def build(work, base, module="guard", function="flag_test"):
    runner = Standalone(work, base)
    with tempfile.TemporaryDirectory(dir=work) as d:
        folder = Path(d)
        for f in (work / 'src').iterdir():
            if f.name == 'lib':
                shutil.copytree(f, folder/'lib')
            elif f.suffix in ('.blood', '.h', '.c'):
                shutil.copy2(f, folder/f.name)
        for f in (ROOT/'blood'/module).glob('*.blood'):
            shutil.copy2(f, folder/f.name)
        src = folder/'main.blood'
        assert '=> report(args),' in src.read_text()
        src.write_text(src.read_text().replace('=> report(args),', f'=> {function}(args),'))
        dest = runner.bin/'report-check'
        dest.unlink()
        env = dict(HOME=str(work/'home'), TMPDIR=str(work/'tmp'), BLOOD_OFFLINE="1",
                   CLANG_MODULE_CACHE_PATH=str(work/'clang'), PATH="/usr/bin:/bin:/usr/sbin:/sbin")
        subprocess.run([work/'compiler/blood', 'build', 'conductor.main', '--release', '--offline',
                        '-o', dest], env=env, cwd=d, check=True, stdout=sys.stderr)
    return runner


def run(work):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir='/private/tmp') as d:
        base = Path(d)
        home = base/'case'
        runner = build(work, base)
        root = home/'.conductor'
        dest = root/'hook-flags.jsonl'
        state = root/'hook-flags.jsonl.seen.json'
        sentinel = home/'sentinel'
        results = {}
        for variant in ('v9', 'blood'):
            if home.exists():
                shutil.rmtree(home)
            home.mkdir()
            sentinel.write_text('untouched')
            env = dict(HOME=str(home), CONDUCTOR_TASK_ID='synth', CONDUCTOR_COMPANY='fixture',
                       CONDUCTOR_DISPATCH_ROLE='test')
            rows = {}
            def step(label, op='append', session='session', keys=(), refused=False, **fields):
                row = dict(ts='2026-01-02T03:04:05Z', **fields)
                if variant == 'v9':
                    try:
                        result = dict(append=lambda:oracle.append_flag(row,env=env),
                                      mark=lambda:oracle.mark_seen(session,keys,env=env),
                                      peek=lambda:oracle.peek_unseen(session,keys,env=env),
                                      scope=lambda:sorted(oracle.scope_warnings(session,env=env)))[op]()
                        code = 0
                    except OSError:
                        code, result = 2, None
                else:
                    job = dict(row=row, op=op, session=session, keys=keys)
                    p = runner(home, env, ['report-check',json.dumps(job)], write=True)
                    code = p.returncode
                    result = json.loads(p.stdout) if not code else None
                    assert code == (2 if refused else 0), (label,code,p.stderr)
                assert (code == 2) == refused and sentinel.read_text() == 'untouched', label
                rows[label] = code, result, snapshot(home)
                if variant == 'blood':
                    before = results['v9'][label]
                    assert before == rows[label], (label, before[:2], (code,result),
                        [(k, str(v)[:120],str(before[2].get(k))[:120]) for k,v in rows[label][2].items()
                         if before[2].get(k)!=v])
            step('metadata', command='Basic\tAAAA1111 token=synthetic', nested=4)
            dest.chmod(0o644)
            step('mode', command='😀'*350, company='custom')
            step('peek', 'peek', keys=['a','b'])
            step('mark', 'mark', keys=['file_out_of_scope|đ|abc','b','b'])
            step('repeat', 'peek', keys=['b','a'])
            step('scope', 'scope')
            step('evict', 'mark', keys=[str(i) for i in range(501)])
            step('scope history', 'scope')
            state.write_text('{')
            step('recover', 'mark', session='', keys=['recovered'])
            state.write_text(json.dumps({str(i):[str(i)] for i in range(50)}))
            step('sessions', 'mark', keys=['new'])
            state.unlink()
            state.symlink_to(sentinel)
            step('linked state','mark',refused=True)
            dest.unlink()
            dest.symlink_to(sentinel)
            step('linked file', refused=True)
            dest.unlink()
            os.link(sentinel, dest)
            step('hard link', refused=True)
            root.chmod(0o777)
            step('writable dir', refused=True)
            root.chmod(0o700)
            env['CONDUCTOR_HOOK_FLAGS'] = str(home/'forbidden')
            step('escape', refused=True)
            env.pop('CONDUCTOR_HOOK_FLAGS')
            shutil.rmtree(root)
            root.symlink_to(home)
            step('linked dir', refused=True)
            results[variant] = rows
            print(variant, len(rows), list(rows))

if __name__=='__main__':
    run(Path(sys.argv[1]))
