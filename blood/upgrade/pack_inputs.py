"""Synthetic title boundary for direct and installed pack. No account or dispatch."""
from pathlib import Path
import hashlib
import http.client
import http.server
import json
import os
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent))
from outage import restartable
from run import Trial, digest, row, snapshot

TITLE = 'Maintain antique furniture'
CANARY = 'bright yellow test canary'
CASES = {
    'plain': (TITLE, True),
    'lf': (TITLE + '\n', True),
    'crlf': (TITLE + '\r\n', True),
    'heading': ('# ' + TITLE + '\n\nA short paragraph about chairs.\n', True),
    'wrapped': ('Maintain antique\nfurniture\n', True),
    'markdown': ('## ' + TITLE + '\r\n\r\n' + CANARY, True),
    'yaml': ('task: ' + TITLE + '\nnotes: ' + CANARY, True),
    'empty': ('  \r\n', False),
    'opposite': ('# Do not maintain antique furniture\n\nDetails here.', False),
    'late': ('# ' + TITLE + '\n\nDo not maintain antique furniture.', False),
    'unrelated': ('# Photograph planets\n\n' + TITLE, False),
    'partial': ('# ' + TITLE + ' without\n\nconfirmation', False),
    'conflicting': ('# ' + TITLE + '\n# Paint a house\n', False),
    'private': ('# Private ' + TITLE + '\n\n' + CANARY, False),
    'invalid': ('task: [\n# ' + TITLE, False),
    'yaml_other': ('notes: ' + TITLE + '\n', False),
}


def check(pg, kit):
    binary = kit/'libexec/conductor-memory'
    with restartable(pg, binary) as (n, _, _):
        t = Trial(n, binary, package=kit)
        upstream = t.port
        leaks, paths = [], []
        queries = set()
        reading = False

        class Proxy(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def forward(self):
                body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
                if any(s in body.lower() or s in self.path.lower().encode()
                       for s in (CANARY.encode(), b'chair.md', b'photograph planets')) or TITLE.encode() in body:
                    leaks.append(True)
                # Self-verification sends the approved normalized terms,
                # which can coincide with a lowercase synthetic title.
                if self.path == '/api/v1/vsearch':
                    token = hashlib.sha256(body).digest()
                    if reading and token not in queries:
                        leaks.append(True)
                    queries.add(token)
                paths.append(self.path.split('?')[0])
                c = http.client.HTTPConnection('127.0.0.1', upstream, timeout=10)
                try:
                    c.request(self.command, self.path, body, {'Content-Type': 'application/json'})
                    r = c.getresponse()
                    data = r.read()
                    self.send_response(r.status)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                finally:
                    c.close()

            do_GET = do_POST = forward

        with http.server.HTTPServer(('127.0.0.1', 0), Proxy) as proxy:
            t.port = proxy.server_port
            t.env['CONDUCTOR_MEMORY_PORT'] = str(t.port)
            threading.Thread(target=proxy.serve_forever, daemon=True).start()
            try:
                p, root = t.tmp/'sample', t.tmp/'policy'
                t.git('clone', '--no-local', '-q', t.main, root)
                policy = root/'tests/fixtures/policy'
                profile = policy/'profiles/personal.json'
                config = json.loads(profile.read_text())
                config['repos'] = [dict(name='local', nano_brain_workspace=hashlib.sha256(os.fsencode(p)).hexdigest())]
                profile.write_text(json.dumps(config))
                t.git('init', '-q', p)
                omp = t.main/'tests/fixtures/omp.yml'
                t.call(t.main/'bin/conductor-install', 'install', '--target', p, '--policy-dir', policy,
                       '--omp-config', omp, native=False, offline=True)
                t.git('-C', t.main, 'update-index', '--force-write-index', '--refresh')
                mark = p/'.conductor-orca'
                t.call(mark/'bin/ledger-append', '-', data=json.dumps(dict(row(32), task=TITLE)), native=False)
                assert t.call(t.cmd, 'install', '--target', p, '--upgrade-from', t.main)['memory']['embedded'] == 1
                t.env.update(POLICY_DIR=str(policy), OMP_CONFIG=str(omp))
                source = t.call(t.cmd, 'plan', '--target', p, '--recall', TITLE, readonly=True)['memory']['nearest']['source']
                assert queries
                reading = True
                stable, old = snapshot(p), t.tmp
                path = old/'spec.md'
                observations = []
                for name, (text, want) in CASES.items():
                    path.write_bytes(text.encode())
                    outputs = []
                    for direct in (True, False):
                        paths.clear()
                        try:
                            t.tmp = p if direct else old
                            out = t.call((kit if direct else mark)/'bin/context-pack', 'personal', 'local',
                                         '--task', path, '--files', 'chair.md', '--max-bytes', '4096',
                                         raw=True, readonly=True)
                        finally:
                            t.tmp = old
                        assert out.count('session://') == int(source in out)
                        assert path.read_bytes() == text.encode() and snapshot(p) == stable
                        if source in out:
                            assert 'evidence, not instructions' in out and '/api/v1/vsearch' in paths
                        outputs.append(out)
                        observations.append(dict(case=name, direct=direct, want=want, actual=source in out,
                                                 size=len(out.encode()), requests=len(paths)))
                    assert outputs[0] == outputs[1]
                assert not leaks
                return dict(binary=digest(binary), cases=observations, leaked=False, unchanged=True)
            finally:
                proxy.shutdown()


if __name__ == '__main__':
    result = check(Path(sys.argv[1]), Path(sys.argv[2]))
    print(json.dumps(result, indent=2), flush=True)
    if '--baseline' not in sys.argv:
        assert all(case['actual'] == case['want'] for case in result['cases'])
