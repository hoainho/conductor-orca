"""Synthetic project histories against instance.sh and the corresponding package.

python3 -IB blood/upgrade/ledger_membership.py INSTANCE KIT FIXTURE_PREFIX/pg
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from controls import proof
from note_cases import reject
from outage import until
from run import Trial, row, snapshot

RESULT = ['result', '--profile', 'fixture', '--dispatch', 'ctx_old', '--outcome', 'accepted',
          '--evidence', 'test:green']
# Keep exact boundary measurements independent of background activity. The
# positive verdict tests below use the real detached refresh and SQL proofs.
NO_REFRESH = '(deny process-exec (regex #"/libexec/conductor-memory$"))'


def historical_result():
    # The historical writer copied the launch fields but omitted worktree_path.
    return dict(row(), run_id='22222222-0000-4000-8000-222222222222',
                event_type='verdict', dispatch_event='result', outcome='accepted',
                result_evidence='test:green', run_status='succeeded', dispatch_status='completed',
                completed_at='2026-12-29T12:00:00Z', dispatched_at=None)


def identity(path):
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_mode, st.st_uid, path.read_bytes()


class Project:
    def __init__(self, t, pin, name):
        self.t, self.pin = t, pin
        self.p = t.tmp / (pin.name + ' ' + name)
        self.mark = self.p/'.conductor-orca'
        self.writer = self.mark/'bin/ledger-append'
        self.ledger = self.mark/'state/orca-ledger.jsonl'
        t.old_install(pin, self.p)
        t.git('-C', pin, 'update-index', '--force-write-index', '--refresh')

    def act(self, sub, *args, **kw):
        return self.t.call(self.t.cmd, sub, '--target', self.p, *args, readonly=sub=='plan', **kw)

    def old(self, value):
        self.t.call(self.writer, '-', native=False, offline=True, data=json.dumps(value))

    def upgrade(self):
        saved = identity(self.ledger)
        m = self.act('install', '--upgrade-from', self.pin)['memory']
        assert saved == identity(self.ledger)
        return m

    def rollback(self):
        saved = identity(self.ledger)
        assert self.act('install', '--rollback-to', self.pin, offline=True)['verdict']=='rolled_back'
        assert saved == identity(self.ledger)
        self.t.call(self.pin/'bin/conductor-install', 'verify', '--target', self.p, native=False, offline=True)

    def deny_result(self):
        profile = f'''(version 1)(allow default)(deny network*)(deny file-read* (subpath "/Users"))
        (deny process-exec (subpath "/Applications/Orca.app"))(deny file-write*)
        (allow file-write* (literal "/dev/null") (subpath "{self.t.tmp}"))'''
        before = snapshot(self.p), identity(self.ledger)
        result = subprocess.run(['/usr/bin/sandbox-exec', '-p', profile, self.writer, *RESULT],
                                cwd=self.t.tmp, env=self.t.env, text=True, capture_output=True, timeout=20)
        assert result.returncode == 2 and not result.stdout and 'launch' in result.stderr, result
        reject(self.t, self.writer, historical_result(), 'launch')
        assert (snapshot(self.p), identity(self.ledger)) == before

    def verdict(self):
        saved = self.ledger.read_bytes()
        result = self.t.call(self.writer, *RESULT)
        assert self.t.call(self.writer, *RESULT) == result
        assert self.ledger.read_bytes().startswith(saved)
        assert len(self.ledger.read_bytes().splitlines()) == len(saved.splitlines())+1
        assert until(lambda: self.act('plan', '--status', code=(0,1,2))['verdict']=='ready', 30)
        return result

    def evidence(self, instance, pg, eligible):
        m = self.act('plan', '--recall', 'accepted task')['memory']
        assert m['eligible'] == m['embedded'] == eligible and m['pending']==0, m
        assert proof(self.t, instance, self.p, pg)[:3] == [eligible, 0, eligible]
        hit = m['nearest']
        if not eligible:
            assert hit is None
            return
        ws = hashlib.sha256(os.fsencode(self.p)).hexdigest()
        events = [json.loads(line) for line in self.ledger.read_bytes().splitlines()]
        verdict, = [v for v in events if v.get('dispatch_event')=='result']
        canonical = json.dumps(verdict, sort_keys=True, separators=(',', ':')).encode()
        record = hashlib.sha256(canonical).hexdigest()
        summary = 'Task outcome. The review task was accepted. Final evaluation.'
        key = hashlib.sha256(f'orca-ledger.jsonl\n{record}\n{summary}'.encode()).hexdigest()
        assert hit['match']=='ledger_outcome' and hit['source']==f'session://conductor/{ws}/legacy/{key}', hit
        assert hit['summary']==summary
        return hit


def membership(t, pin, instance, pg):
    foreign = t.tmp/(pin.name + ' foreign')
    t.git('init', '-q', foreign)
    for historical in (False, True):
        a = Project(t, pin, f'outside {historical}')
        a.old(dict(row(), worktree_path=str(foreign)))
        if historical:
            a.old(historical_result())
        m = a.upgrade()
        assert m['reasons']['different_project']==1+historical
        a.deny_result()
        a.evidence(instance, pg, 0)
        a.rollback()

    local = Project(t, pin, 'local')
    local.old(dict(row(), worktree_path=str(local.p)))
    if pin == t.main:
        # This extension must neither replace the launch nor close the dispatch.
        local.old(dict(row(8), dispatch='ctx_old', event_type='note', outcome='failed', run_id='note-8'))
    assert local.upgrade()['eligible']==1+(pin==t.main)
    verdict = local.verdict()
    assert verdict['worktree_path']==str(local.p)
    local.evidence(instance, pg, 2+(pin==t.main))
    local.rollback()
    assert local.upgrade()['embedded']==2+(pin==t.main)
    local.evidence(instance, pg, 2+(pin==t.main))

    old = Project(t, pin, 'old')
    old.old(row())
    old.old(historical_result())
    assert old.upgrade()['eligible']==2
    before = identity(old.ledger)
    assert t.call(old.writer, *RESULT)['result_evidence']=='test:green'
    assert identity(old.ledger)==before
    old.evidence(instance, pg, 2)

    linked = Project(t, pin, 'linked')
    link = t.tmp/(pin.name + ' child')
    t.git('-C', linked.p, 'commit', '--allow-empty', '-qm', 'fixture')
    t.git('-C', linked.p, 'worktree', 'add', '-qd', link, 'HEAD')
    linked.old(dict(row(), worktree_path=str(link)))
    original = linked.ledger.read_bytes()
    linked.ledger.write_bytes(original * 2)
    m = linked.upgrade()
    assert m['eligible']==1 and m['reasons']['duplicates']==1
    t.git('-C', linked.p, 'worktree', 'remove', link)
    t.git('init', '-q', link)
    # Only this exact launch was confirmed. A changed row at the same former
    # location cannot authorize a result, even with the same dispatch ID.
    altered = dict(json.loads(original), item='changed')
    linked.ledger.write_text(json.dumps(altered)+'\n')
    linked.deny_result()
    damaged = snapshot(linked.p)
    linked.act('install', code=2)
    assert snapshot(linked.p)==damaged
    linked.ledger.write_bytes(original * 2)
    result = linked.verdict()
    assert result['worktree_path']==str(link)
    hit = linked.evidence(instance, pg, 2)
    saved = linked.ledger.read_bytes()
    with linked.ledger.open('ab') as f:
        f.write((json.dumps(dict(row(90), worktree_path=str(link)))+'\n').encode())
    m = linked.act('install')['memory']
    assert m['reasons']['different_project']==1 and linked.evidence(instance, pg, 2)==hit
    assert linked.ledger.read_bytes().startswith(saved)
    linked.rollback()

    # Dispatch reuse with a second distinct origin must not adopt the newer
    # path, regardless of the order in which the two launches were written.
    mixed = Project(t, pin, 'ambiguous')
    mixed.old(dict(row(), worktree_path=str(foreign)))
    mixed.old(dict(row(), worktree_path=str(mixed.p), run_id='33333333-0000-4000-8000-333333333333'))
    assert mixed.upgrade()['eligible']==1
    mixed.deny_result()
    assert mixed.act('plan', '--recall', 'accepted task')['memory']['nearest'] is None


def capacity(t, pin):
    a = Project(t, pin, 'capacity')
    a.old(row(40))
    original = a.ledger.read_bytes()
    a.upgrade()
    value = row(41)
    t.call(a.writer, '-', data=json.dumps(value), deny=NO_REFRESH)
    entry = a.ledger.read_bytes()[len(original):]
    assert entry.endswith(b'\n') and entry.count(b'\n')==1
    a.act('install')
    index = a.mark/'.blood-index'
    backup = t.tmp/(pin.name + ' index')
    for reinstall in (False, True):
        for absent in (False, True):
            if absent:
                index.rename(backup)
            for limit in ('records', 'bytes'):
                if limit=='records':
                    # Count repeated records, ignore blank lines, supply the missing LF.
                    prefix = original * 8191 + b' \t\r\n' + entry.rstrip(b'\n')
                else:
                    prefix = original + b' ' * (16777216-len(original)-2*len(entry)-1) + b'\n' + entry
                a.ledger.write_bytes(prefix)
                t.call(a.writer, '-', data=json.dumps(value), deny=NO_REFRESH)
                expected = prefix + (b'' if prefix.endswith(b'\n') else b'\n') + entry
                assert a.ledger.read_bytes()==expected
                if limit=='records':
                    assert sum(bool(line.strip()) for line in expected.splitlines())==8193
                else:
                    assert len(expected)==16777216
                before = snapshot(a.p), identity(a.ledger)
                reject(t, a.writer, value, '8193')
                t.env.update(ORCA_LEDGER=str(a.ledger), POLICY_DIR=str(pin/'tests/fixtures/policy'),
                             OMP_CONFIG=str(pin/'tests/fixtures/omp.yml'))
                reject(t, t.kit/'bin/ledger-append', value, '8193')
                for key in ('ORCA_LEDGER','POLICY_DIR','OMP_CONFIG'):
                    del t.env[key]
                assert before==(snapshot(a.p), identity(a.ledger))
            if absent:
                current = snapshot(a.p)
                a.act('plan', '--status', code=2)
                a.act('install', code=2)
                assert snapshot(a.p)==current
                backup.rename(index)
            assert a.act('verify')['verdict']=='pass'
        if not reinstall:
            a.rollback()
            a.upgrade()
            saved = identity(a.ledger)
            a.act('uninstall', offline=True)
            fx = pin/'tests/fixtures'
            a.act('install', '--policy-dir', fx/'policy', '--omp-config', fx/'omp.yml')
            assert identity(a.ledger)==saved


if __name__=='__main__':
    if not __debug__:
        sys.exit('Run with assertions enabled')
    instance, kit, pg = map(Path, sys.argv[1:])
    t = Trial(instance, kit/'libexec/conductor-memory', package=kit)
    t.env.update(GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='local@example.invalid',
                 GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='local@example.invalid')
    for pin in (t.main, t.old):
        membership(t, pin, instance, pg)
        print(pin.name, 'membership passed', flush=True)
        capacity(t, pin)
        print(pin.name, 'capacity passed', flush=True)
