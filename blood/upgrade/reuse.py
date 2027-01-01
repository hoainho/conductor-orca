"""Darwin lifecycle regression. Run with two private copies of the same Blood kit."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from recovery import Recovery, fingerprint, responder, row, tree


def reject_note(t, writer):
    before = tree(t.mark)
    policy = '(version 1)(allow default)(deny network*)(deny file-read* (subpath "/Users"))(deny file-write*)'
    result = subprocess.run(['/usr/bin/sandbox-exec', '-p', policy, writer, '-'],
                            input=json.dumps(dict(row(83), event_type='note')), text=True,
                            capture_output=True, cwd=t.tmp, env=t.env, timeout=15)
    assert result.returncode == 2 and 'invalid ledger record' in result.stderr, result.stderr
    assert tree(t.mark) == before


def cycle(t, first, second, pin, rules, rollback, empty=False):
    main = pin == t.pins[0]
    label = f'{pin.name} rules={rules} rollback={rollback} empty={empty}'
    t.cmd = first/'bin/conductor-install'
    t.project = p = t.tmp/label
    t.mark = m = p/'.conductor-orca'
    ledger = m/'state/orca-ledger.jsonl'
    writer = m/'bin/ledger-append'
    origin = m/'.blood-main-origin'
    other = next(x for x in t.pins if x != pin)

    def flags(root):
        fx = root/'tests/fixtures'
        return ['--policy-dir', fx/'policy', '--omp-config', fx/'omp.yml'] + (['--with-omp-rules'] if rules else [])

    def legacy(root, op):
        t.call(root/'bin/conductor-install', op, '--target', p,
               *(flags(root) if op == 'install' else []), native=False, offline=True)

    def refused():
        before = tree(m)
        for op in ['plan', 'install']:
            assert t.action(op, *flags(pin), online=True, code=2)['verdict'] == 'refused'
            assert tree(m) == before

    t.git('init', '-q', p)
    legacy(pin, 'install')
    records = [dict(event_type='note'), dict(dispatch=''), dict(run_id='legacy-id')] if main else [{}]
    if empty:
        records = []
    for i, fields in enumerate(records):
        t.call(writer, '-', native=False, offline=True, data=json.dumps(dict(row(i+20), **fields)))
    legacy(pin, 'verify')
    assert t.action('install', '--upgrade-from', pin, online=True)['memory']['embedded'] == len(records)
    user = m/'independent'
    user.write_text('retain')
    if not empty:
        t.append(row(40))
        assert t.action('install', online=True)['memory']['embedded'] == len(records)+1
    else:
        (m/'state').mkdir(exist_ok=True)
    log = m/'state/judge.log'
    log.write_bytes(b'x' * 1048577)
    log.chmod(0o640)
    if rollback and not empty:
        with ledger.open('ab') as f:
            f.write(b' ' * 1048577)
    saved = tree(m/'state'), fingerprint(user)
    if main and rules:
        origin.write_bytes(b'unrelated marker')
        before = tree(m)
        assert t.action('uninstall', code=2)['verdict'] == 'refused'
        assert t.action('install', '--rollback-to', pin, code=2)['verdict'] == 'refused'
        assert tree(m) == before
        origin.unlink()
    if rollback:
        undo = ['--rollback-to', pin]
        assert t.action('plan', *undo)['verdict'] == 'planned'
        if rules:
            deny = '(deny file-write-create (regex #"/[.]blood-rollback-"))'
            assert t.action('install', *undo, deny=deny, code=5)['verdict'] == 'interrupted'
            assert (m/'.blood-v1').is_dir()
            assert t.action('plan', *undo)['verdict'] == 'planned'
        r = t.action('install', *undo)
        archived = Path(r['backup'])
        assert r['verdict'] == 'rolled_back' and archived.is_dir() and not (m/'.blood-v1').exists()
        before = tree(m)
        assert t.action('install', *undo)['verdict'] == 'unchanged' and before == tree(m)
        legacy(pin, 'verify')
        legacy(pin, 'uninstall')
    else:
        if rules:
            deny = '(deny file-write-create (regex #"/[.]blood-retired-"))'
            assert 'retry uninstall' in t.action('uninstall', deny=deny, code=2)['error']
            assert (m/'.blood-removing').is_dir()
        assert t.action('uninstall')['verdict'] == 'uninstalled'
        archived, = m.glob('.blood-retired-*')
    assert t.action('uninstall')['verdict'] == 'not_installed'
    assert (tree(m/'state'), fingerprint(user)) == saved
    assert origin.exists() == main
    backup = tree(archived)
    t.cmd = second/'bin/conductor-install'
    receipt = (m/'.blood-sources').read_bytes()
    if main and not empty:
        intact = ledger.read_bytes()
        ledger.write_bytes(b'\n'.join(intact.splitlines()[1:]) + b'\n')
        refused()
        ledger.write_bytes(intact)
        valid = origin.read_bytes()
        origin.write_bytes(valid + b'bad')
        refused()
        origin.write_bytes(valid)
        origin.chmod(0o644)
        refused()
        origin.chmod(0o600)
        assert ledger.read_bytes() == intact
    args = flags(pin)
    assert t.action('plan', *args, online=True)['verdict'] == 'planned'
    if main and not rules and not rollback:
        t.action('install', *args, online=True, code=5, deny=f'(deny file-write-create (subpath "{m}/bin"))')
        assert t.action('uninstall')['verdict'] == 'uninstalled'
    count = len(records) + int(not empty)
    assert t.action('install', *args, online=True)['memory']['embedded'] == count
    assert t.action('verify', online=True)['verdict'] == 'pass'
    if main:
        service = m/'.blood-index/service'
        original = service.read_bytes()
        service.write_text(json.dumps(dict(json.loads(original), workspace='a'*64)))
        reject_note(t, writer)
        service.write_bytes(original)
        origin.rename(m/'saved-origin')
        reject_note(t, writer)
        (m/'saved-origin').rename(origin)
        t.append(dict(row(41), event_type='note', run_id='new-id'))
        assert t.action('install', online=True)['memory']['embedded'] == count+1
        count += 1
        assert t.action('verify', online=True)['verdict'] == 'pass'
        if not empty:
            stamp = hashlib.sha256(receipt).hexdigest()
            witness = m/'.blood-index'/('.covered-'+stamp)
            assert receipt != (m/'.blood-sources').read_bytes()
            witness.rename(m/'saved-witness')
            reject_note(t, writer)
            (m/'saved-witness').rename(witness)
        t.saved_origin = origin.read_bytes()
    else:
        reject_note(t, writer)
        origin.write_bytes(t.saved_origin)
        reject_note(t, writer)
        origin.unlink()
    current = tree(m/'state')
    assert t.action('uninstall')['verdict'] == 'uninstalled'
    legacy(other, 'install')
    legacy(other, 'verify')
    assert t.action('install', '--upgrade-from', other, online=True)['memory']['embedded'] == count
    assert t.action('verify', online=True)['verdict'] == 'pass'
    if main:
        reject_note(t, writer)  # The new active v9 migration stays strict.
    assert tree(archived) == backup and tree(m/'state') == current and fingerprint(user) == saved[1]
    print(label, 'passed', flush=True)


def interrupted_main(t, faults, before_write):
    main, other = t.pins
    t.project = p = t.tmp / ('before write' if before_write else 'before confirmation')
    t.mark = mark = p / '.conductor-orca'
    t.old_install(main, p)
    writer = mark / 'bin/ledger-append'
    ledger = mark / 'state/orca-ledger.jsonl'

    def note(i):
        return dict(row(i), event_type='note', run_id='shared', dispatch='')

    def append(i):
        t.call(writer, '-', native=False, offline=True, data=json.dumps(note(i)))

    def old(op):
        return t.call(main / 'bin/conductor-install', op, '--target', p, native=False, offline=True)

    append(83)
    initial = tree(mark / 'bin'), tree(mark / 'state')
    receipt = mark / '.blood-sources'
    index = mark / '.blood-index'
    pending = index / '.initial-main'
    t.action('install', '--upgrade-from', main, online=True, code=2,
             deny=f'(deny file-write-create (literal "{receipt}"))')
    assert pending.exists() and not receipt.exists() and not (mark / '.blood-v1').exists()
    assert (tree(mark / 'bin'), tree(mark / 'state')) == initial
    saved = pending.read_bytes()
    pending.write_bytes(saved + b'bad')
    damaged = tree(mark)
    for op in ('plan', 'install'):
        assert t.action(op, '--upgrade-from', main, online=True, code=2)['verdict'] == 'refused'
        assert tree(mark) == damaged
    pending.write_bytes(saved)
    faults.add('write' if before_write else 'confirmation')
    try:
        t.action('install', '--upgrade-from', main, online=True, code=3)
    finally:
        faults.clear()
    assert not pending.exists()
    assert receipt.read_bytes().endswith(b'\n') and len(receipt.read_bytes().split(b'\n')) == 4
    assert not list(index.glob('.covered-*'))
    assert len(list(index.glob('?' * 64))) == int(not before_write)
    assert t.action('install', '--rollback-to', main)['verdict'] == 'rolled_back'
    assert (tree(mark / 'bin'), tree(mark / 'state')) == initial
    assert old('verify')['verdict'] == 'pass'
    append(84)
    kept = tree(mark / 'state')
    assert old('uninstall')['verdict'] == 'uninstalled'
    origin = mark / '.blood-main-origin'
    valid = origin.read_bytes()
    fx = main / 'tests/fixtures'
    flags = ['--policy-dir', fx / 'policy', '--omp-config', fx / 'omp.yml']
    origin.write_bytes(valid + b'bad')
    before = tree(mark)
    assert t.action('install', *flags, online=True, code=2)['verdict'] == 'refused'
    assert before == tree(mark)
    origin.write_bytes(valid)
    if before_write:
        t.old_install(other, p)
        flags = ['--upgrade-from', other]
    assert t.action('plan', *flags, online=True)['verdict'] == 'planned'
    assert t.action('install', *flags, online=True)['memory']['embedded'] == 2
    assert tree(mark / 'state') == kept
    if before_write:
        reject_note(t, writer)
    else:
        prior = ledger.read_bytes()
        t.append(note(85))
        assert ledger.read_bytes().startswith(prior)
        assert t.action('install', online=True)['memory']['embedded'] == 3
    assert t.action('verify', online=True)['verdict'] == 'pass'
    print(p.name, 'main rollback and reuse passed', flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    a, b = [Path(x).resolve() for x in sys.argv[1:]]
    assert a != b and __debug__
    faults = set()
    with responder(faults) as port, tempfile.TemporaryDirectory(dir='/private/tmp', prefix='cb-reuse-') as temp:
        trial = Recovery(Path(temp), a, port)
        for early in (True, False):
            interrupted_main(trial, faults, early)
        for old in trial.pins:
            for with_rules in (False, True):
                for undo_first in (False, True):
                    cycle(trial, a, b, old, with_rules, undo_first)
        cycle(trial, a, b, trial.pins[0], False, False, empty=True)
