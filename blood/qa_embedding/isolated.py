"""macOS private, offline integration fixture. No shared DB, configuration or Git writes."""
import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import time

REV = '39f3e3b432c0abaca352bc638798f39101717fdb'
BRAIN_SHA = '40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def copy_package(src, dest):
    # Reconstruct only staged changes on top of the pinned clean clone.
    files = ['conductor_orca/launch', 'conductor_orca/install.py',
             'hooks/claude-code/conductor-guard', 'libexec/conductor-memory']
    for folder in ('bin', 'native-bin'):
        files.extend(str(p.relative_to(src)) for p in sorted((src / folder).iterdir()))
    seen, manifest = {}, {}
    for name in files:
        path = src / name
        assert path.is_file() and not path.is_symlink()
        out = dest / name
        out.parent.mkdir(exist_ok=True)
        key = path.stat().st_ino
        if key not in seen:
            shutil.copy2(path, out)
            seen[key] = out
        else:
            os.link(seen[key], out)
        manifest[name] = sha(out.read_bytes())
        assert sha(path.read_bytes()) == manifest[name]
    return manifest


class Fixture:
    def __init__(self, root, pg, nano):
        self.root = root
        self.pg = pg / 'bin'
        self.home = root / 'home'
        self.home.mkdir(exist_ok=True)
        self.old = root / 'original'
        self.kit = root / 'package'
        self.env = dict(HOME=str(self.home), TMPDIR=str(root), LANG='C', LC_ALL='C',
                        PATH=f'{Path(sys.executable).parent}:/usr/bin:/bin:/usr/sbin:/sbin',
                        GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                        GIT_ALLOW_PROTOCOL='file', GIT_OPTIONAL_LOCKS='0',
                        PYTHONDONTWRITEBYTECODE='1', PYTHONNOUSERSITE='1')
        if not (root / 'nano-brain').exists():
            shutil.copy2(nano, root / 'nano-brain')
        assert sha((root / 'nano-brain').read_bytes()) == BRAIN_SHA
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            self.port = s.getsockname()[1]
        self.policy = f'''(version 1)(allow default)(deny file-read* (subpath "/Users"))
            (deny file-write*)(allow file-write* (subpath "{root}") (literal "/dev/null"))
            (deny network*)(deny process-exec (subpath "/Applications/Orca.app"))'''
        self.client = f'(allow network-outbound (remote ip "localhost:{self.port}"))'
        self.db = f'(allow network* (local unix-socket (subpath "{root}")) (remote unix-socket (subpath "{root}")))'
        self.server = None
        self.provider = None

    def command(self, *args, extra='', cwd=None, env=None, background=False, log=sp.PIPE):
        cmd = ['/usr/bin/sandbox-exec', '-p', self.policy + extra, *args]
        opts = dict(cwd=cwd or self.root, env=self.env if env is None else env,
                    stdout=log, stderr=sp.STDOUT if log != sp.PIPE else sp.PIPE,
                    text=True, stdin=sp.DEVNULL)
        if background:
            return sp.Popen(cmd, **opts)
        proc = sp.run(cmd, **opts, timeout=60)
        if proc.returncode:
            raise RuntimeError(str(args[0]), proc.returncode, proc.stderr[:600], proc.stdout[:300])
        return proc.stdout.strip()

    def prepare(self, src):
        # Only a local Git transport, no hard links or alternates to staged objects.
        read = f'(allow file-read* (subpath "{src}"))'
        for dest in (self.old, self.kit):
            self.command('/usr/bin/git', 'clone', '-q', '--no-local', '--no-checkout',
                         '--no-tags', str(src), dest, extra=read)
            self.command('/usr/bin/git', 'checkout', '-q', '--detach', REV, cwd=dest)
            assert self.command('/usr/bin/git', 'rev-parse', 'HEAD', cwd=dest) == REV
        return copy_package(src, self.kit)

    def sql(self, query):
        return self.command(self.pg / 'psql', '-XAt', '-h', self.root, '-d', 'postgres',
                            '-v', 'ON_ERROR_STOP=1', '-c', query, extra=self.db)

    @contextlib.contextmanager
    def database(self):
        self.command(self.pg / 'initdb', '-D', 'db', '--no-locale', '-E', 'UTF8',
                     '--auth-local=trust', '--auth-host=reject', extra=self.db)
        with (self.root / 'db/postgresql.conf').open('a') as f:
            f.write(f"""
listen_addresses=''
unix_socket_directories='{self.root}'
unix_socket_permissions=0700
shared_buffers='16MB'
max_connections=20
""")
        with self.postgres():
            yield

    @contextlib.contextmanager
    def postgres(self):
        with (self.root / 'postgres.log').open('w') as log:
            pg = self.command(self.pg / 'postgres', '-D', 'db', extra=self.db,
                              background=True, log=log)
            try:
                for _ in range(200):
                    if pg.poll() is not None:
                        raise RuntimeError((self.root / 'postgres.log').read_text()[-600:])
                    if 'ready to accept connections' in (self.root / 'postgres.log').read_text():
                        break
                    time.sleep(.05)
                assert self.sql('show listen_addresses') == ''
                assert self.sql('show unix_socket_directories') == str(self.root)
                if (self.home / '.nano-brain/config.yml').exists():
                    yield
                    return
                self.sql('CREATE EXTENSION vector; CREATE EXTENSION pg_trgm;')
                username = self.sql('select current_user')
                config = self.home / '.nano-brain/config.yml'
                config.parent.mkdir()
                config.write_text(f"""server:
  host: 127.0.0.1
  port: {self.port}
database:
  url: "postgres://{username}@localhost/postgres?host={self.root}&sslmode=disable"
embedding:
  provider: ollama
  url: http://127.0.0.1:{self.port}/disabled
  model: disabled
""")
                yield
            finally:
                if pg.poll() is None:
                    pg.send_signal(2)
                    pg.wait(timeout=15)

    @staticmethod
    def listening(proc, port):
        listeners = sp.run(['/usr/sbin/lsof', '-nP', '-a', '-p', str(proc.pid),
                            '-iTCP', '-sTCP:LISTEN'], capture_output=True, text=True)
        if listeners.returncode != 0:
            return False
        assert listeners.stdout.count('(LISTEN)') == 1
        assert f'127.0.0.1:{port} (LISTEN)' in listeners.stdout
        return True

    @contextlib.contextmanager
    def embeddings(self):
        """Only the packaged, local Ollama-compatible adapter, never a system daemon."""
        assert self.provider_port != self.port
        extra = (f'(deny file-read* (subpath "/private/tmp"))(allow file-read* (subpath "{self.root}"))'
                 f'(allow network-bind network-inbound (local ip "localhost:{self.provider_port}"))')
        with (self.root / 'provider.log').open('w') as log:
            proc = self.command(self.kit / 'libexec/conductor-memory', 'serve-embeddings',
                                str(self.provider_port), extra=extra, log=log, background=True)
            self.provider = proc
            try:
                for _ in range(80):
                    if proc.poll() is not None:
                        raise RuntimeError('Embedding provider exited', proc.returncode)
                    if self.listening(proc, self.provider_port):
                        break
                    time.sleep(.05)
                else:
                    raise RuntimeError('No private embedding listener')
                yield
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=10)
                self.provider = None


    @contextlib.contextmanager
    def running(self, queue=False):
        extra = f'''(allow network-bind network-inbound (local ip "localhost:{self.port}"))
            (allow network-outbound (remote unix-socket (subpath "{self.root}")))'''
        extra += f'(deny file-read* (subpath "/private/tmp"))(allow file-read* (subpath "{self.root}"))'
        if self.provider:
            assert self.provider.poll() is None
            extra += f'(allow network-outbound (remote ip "localhost:{self.provider_port}"))'
        if queue:
            assert self.provider
        args = ['serve'] if queue else ['serve', '--serve-only']
        logpath = self.root / 'brain.log'
        with logpath.open('w') as log:
            proc = self.command(self.root / 'nano-brain', *args,
                                extra=extra, log=log, background=True)
            self.server = proc
            try:
                for _ in range(250):
                    data = logpath.read_text()
                    if proc.poll() is not None:
                        raise RuntimeError('Private NanoBrain exited', proc.returncode)
                    if (queue or 'serve_only mode enabled' in data) and self.listening(proc, self.port):
                        break
                    time.sleep(.04)
                else:
                    raise RuntimeError('Private listener not verified')
                for _ in range(80):
                    health = self.request('/health')[1]
                    if health.get('ready'):
                        break
                    time.sleep(.05)
                assert health['ready'] and health['version'] == 'v2026.12.1504'
                yield health['version']
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=10)
                self.server = None

    def request(self, path, body=None):
        assert self.server and self.server.poll() is None
        if self.provider:
            assert self.provider.poll() is None
        con = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        try:
            con.request('GET' if body is None else 'POST', path, None if body is None else
                        json.dumps(body), {'Content-Type': 'application/json'})
            response = con.getresponse()
            data = response.read()
            return response.status, json.loads(data) if response.status == 200 else {}
        finally:
            con.close()


@contextlib.contextmanager
def private(src, pg, nano):
    assert sys.platform == 'darwin' and __debug__
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='embedding-', dir='/private/tmp') as tmp:
        fx = Fixture(Path(tmp), pg.resolve(), nano.resolve())
        package = fx.prepare(src.resolve())
        with fx.database():
            yield fx, package
