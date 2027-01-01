"""Run python3 -IB blood/upgrade/recovery.py KIT on Darwin with both local pins.

Only the synthetic loopback responder is reachable during upgrade. Trial.call
denies all networking during removals and rollbacks, including read-only plans.
"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run import MAIN, BASE, ROOT, Trial, row

MIB = 1 << 20
MODEL = "apple-en-512-r1"


class Responder(BaseHTTPRequestHandler):
    """Only synthetic local index replies. The client must not use this during recovery."""
    def log_message(self, *args):
        pass

    def do_GET(self):
        req = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
        docs = self.server.docs
        ws = req.get('workspace')
        path = self.path.split('?')[0]
        code = 200
        if path == '/health':
            result = dict(ready=True, version='v2026.12.1504')
        elif path == '/api/status':
            result = dict(active_provider='ollama', queue_capacity=1, pg_status='healthy')
        elif path == '/api/v1/doctor':
            result = dict(checks=[dict(name='Embedding provider', status='ok', detail='127.0.0.1:12345'),
                                  dict(name='Embedding model', status='ok', detail=MODEL)])
        elif path == '/api/v1/stats':
            result = dict(embedding=dict(provider='ollama', model=MODEL))
        elif path == '/api/v1/init':
            root = req['root_path']
            result = dict(root_path=root, workspace_hash=hashlib.sha256(os.fsencode(root)).hexdigest())
        elif path == '/api/v1/write' and 'write' in (getattr(self.server, 'faults', None) or ()):
            code, result = 503, {}
        elif path == '/api/v1/write':
            key = req['source_path']
            result = docs[key] = dict(req, id=key, workspace_hash=ws,
                                      hash=hashlib.sha256(req['content'].encode()).hexdigest())
        elif path == '/api/v1/get':
            result = docs.get(req['path'], {})
            if not result:
                code = 404
        elif path == '/api/v1/vsearch' and 'confirmation' in (getattr(self.server, 'faults', None) or ()):
            result = dict(results=[])
        elif path == '/api/v1/vsearch':
            result = dict(results=[dict(workspace_hash=ws, source_path=k, document_id=k, score=1,
                                        snippet=v['content'], collection=v['collection'])
                                   for k,v in docs.items() if v['workspace_hash']==ws and req['tags'][0] in v['tags']
                                   ][:req['max_results']])
        else:
            raise AssertionError(path)
        data = json.dumps(result).encode()
        self.send_response(code)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_GET


@contextmanager
def responder(faults=None):
    with HTTPServer(('127.0.0.1', 0), Responder) as server:
        server.docs = {}
        server.faults = faults
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            t.join()


class Recovery(Trial):
    def __init__(self, root, kit, port):
        self.tmp, self.port = root, port
        self.cmd = kit / 'bin/conductor-install'
        self.env = dict(HOME=str(root/'home'), TMPDIR=str(root/'tmp'),
                        PATH=f'{Path(sys.executable).parent}:/usr/bin:/bin:/usr/sbin:/sbin',
                        GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1', GIT_OPTIONAL_LOCKS='0',
                        GIT_ALLOW_PROTOCOL='file', PYTHONDONTWRITEBYTECODE='1', CONDUCTOR_MEMORY_PORT=str(port))
        for name in ('home','tmp'):
            (root/name).mkdir()
        self.pins = []
        for sha in (MAIN,BASE):
            dest = root/sha[:8]
            self.git('init', '-q', dest)
            self.git('-C', dest, 'fetch', '-q', '--no-tags', str(ROOT), sha)
            self.git('-C', dest, 'checkout', '-q', '--detach', sha)
            self.pins.append(dest)
        # Avoid racy Git timestamps before sandboxing Python source reads.
        time.sleep(1.05)
        for pin in self.pins:
            self.git("-C", pin, "update-index", "--force-write-index", "--refresh")

    def action(self, sub, *args, online=False, **kw):
        return self.call(self.cmd, sub, '--target', self.project, *args,
                         offline=not online, port=online, readonly=sub=='plan', **kw)

    def setup_project(self, pin, label, rules=True):
        self.project = self.tmp / (pin.name + ' ' + label)
        self.mark = self.project / '.conductor-orca'
        self.state = self.mark / 'state'
        self.ledger = self.state / 'orca-ledger.jsonl'
        self.up = ['--upgrade-from', pin]
        self.undo = ['--rollback-to', pin]
        if rules:
            self.old_install(pin, self.project)
        else:
            self.git('init', '-q', self.project)
            fx = pin/'tests/fixtures'
            self.call(pin/'bin/conductor-install', 'install', '--target', self.project,
                      '--policy-dir', fx/'policy', '--omp-config', fx/'omp.yml',
                      native=False, offline=True)
        self.call(self.mark/'bin/ledger-append','-',native=False,offline=True,data=json.dumps(row(8)))
        self.cfg = fingerprint(self.mark / "config.json")
        assert self.action('install', *self.up, online=True)['verdict']=='installed'

    def append(self, value):
        # Explicit project ledgers now refresh too. Keep the real writer but
        # deny its detached worker only for these offline interruption checks.
        # ledger_checks.py exercises the unsuppressed automatic refresh.
        self.call(self.mark/'bin/ledger-append', '-', data=json.dumps(value), offline=True,
                  deny='(deny process-exec (regex #"/libexec/conductor-memory$"))')

    def refused(self):
        before = tree(self.project)
        for sub in ('plan', 'install', 'uninstall'):
            args = [] if sub == 'uninstall' else self.undo
            assert self.action(sub, *args, code=2)['verdict'] == 'refused'
            assert tree(self.project) == before

    def rollback(self, pin):
        saved = tree(self.state)
        assert self.action('plan', *self.undo)['verdict'] == 'planned'
        assert self.action('install', *self.undo)['verdict'] == 'rolled_back'
        assert self.action('install', *self.undo)['verdict'] == 'unchanged'
        assert tree(self.state) == saved and fingerprint(self.mark/'config.json') == self.cfg
        self.call(pin/'bin/conductor-install', 'verify', '--target', self.project,
                  native=False, offline=True)

    def growth(self, pin, name, remove):
        self.setup_project(pin, name + (' removal' if remove else ' rollback'), rules=not remove)
        path = self.state/name
        if name == 'judge.log':
            fake = self.tmp/'judge.py'
            fake.write_text('print(\'{"answers":{}}\')\n')
            self.env['CONDUCTOR'] = str(fake)
            self.call(self.mark/'bin/jev-ask', '--questions', '{}', native=False, offline=True)
            del self.env['CONDUCTOR']
            assert path.stat().st_size
        for size in (MIB-1, MIB, MIB+1):
            # Final JSON record with legal trailing whitespace, no final LF.
            with path.open('ab') as f:
                if name == 'orca-ledger.jsonl' and f.tell() < MIB-1:
                    for i in range(3000):
                        f.write(json.dumps(row(100+i)).encode() + b'\n')
                    f.write(json.dumps(row(42)).encode())
                f.write((b' ' if path == self.ledger else b'\xff') * (size-f.tell()))
            assert path.stat().st_size == size
            assert self.action('plan', *self.undo)['verdict'] == 'planned'
        if path == self.ledger:
            self.append(dict(row(10), task='x'*MIB))
            assert path.stat().st_size > 2*MIB
        else:
            assert self.action('plan','--status',online=True)['memory']['pending'] == 0
        with path.open() as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.refused()
        path.chmod(0o622)
        self.refused()
        path.chmod(0o600)
        os.link(path, self.state/'other')
        self.refused()
        (self.state/'other').unlink()
        path.rename(self.state/'original')
        path.symlink_to('original')
        self.refused()
        path.unlink()
        (self.state/'original').rename(path)
        if remove:
            before = tree(self.state)
            assert self.action('uninstall')['verdict'] == 'uninstalled'
            assert tree(self.state) == before
        else:
            self.rollback(pin)

    def retry(self, pin):
        self.setup_project(pin, 'interrupted switch')
        alt = self.mark/'.blood-v1'
        self.append(row(11))
        before = tree(self.state)
        # Simulate the interruption after exchanging bin, before manifest commit.
        swap = ctypes.CDLL(None).renamex_np
        assert swap(os.fsencode(self.mark/'manifest.json'), os.fsencode(alt/'manifest.json'), 2) == 0
        self.action('uninstall', code=2)
        self.action('install', *self.up, code=3)
        assert self.action('install', *self.up, online=True)['verdict'] == 'installed'
        assert tree(self.state) == before
        self.rollback(pin)
        self.call(self.mark/'bin/ledger-append', '-', data=json.dumps(row(12)), native=False, offline=True)
        before = tree(self.state)
        assert self.action('install', *self.up, online=True)['verdict'] == 'installed'
        assert tree(self.state) == before and len(self.ledger.read_bytes().splitlines()) == 3
        for path in (alt/'seal', alt/'bin/pick', self.mark/'bin/pick', self.mark/'config.json'):
            original = path.read_bytes()
            path.write_bytes(original + b'edit')
            self.refused()
            path.write_bytes(original)
        self.rollback(pin)

    def ambiguous(self, pin):
        self.setup_project(pin, 'ambiguous removal', rules=False)
        self.append(row(14))
        saved = tree(self.project)
        fx = pin/'tests/fixtures'
        fresh = ['--policy-dir', fx/'policy', '--omp-config', fx/'omp.yml']

        def blocked():
            before = tree(self.project)
            cases = [('uninstall', [])] + [(op, args) for op in ('plan', 'install')
                                           for args in (fresh, self.up, self.undo)]
            for op, args in cases:
                result = self.action(op, *args, online=args is fresh, code=2)
                assert result['verdict'] == 'refused' and 'verified private backup' in result['error']
                assert tree(self.project) == before

        # Before journaling, config was unlinked first. Its absence, a missing
        # manifest, or a later pending manifest cannot authorize a fresh install.
        config, manifest = self.mark/'config.json', self.mark/'manifest.json'
        config.rename(self.tmp/'saved-config')
        blocked()
        manifest.rename(self.tmp/'saved-manifest')
        blocked()
        (self.tmp/'saved-config').rename(config)
        pending = json.loads((self.tmp/'saved-manifest').read_bytes())
        pending['status'] = 'pending'
        manifest.write_text(json.dumps(pending))
        blocked()
        manifest.unlink()
        (self.tmp/'saved-manifest').rename(manifest)
        alt = self.mark/'.blood-v1'
        for conflict in (self.mark/'.blood-removing', self.mark/f'.blood-retired-{alt.stat().st_ino}'):
            conflict.mkdir()
            blocked()
            conflict.rmdir()
        assert tree(self.project) == saved
        self.rollback(pin)

    def removal_check(self, failure=None):
        before = tree(self.project)
        for op, args in [('plan', []), ('plan', ['--status']), ('install', []), ('uninstall', [])]:
            if failure and op == 'uninstall':
                continue
            result = self.action(op, *args, code=2)
            assert set(result) == {'schema_version', 'command', 'verdict', 'error'}
            assert result['verdict'] == 'refused' and result['schema_version'] == 1
            advice = result['error']
            assert 'fresh install' not in advice and tree(self.project) == before
            if failure:
                assert 'uninstall --target' in advice and 'same checkout' in advice
                assert 'missing' in advice and failure['error'].endswith(advice)
            else:
                assert 'verified private backup' in advice and 'retry uninstall' not in advice

    def fresh_removal(self, pin=None):
        # A fresh install has no migration alternate, even if an earlier
        # installation left a retired backup in this project.
        if pin is None:
            self.project = self.tmp / 'empty native'
            self.git('init', '-q', self.project)
            self.mark = self.project / '.conductor-orca'
        else:
            self.setup_project(pin, 'reinstalled', rules=False)
            assert self.action('uninstall')['verdict'] == 'uninstalled'
        fx = self.pins[0] / 'tests/fixtures'
        args = ['--policy-dir', fx / 'policy', '--omp-config', fx / 'omp.yml']
        if pin:
            args.append('--with-omp-rules')
        assert self.action('install', *args, online=True)['verdict'] == 'installed'
        mark = self.mark
        def retained():
            state = mark / 'state'
            return (tree(state) if state.exists() else None, tree(mark / '.blood-index'),
                    fingerprint(mark / '.blood-sources'))

        saved = retained()
        journal = mark / '.blood-uninstall'
        manifest = mark / 'manifest.json'
        assert not (mark / '.blood-v1').exists()
        for leaf in [mark / 'config.json', mark / 'bin/pick', manifest, journal]:
            failure = self.action('uninstall', code=2, deny=f'(deny file-write-unlink (literal "{leaf}"))')
            assert 'retry uninstall' in failure['error'] and journal.exists() and leaf.exists()
            if leaf == manifest:
                assert not (mark / 'toolkit').exists() and not (mark / 'config.json').exists()
            before = tree(mark)
            advice = self.action('plan', '--status', code=2)['error']
            assert failure['error'].endswith(advice) and tree(mark) == before
            real = journal.read_bytes()
            for copy in (False, True):
                if copy:
                    journal.rename(self.tmp / 'original journal')
                    journal.write_bytes(real)
                    journal.chmod(0o600)
                else:
                    journal.write_bytes(real + b' ')
                changed = tree(mark)
                for op in ('plan', 'uninstall'):
                    assert 'verified private backup' in self.action(op, code=2)['error']
                    assert tree(mark) == changed
                if copy:
                    journal.unlink()
                    (self.tmp / 'original journal').rename(journal)
                else:
                    journal.write_bytes(real)
        assert self.action('uninstall')['verdict'] == 'uninstalled'
        assert not journal.exists() and not manifest.exists()
        assert self.action('uninstall')['verdict'] == 'not_installed'
        assert saved == retained()
        assert self.action('install', *args, online=True)['verdict'] == 'installed'
        assert self.action('verify', online=True)['verdict'] == 'pass'

    def empty_removal(self, pin):
        self.project = self.tmp / (pin.name + ' empty removal')
        self.mark = self.project/'.conductor-orca'
        self.old_install(pin, self.project)
        assert not (self.mark/'state').exists()
        assert self.action('install', '--upgrade-from', pin, online=True)['memory']['embedded'] == 0
        manifest = self.mark/'manifest.json'
        failure = self.action('uninstall', code=2, deny=f'(deny file-write-unlink (literal "{manifest}"))')
        self.removal_check(failure)
        assert self.action('uninstall')['verdict'] == 'uninstalled'
        assert self.action('uninstall')['verdict'] == 'not_installed'
        assert not (self.mark/'state/orca-ledger.jsonl').exists()

    def removal(self, pin):
        self.setup_project(pin, 'interrupted removal')
        alt = self.mark/'.blood-v1'
        saved = tree(alt)
        saved_state = tree(self.state)
        index = tree(self.mark/'.blood-index')
        user = self.mark/'bin/user'
        user.write_bytes(b'preserve')
        identity = fingerprint(user)
        manifest = self.mark/'manifest.json'
        saved[Path('removed-manifest')] = fingerprint(manifest)
        # APFS includes each additional file in its directory link count.
        dev, ino, links, *rest = saved[Path('.')]
        saved[Path('.')] = (dev, ino, links + 1, *rest)
        entries = json.loads(manifest.read_bytes())['entries']
        files = [self.project/e['path'] for e in reversed(entries) if e['kind']!='dir']
        retired = self.mark/f'.blood-retired-{alt.stat().st_ino}'
        retired.mkdir()
        before = tree(self.project)
        self.action('uninstall',code=2)
        assert before == tree(self.project)
        retired.rmdir()
        # Deny each next unlink, exercising every restart through the last one.
        for pos, path in enumerate(files + [manifest]):
            failure = self.action('uninstall', code=2, deny=f'(deny file-write-unlink (literal "{path}"))')
            assert failure['verdict'] == 'refused' and str(path) in failure['error']
            if pos == 0 or path == manifest:
                self.removal_check(failure)
            else:
                before = tree(self.project)
                status = self.action('plan', '--status', code=2)
                assert 'uninstall --target' in status['error'] and 'same checkout' in status['error']
                assert 'missing' in status['error'] and failure['error'].endswith(status['error'])
                assert tree(self.project) == before
            assert os.path.lexists(path)
            assert all(not os.path.lexists(p) for p in files[:pos])
            assert tree(self.state) == saved_state
            if pos == 1:
                seal = self.mark/'.blood-removing/seal'
                stamp = seal.read_bytes()
                seal.write_bytes(stamp + b'conflict')
                before = tree(self.project)
                for op, args in [('plan', ['--status']), ('uninstall', [])]:
                    conflict = self.action(op, *args, code=2)
                    assert 'verified private backup' in conflict['error']
                    assert 'retry uninstall' not in conflict['error'] and tree(self.project) == before
                seal.write_bytes(stamp)
                wrapper = self.mark/'bin/pick'
                wrapper.rename(self.project/'saved-pick')
                self.refused()
                (self.project/'saved-pick').rename(wrapper)
                original = wrapper.read_bytes()
                wrapper.write_bytes(b'edit')
                self.refused()
                wrapper.write_bytes(original)
        journal = self.mark/'.blood-removing'
        # Older builds exposed a retired archive and no active intent.
        journal.rename(retired)
        self.removal_check()
        retired.rename(journal)
        # Losing either the live seal or the parked manifest cannot authorize a retry.
        for path in (manifest, journal/'seal'):
            data = path.read_bytes()
            path.write_bytes(data + b' ')
            self.removal_check()
            path.write_bytes(data)
        failure = self.action('uninstall', code=2, deny=f'(deny file-write-create (literal "{retired}"))')
        parked = journal/'removed-manifest'
        assert not manifest.exists() and fingerprint(parked) == saved[Path('removed-manifest')]
        self.removal_check(failure)
        parked.rename(self.project/'saved-manifest')
        self.removal_check()
        (self.project/'saved-manifest').rename(parked)
        manifest.write_bytes(parked.read_bytes())
        self.removal_check()
        manifest.unlink()
        config = self.mark/'config.json'
        config.write_bytes((journal/'config.copy').read_bytes())
        config.chmod(0o755)
        self.removal_check()
        config.unlink()
        data = parked.read_bytes()
        parked.write_bytes(data + b' ')
        self.removal_check()
        parked.write_bytes(data)
        assert tree(self.mark/'.blood-index') == index and tree(self.state) == saved_state
        assert self.action('uninstall')['verdict'] == 'uninstalled'
        assert self.action('uninstall')['verdict'] == 'not_installed'
        assert fingerprint(user) == identity and tree(retired) == saved
        fx = pin/'tests/fixtures'
        fresh = ['--policy-dir', fx/'policy', '--omp-config', fx/'omp.yml']
        self.action('install', *fresh, online=True, code=5, deny=f'(deny file-write-create (subpath "{self.mark}/bin"))')
        assert json.loads(manifest.read_bytes())['status'] == 'pending'
        assert self.action('uninstall')['verdict'] == 'uninstalled'
        assert self.action('install', *fresh, online=True)['verdict'] == 'installed'
        assert self.action('uninstall')['verdict'] == 'uninstalled'
        assert fingerprint(user) == identity and tree(retired) == saved and tree(self.state) == saved_state
        user.rename(self.project/'saved-user')
        other = next(p for p in self.pins if p != pin)
        self.old_install(other, self.project)
        assert self.action('install', '--upgrade-from', other, online=True)['verdict'] == 'installed'
        self.undo = ['--rollback-to', other]
        seal = alt/'seal'
        original = seal.read_bytes()
        seal.write_bytes(b'conflict')
        self.refused()
        seal.write_bytes(original)
        assert self.action('uninstall')['verdict'] == 'uninstalled'
        assert len(list(self.mark.glob('.blood-retired-*'))) == 2
        assert tree(retired) == saved and tree(self.state) == saved_state


def fingerprint(path):
    st = path.lstat()
    value = os.readlink(path) if path.is_symlink() else None
    if not path.is_symlink() and path.is_file():
        with path.open('rb') as stream:
            value = hashlib.file_digest(stream, 'sha256').hexdigest()
    return st.st_dev, st.st_ino, st.st_nlink, st.st_uid, st.st_mode, value


def tree(root):
    return {p.relative_to(root): fingerprint(p) for p in [root, *root.rglob('*')] if '.git' not in p.parts}


if __name__ == '__main__':
    if not __debug__:
        sys.exit('Run without -O to enable assertions')
    os.umask(0o077)
    with responder() as port:
        root = Path(tempfile.mkdtemp(prefix='cb-recovery-', dir='/private/tmp'))
        print(root, flush=True)
        t = Recovery(root, Path(sys.argv[1]).resolve(), port)
        for origin in [None, *t.pins]:
            t.fresh_removal(origin)
            print(origin.name if origin else 'empty', 'fresh removal retry passed', flush=True)
        for pin in t.pins:
            for name in ('judge.log', 'orca-ledger.jsonl'):
                for remove in (False, True):
                    t.growth(pin, name, remove)
                    print(pin.name, name, 'removal' if remove else 'rollback', 'passed', flush=True)
            t.retry(pin)
            print(pin.name, 'switch retry passed', flush=True)
            t.empty_removal(pin)
            print(pin.name, 'empty removal retry passed', flush=True)
            t.removal(pin)
            print(pin.name, 'removal retry passed', flush=True)
            t.ambiguous(pin)
            print(pin.name, 'ambiguous removal refused without changes', flush=True)
