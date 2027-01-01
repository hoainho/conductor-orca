"""Black-box acceptance scenarios for the actual legacy and staged installers."""
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from isolated import BRAIN_SHA, REV, private, sha

MARKER = 'DUMMY_EXCLUDED_COBALT_7904'
FRAMEWORK_BLOCK = '''(deny file-read* (subpath "/System/Library/Frameworks/NaturalLanguage.framework")
    (regex #"(?i).*NaturalLanguage.*") (regex #"(?i).*LinguisticData.*"))'''


def lines(path, rows):
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))


def index_files(project):
    return sorted(p for p in project.index.glob('*') if re.fullmatch('[a-f0-9]{64}', p.name))


def snapshot(root):
    return {str(p.relative_to(root)): (p.lstat().st_mode,
            os.readlink(p) if p.is_symlink() else sha(p.read_bytes()) if p.is_file() else '')
            for p in root.rglob('*')}


def size(folder):
    return sum(p.stat().st_size for p in folder.rglob('*') if not p.is_symlink() and p.is_file())


class Project:
    def __init__(self, lab, name, old=True):
        self.lab = lab
        self.path = lab.root / name
        self.ws = sha(str(self.path).encode())
        self.base = self.path / '.conductor-orca'
        self.state = self.base / 'state'
        self.index = self.base / '.blood-index'
        self.ledger = self.state / 'orca-ledger.jsonl'
        self.fx = lab.old / 'tests/fixtures'
        self.params = ['--policy-dir', self.fx / 'policy', '--omp-config', self.fx / 'omp.yml']
        lab.command('/usr/bin/git', 'init', '-q', self.path)
        self.old = old
        if old:
            raw = lab.command(lab.old / 'bin/conductor-install', 'install', '--target', self.path,
                              *self.params, cwd=self.path)
            assert json.loads(raw)['verdict'] == 'installed'
            self.state.mkdir(exist_ok=True)

    def append(self, row):
        lines(self.path / 'input.json', [row])
        self.lab.command(self.base / 'bin/ledger-append', self.path / 'input.json',
                         cwd=self.path, extra=self.lab.client if self.index.exists() else '')

    def call(self, action='install', *args, block='', interrupt=False, use_port=True):
        fx = self.lab
        env = fx.env.copy()
        if use_port:
            env['CONDUCTOR_MEMORY_PORT'] = str(fx.port)
        params = args or (['--upgrade-from', fx.old] if self.old else self.params)
        if action == 'verify':
            params = []
        cmd = [fx.kit / 'bin/conductor-install', action, '--target', self.path, *params]
        start = time.monotonic()
        proc = fx.command(*cmd, extra=fx.client + block, env=env, cwd=self.path, background=True)
        try:
            if interrupt:
                while proc.poll() is None and time.monotonic() - start < 15:
                    files = index_files(self)
                    if len(files) < 2:
                        time.sleep(.0005)
                        continue
                    linked = any(f.stat().st_nlink == 2 for f in files)
                    pending = list(self.index.glob('.vector-*'))
                    if ((interrupt == 'published' and not linked and not pending
                         and not list(self.index.glob('.record-*')))
                            or (interrupt == 'link' and linked)
                            or (interrupt == 'temp' and pending)):
                        proc.kill()
                        break
            out, err = proc.communicate(timeout=42)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        ms = round(1000 * (time.monotonic() - start), 2)
        if not out and proc.returncode == -9:
            report = {'verdict': 'killed'}
        else:
            if not out:
                raise RuntimeError(proc.returncode, err[:250])
            report = json.loads(out)
        if action == 'verify':
            return dict(rc=proc.returncode, verdict=report['verdict'], ms=ms,
                        nano_brain=next((c['ok'] for c in report['checks'] if c['name']=='nano_brain'), None),
                        failed=[c['name'] for c in report['checks'] if c['ok'] is False])
        return dict(rc=proc.returncode, verdict=report['verdict'], ms=ms,
                    error=report.get('error', '').replace(str(fx.root), '$TMP').replace(str(fx.port), '$PORT'),
                    memory=report.get('memory', {}))

    def docs(self):
        query = f"""select coalesce(json_agg(t),'[]') from
            (select content,source_path,collection,workspace_hash from document_views
            where workspace_hash='{self.ws}' order by source_path) t"""
        return json.loads(self.lab.sql(query))

    def read(self, path):
        return self.lab.request('/api/v1/get', dict(workspace=self.ws, path=path))


