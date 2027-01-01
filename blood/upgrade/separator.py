"""Darwin. Run on disposable real Python pins with a loopback fixture only."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from recovery import Recovery, fingerprint, responder, row


def terminal(t, op, expect):
    # Only stderr is a terminal. Stdout must remain the same machine response.
    master, slave = os.openpty()
    try:
        profile = '''(version 1)(allow default)(deny network*)(deny file-read* (subpath "/Users"))
            (deny process-exec (subpath "/Applications/Orca.app") (regex #"[Pp]ython"))
            (deny file-write*)(allow file-write* (literal "/dev/null"))'''
        if op == 'install':
            profile += f'(allow file-write* (subpath "{t.tmp}"))'
        r = subprocess.run(['/usr/bin/sandbox-exec', '-p', profile, t.cmd, op,
                            '--target', t.project, *t.undo], cwd=t.tmp, env=t.env, timeout=15,
                           stdout=subprocess.PIPE, stderr=slave)
        os.set_blocking(master, False)
        try:
            warning = os.read(master, 4096)
        except BlockingIOError:
            warning = b''
    finally:
        os.close(slave)
        os.close(master)
    assert r.returncode == 0, (r.stdout, warning)
    if expect:
        assert all(x in warning for x in (b'844e5a04', b'LF', b'backup', b'append')), warning
    else:
        assert not warning, warning
    return r.stdout.decode()


def check(t, pin, case, baseline):
    t.setup_project(pin, case, rules=False)
    ledger = t.ledger
    if case == 'empty':
        ledger.write_bytes(b'')
    elif case == 'missing':
        ledger.write_bytes(ledger.read_bytes().rstrip(b'\n'))
    elif case == 'large':
        with ledger.open('ab') as f:
            f.seek(1 << 30)
            f.write(b'X')
    old = ledger.stat()
    before = None if case == 'large' else fingerprint(ledger)
    expect = not baseline and pin == t.pins[0] and case in ('missing', 'large')
    plan = t.action('plan', *t.undo, raw=True)
    assert json.loads(plan)['verdict'] == 'planned' and terminal(t, 'plan', expect) == plan
    assert json.loads(terminal(t, 'install', expect))['verdict'] == 'rolled_back'
    retry = t.action('install', *t.undo, raw=True)
    assert json.loads(retry)['verdict'] == 'unchanged' and terminal(t, 'install', expect) == retry
    after = ledger.stat()
    for key in ('st_size', 'st_mode', 'st_ino', 'st_mtime_ns', 'st_blocks'):
        assert getattr(old, key) == getattr(after, key)
    if case == 'large':
        with ledger.open('rb') as f:
            f.seek(-1, os.SEEK_END)
            assert f.read(1) == b'X'
    else:
        assert before == fingerprint(ledger)
        t.call(pin/'bin/conductor-install', 'verify', '--target', t.project, native=False, offline=True)
        prefix = ledger.read_bytes()
        t.call(t.mark/'bin/ledger-append', '-', data=json.dumps(row(21)), native=False, offline=True)
        written = ledger.read_bytes()
        assert written.startswith(prefix)
        if case == 'missing' and pin == t.pins[0]:
            assert b'}{' in written and len(written.splitlines()) == 1
            try:
                json.loads(written)
            except json.JSONDecodeError as error:
                assert error.msg == 'Extra data'
            else:
                raise AssertionError('historical writer unexpectedly separated rows')
        else:
            items = [json.loads(line)['item'] for line in written.splitlines()]
            assert items == ([21] if case == 'empty' else [8, 21])
    print(pin.name, case, 'warning', expect, 'passed', flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    with responder() as port, tempfile.TemporaryDirectory(dir='/private/tmp', prefix='cb-separator-') as tmp:
        test = Recovery(Path(tmp), Path(sys.argv[1]).resolve(), port)
        for old in test.pins:
            for name in ('missing', 'newline', 'empty', 'large'):
                check(test, old, name, '--baseline' in sys.argv)