def oracle(fx, texts):
    script = fx.root / 'apple.py'
    shutil.copy2(Path(__file__).with_name('apple.py'), script)
    return json.loads(fx.command(sys.executable, '-IB', script, json.dumps(texts)))


def inventory(project):
    docs = project.docs()
    counts = project.lab.sql(f"""select count(*),count(*) filter(where embed_status='pending'),
        count(*) filter(where exists(select 1 from embeddings e where e.chunk_id=c.id))
        from chunks c where c.workspace_hash='{project.ws}'""")
    return dict(documents=len(docs), unique_texts=len({d['content'] for d in docs}),
                vectors=len(index_files(project)), index_bytes=size(project.index),
                state_bytes=size(project.state), **dict(zip(('chunks','pending_chunks','mapped_chunks'),
                map(int, counts.split('|')))))


def validate_vectors(project):
    docs = project.docs()
    texts = sorted(set(d['content'] for d in docs))
    ref = oracle(project.lab, texts)
    model = f"apple-en-512-r{ref['revision']}"
    paths = set()
    max_error = 0
    for doc in docs:
        path = doc['source_path']
        assert doc['collection'] == 'conductor_summary' and doc['workspace_hash'] == project.ws
        assert path.startswith(f'session://conductor/{project.ws}/legacy/')
        code, reply = project.read(path)
        assert code == 200 and all(reply[k] == v for k, v in doc.items())
        key = path.rsplit('/', 1)[1]
        filename = sha('\n'.join([model, project.ws, key]).encode())
        paths.add(filename)
        vector = json.loads((project.index / filename).read_text())['vector']
        assert len(vector) == 512 and all(math.isfinite(x) for x in vector)
        assert math.hypot(*vector) > 0
        expected = ref['vectors'][doc['content']]
        max_error = max(max_error, max(abs(x-y) for x, y in zip(vector, expected)))
    assert paths == {p.name for p in index_files(project)}
    assert len(paths) == len(docs) and max_error < 1e-6
    return dict(**inventory(project), model=model, max_abs_error=max_error,
                verified_get_and_vectors=len(paths), texts=texts)


def search(project, phrase):
    status, data = project.lab.request('/api/v1/search', dict(
        workspace=project.ws, scope='workspace', query=phrase, tags=['conductor_summary'],
        group_by='document', max_results=5, fields='source_path,workspace_hash,collection,tags,snippet'))
    assert status == 200 and 'results' in data
    assert all(h['source_path'].startswith(f'session://conductor/{project.ws}/')
               for h in data['results'])
    return len(data['results'])


def legacy_logs(p):
    row = dict(schema_version=1, ts='2026-11-20T10:00:00Z', profile='personal',
               purpose='review', questions={'q': MARKER}, answers={'q': 'yes'},
               confidence={'q': 1}, latency_s=0.2, tokens=None)
    p.lab.command(sys.executable, '-B', '-c',
        'import json,sys; from conductor_orca.schema import validate; '
        'assert not validate(json.loads(sys.argv[1]),"judge-log-line")',
        json.dumps(row), cwd=p.lab.old)
    lines(p.state / 'judge.log', [row])
    (p.state / 'otel.log').write_text(f'2026-11-23T12:00:00+0000 OTLP span dropped: {MARKER}\n')


def legacy_rows(p):
    base = json.loads((p.fx / 'ledger-record.json').read_text())
    p.append(base)
    p.append(dict(base, role='fix', task='Refund duplicate card payments ' + MARKER,
                  item='fixture-2', dispatch='two', tests={'green':True}, review='accept'))
    rid = '1881c001-0000-4000-8000-000000000003'
    launch = dict(base, item='fixture-3', dispatch='three', task='Restore orchard backups',
                  run_id=rid, event_type='run', dispatch_event='dispatch', outcome='pending')
    p.append(launch)
    p.append(dict(launch, event_type='verdict', dispatch_event='result', outcome='failed',
                  run_status='failed', dispatch_status='failed', completed_at=base['ts'],
                  result_evidence='test:fixture'))
    p.append(dict(base, role='review', dispatch='four', item='fixture-4', outcome='send_back',
                  run_id='1881c001-0000-4000-8000-000000000004',
                  harness='omp', bot='local', task='Orchard crop yields', run_status='succeeded',
                  start_ns=1, end_ns=1001, duration_s=0.000001))
    legacy_logs(p)
    assert len(p.ledger.read_text().splitlines()) == 5


QUERIES = {'disk space':'storage', 'access rights':'permissions',
           'speed latency':'performance', 'restore backups':'recovery'}


def typed_rows(p):
    # Same template and status for all four choices. The topic is the only signal.
    rows = [dict(kind='outcome', approved=True, topic=t, fact='passed') for t in QUERIES.values()]
    lines(p.state / 'outcomes.jsonl', rows + [rows[0], dict(rows[1], approved=False, fact='blocked'),
          dict(rows[2], extra=MARKER), dict(rows[3], fact=MARKER)])
    (p.state / 'other.log').write_text(MARKER)
    return rows


def recall(p):
    texts = [d['content'] for d in p.docs()]
    ref = oracle(p.lab, [*texts, *QUERIES])['vectors']
    out = {}
    for phrase, expected in QUERIES.items():
        assert not set(phrase.split()).intersection(re.findall(r'[a-z]+', ' '.join(texts).lower()))
        x = ref[phrase]
        scores = {t:math.sumprod(x, ref[t])/(math.hypot(*x)*math.hypot(*ref[t])) for t in texts}
        result = p.call('plan', '--recall', phrase, use_port=False)
        hit = result['memory']['nearest']
        assert result['rc'] == 0 and not hit['trusted']
        assert hit['summary'] == max(scores, key=scores.get)
        assert math.isclose(hit['cosine'], max(scores.values()), abs_tol=1e-6)
        assert p.read(hit['source'])[1]['content'] == hit['summary']
        out[phrase] = dict(expected=expected, nearest=hit['summary'], cosine=hit['cosine'],
                           matches=expected in hit['summary'], keyword_hits=search(p, phrase),
                           ms=result['ms'])
    return out


def record(results, key, value):
    # Do not save per-run workspace identifiers or paths.
    if isinstance(value, dict) and value.get('memory', {}).get('nearest'):
        value['memory']['nearest'].pop('source', None)
    print(key, value.get('rc', '') if isinstance(value, dict) else '', file=sys.stderr, flush=True)
    results[key] = value
    return value


def run(fx, package):
    report = {}
    def add(name, data):
        return record(report, name, data)
    add('inputs', dict(revision=REV, installer_sha256=package['native-bin/conductor-install'],
        wrapper_sha256=package['bin/conductor-install'], nano_sha256=BRAIN_SHA,
        overlay_sha256=sha(json.dumps(package,sort_keys=True).encode()),
        pg=fx.sql('show server_version'), pgvector=fx.sql("select extversion from pg_extension where extname='vector'")))
    with fx.running() as version:
        add('service', version)
        a = Project(fx, 'legacy A')
        legacy_rows(a)
        old = snapshot(a.base)
        add('legacy_plan', a.call('plan'))
        assert old == snapshot(a.base) and not a.docs()
        add('legacy_install', a.call())
        assert snapshot(a.state) == {str(Path(k).relative_to('state')):v for k,v in old.items()
                                     if k.startswith('state/')}
        add('legacy_inventory', validate_vectors(a))
        assert len(a.docs()) == 5
        before = snapshot(a.index)
        add('legacy_repeat', a.call())
        assert snapshot(a.index) == before and len(a.docs()) == 5
        for q in ('payment reimbursement', 'fruit harvest'):
            add('legacy_' + q, a.call('plan', '--recall', q, use_port=False))
        # Preserve the original ledger format on a subsequent edit. No synthetic typed rows.
        raw_rows = [json.loads(x) for x in a.ledger.read_text().splitlines()]
        raw_rows.append(dict(raw_rows[-1], dispatch='five', item=5, outcome='abandoned',
                        run_id='1881c001-0000-4000-8000-000000000005'))
        lines(a.ledger, raw_rows)
        add('append_status', a.call('plan','--status',use_port=False))
        add('append_install', a.call())
        add('append_inventory', validate_vectors(a))
        b = Project(fx,'logs')
        legacy_logs(b)
        add('logs_install', b.call())
        add('logs_status', b.call('plan','--status',use_port=False))
        assert not b.docs() and not index_files(b)
        empty = Project(fx, 'empty', old=False)
        add('fresh_missing_port', empty.call(use_port=False))
        assert not empty.base.exists()
        add('fresh_model_denied', empty.call(block=FRAMEWORK_BLOCK))
        assert not empty.base.exists()
        add('fresh_empty', empty.call())
        add('empty_repeat', empty.call())
        add('empty_status', empty.call('plan', '--status', use_port=False))
        assert not empty.docs() and not index_files(empty)
        t = Project(fx, 'typed controls')
        rows = typed_rows(t)
        add('typed_install', t.call())
        add('typed_inventory', validate_vectors(t))
        assert len(t.docs()) == 4 and all('passed' in d['content'] for d in t.docs())
        assert search(t, 'storage') > 0
        add('semantic', recall(t))
        cross = t.read(a.docs()[0]['source_path'])[0]
        add('boundary', dict(cross_get=cross, foreign_keyword_hits=search(t,'accepted'),
                             own_keyword_hits=search(t,'storage')))
        assert cross == 404 and search(t, 'accepted') == 0
        saved = t.index / 'service'
        original = saved.read_bytes()
        saved.write_bytes((a.index / 'service').read_bytes())
        add('wrong_workspace', t.call('plan','--status',use_port=False))
        saved.write_bytes(original)
        baseline = snapshot(t.index)
        docs = t.docs()
        add('model_denied', t.call(block=FRAMEWORK_BLOCK))
        assert snapshot(t.index) == baseline and t.docs() == docs
        controls = Project(fx, 'other types')
        for file, kind, topic, fact in [('documents','document','storage','requirements'),
                                        ('decisions','decision','permissions','retain'),
                                        ('checkpoints','outcome','recovery','blocked')]:
            lines(controls.state / (file + '.jsonl'), [dict(kind=kind, approved=True, topic=topic,
                                                           fact=fact), {'note': MARKER}])
        (controls.state/'orca-ledger.jsonl').write_text('{"task":"'+MARKER+'"}\n{broken\n')
        add('other_types_install',controls.call())
        add('other_types_inventory',validate_vectors(controls))
        auto = Project(fx, 'automatic', old=False)
        add('auto_install', auto.call())
        incoming = json.loads((a.fx/'ledger-record.json').read_text())
        start = time.monotonic()
        auto.append(incoming)
        append_ms = round(1000 * (time.monotonic()-start), 2)
        while not index_files(auto) and time.monotonic() - start < 4:
            time.sleep(.02)
        add('live_append', dict(append_ms=append_ms, observed_ms=round(1000*(time.monotonic()-start),2),
                                ledger_rows=len(auto.ledger.read_text().splitlines()), **inventory(auto)))
        add('auto_status',auto.call('plan','--status',use_port=False))
        add('auto_verify',auto.call('verify',use_port=False))
        outage = Project(fx,'outage')
        outage.append(json.loads((a.fx/'ledger-record.json').read_text()))
        unchanged = snapshot(outage.base)
    # Reserve the stopped service's address without listening, preventing reuse by another service.
    import socket
    with socket.socket() as guard:
        guard.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        guard.bind(('127.0.0.1',fx.port))
        auto.append(dict(incoming, dispatch='queued', item=2, outcome='failed'))
        add('offline_upgrade', outage.call())
        add('offline_verify',auto.call('verify',use_port=False))
        add('offline_recall', t.call('plan', '--recall', 'disk space', use_port=False))
        assert snapshot(outage.base) == unchanged and snapshot(t.index) == baseline
    with fx.running() as version:
        assert version == report['service'] and t.docs() == docs
        add('restart_queue',dict(ledger_rows=len(auto.ledger.read_text().splitlines()),**inventory(auto)))
        add('queue_status',auto.call('plan','--status',use_port=False))
        add('queue_verify',auto.call('verify',use_port=False))
        add('queue_retry',auto.call(use_port=False))
        add('queue_fixed',auto.call('verify',use_port=False))
        add('queue_inventory',validate_vectors(auto))
        add('restart_inventory', validate_vectors(t))
        add('restart_semantic', recall(t))
        add('outage_retry',outage.call())
        victim = index_files(t)[0]
        victim.unlink()
        add('missing_vector', t.call('plan','--status',use_port=False))
        assert t.docs() == docs and not victim.exists()
        add('missing_verify', t.call('verify',use_port=False))
        add('vector_repair', t.call())
        assert snapshot(t.index) == baseline and t.docs() == docs
        lines(t.state / 'outcomes.jsonl', rows[1:] + [dict(rows[0], fact='failed')])
        add('edit_status', t.call('plan','--status',use_port=False))
        add('edit_install', t.call())
        add('edit_inventory', inventory(t))
        old_path = next(d['source_path'] for d in docs if 'storage' in d['content'])
        add('edit_retention',dict(prior_get=t.read(old_path)[0], keyword_hits=search(t,'storage'),
                            texts=[d['content'] for d in t.docs() if 'storage' in d['content']]))
        add('edit_repeat',t.call())
        partial = Project(fx,'interruption')
        base = json.loads((partial.fx/'ledger-record.json').read_text())
        batch = [dict(base,schema_version=1,dispatch=f'record-{i}',item=i,
                      run_id=f'1881c001-0000-4000-8000-{i:012d}') for i in range(24)]
        lines(partial.ledger,batch)
        fx.command(sys.executable,'-B','-c',
            'import json,sys; from conductor_orca.schema import validate; '
            'assert not any(validate(json.loads(x),"ledger-line") for x in open(sys.argv[1]))',
            partial.ledger,cwd=fx.old)
        old_state = snapshot(partial.state)
        add('interrupt',partial.call(interrupt='published'))
        add('partial',inventory(partial))
        assert 0 < len(index_files(partial)) < len(batch)
        assert (partial.base / 'toolkit').resolve() == fx.old
        assert old_state == snapshot(partial.state)
        add('after_kill',partial.call('plan','--status',use_port=False))
        add('resume',partial.call())
        add('resumed_inventory',validate_vectors(partial))
        assert len(partial.docs()) == len(batch) and old_state == snapshot(partial.state)
        add('resumed_repeat',partial.call())
        # A second real kill targets the transient two-name publication window.
        critical = Project(fx,'publication')
        lines(critical.ledger,batch)
        before_kill = snapshot(critical.state)
        add('publication_kill',critical.call(interrupt='link'))
        links = [(f, temp) for f in index_files(critical) for temp in critical.index.glob('.record-*')
                 if f.samefile(temp)]
        add('publication_inventory',dict(**inventory(critical), alias_pairs=len(links),
            nlinks=[f.stat().st_nlink for f,temp in links],
            state_unchanged=before_kill == snapshot(critical.state),
            original_link=(critical.base / 'toolkit').resolve() == fx.old))
        add('publication_status',critical.call('plan','--status',use_port=False))
        add('publication_verify',critical.call('verify',use_port=False))
        add('publication_retry',critical.call())
        add('publication_retry_again',critical.call())
        add('publication_retry_names_alias', any(f.name in report['publication_retry']['error']
                                                  for f,temp in links))
        counts = fx.sql("""select (select count(*) from documents),(select count(*) from chunks),
            (select count(*) from embeddings),(select count(*) from embedding_vectors),
            (select count(*) from chunks where embed_status='pending')""")
        add('totals',dict(zip(('documents','chunks','embeddings','embedding_vectors','pending_chunks'),
                              map(int,counts.split('|')))))
        assert fx.sql(f"select count(*) from content_blobs where content like '%{MARKER}%'") == '0'
        assert all(MARKER.encode() not in f.read_bytes() for p in (a,b,t,partial,critical,controls)
                   for f in p.index.iterdir() if f.is_file())
        add('marker_in_body_or_index',False)
    return report


if __name__ == '__main__':
    with private(*map(Path, sys.argv[1:])) as (lab, package):
        assert package['native-bin/conductor-install'] in {
            '88cfe19d67f4a5b43d110dffd6d000447a450dd5f17f423e83876ecd783e7fd5',
            '9cbdf0542f93380f9b90590ad058ce24e64febc408967c6a8c8bd50a9aa08c46'
        }
        results = run(lab, package)
    print(json.dumps(results, indent=2))
