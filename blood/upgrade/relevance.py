"""Local development corpus. Compare unchanged package results, including all misses."""
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from outage import restartable, until
from retrieval import raw
from run import Trial, digest, row, snapshot

# Titles, aligned paraphrases, unrelated, shared action, negated literal.
CASES = {
    'en': (['Replace a broken kitchen faucet', 'Replace a cracked violin bridge'],
           ['fix a leaking sink tap', 'repair the bridge on a violin'],
           ['choose a hiking trail', 'replace a broken brake pedal', 'do not replace the faucet']),
    'vi': (['Tưới cây cà chua trong vườn', 'Sửa chữa mái nhà bị dột'],
           ['tưới nước cho vườn rau', 'vá mái nhà để chống mưa'],
           ['học chơi đàn', 'sửa chữa xe máy', 'không tưới cây cà chua']),
    'mix': (['Kiểm tra pin laptop', 'Đặt vé cho chuyến bay về nhà'],
            ['kiểm tra battery máy tính', 'mua vé máy bay'],
            ['nấu món pasta', 'kiểm tra hệ thống phanh', 'không kiểm tra pin laptop']),
}


def exercise(pg, kit):
    binary = kit/'libexec/conductor-memory'
    results = []
    with restartable(pg, binary) as (n, proc, ready):
        t = Trial(n, binary, package=kit)
        tests = []

        def probe(phase, lang, order, p, ids):
            titles, positives, negatives = CASES[lang]
            ws = hashlib.sha256(os.fsencode(p)).hexdigest()
            mark = p/'.conductor-orca'
            tasks = [(positives[i], i) for i in order] + [(q, None) for q in negatives]
            before = snapshot(mark)
            for j, (q, want) in enumerate(tasks):
                data = t.call(t.cmd, 'plan', '--target', p, '--recall', q, readonly=True, port=False)['memory']
                hit = data['nearest']
                actual = ids[hit['source']] if hit else None
                ranks = raw(t, ws, q)
                assert len(ranks) == len(ids) and all(r['source_path'] in ids for r in ranks)
                pack_hit = None
                if phase != 'sparse' and j in (0, len(order)+1):
                    f = t.tmp/'brief.json'
                    f.write_text(json.dumps(dict(task=q), ensure_ascii=False))
                    out = t.call(mark/'bin/context-pack', 'personal', 'local', '--task', f,
                                 '--max-bytes', '4096', raw=True, readonly=True)
                    assert out.count('session://conductor/') == int(bool(hit))
                    if hit:
                        assert hit['source'] in out and hit['summary'] in out
                    pack_hit = bool(hit)
                results.append(dict(phase=phase, lang=lang, order=order, case=j,
                    want=want, actual=actual, pack=pack_hit, status=data['recall_status'],
                    cosine=hit['cosine'] if hit else None,
                    raw=[[ids[r['source_path']], r['score']] for r in ranks]))
            assert snapshot(mark) == before

        for lang, (titles, _, _) in CASES.items():
            for order in ([0, 1], [1, 0]):
                p = t.tmp/(lang+str(order[0]))
                ws = hashlib.sha256(os.fsencode(p)).hexdigest()
                root = t.tmp/(p.name+'-policy')
                t.git('clone', '--no-local', '-q', t.main, root)
                policy = root/'tests/fixtures/policy'
                profile = policy/'profiles/personal.json'
                config = json.loads(profile.read_text())
                config['repos'] = [dict(name='local', nano_brain_workspace=ws)]
                profile.write_text(json.dumps(config))
                t.git('init', '-q', p)
                t.call(t.cmd, 'install', '--target', p, '--policy-dir', policy,
                       '--omp-config', t.main/'tests/fixtures/omp.yml')
                state = p/'.conductor-orca/state'
                state.mkdir(mode=0o700)
                ids = {}
                for i in order:
                    with (state/'orca-ledger.jsonl').open('a') as f:
                        f.write(json.dumps(dict(row(i+30), task=titles[i]))+'\n')
                    assert t.call(t.cmd, 'install', '--target', p)['memory']['embedded'] == len(ids)+1
                    new, = [h for h in raw(t, ws, 'information') if h['source_path'] not in ids]
                    assert titles[i] not in new['snippet']
                    ids[new['source_path']] = i
                    if len(ids) == 1:
                        probe('sparse', lang, [i], p, ids)
                probe('pair', lang, order, p, ids)
                tests.append((lang, order, p, ids))
        proc.stdin.write('pause\n')
        proc.stdin.flush()
        assert until(lambda: (n/'stopped').exists())
        proc.stdin.write('resume\n')
        proc.stdin.flush()
        assert until(ready)
        for args in tests:
            probe('restart', *args)
    return dict(binary=digest(binary), cases=results)


if __name__ == '__main__':
    report = exercise(*map(Path, sys.argv[1:3]))
    print(json.dumps(report, indent=2), flush=True)
    if '--baseline' not in sys.argv:
        cases = report['cases']
        assert all(c['actual'] is None for c in cases if c['want'] is None)
        assert all(c['actual'] in (None, c['want']) for c in cases)
        for lang in CASES:
            assert any(c['actual'] is not None for c in cases if c['lang'] == lang and c['phase'] == 'sparse')
        # The prior package had 26 correct positive trials out of 30, with
        # four wrong winners. Require at least that many correct results too.
        assert sum(c['actual'] is not None for c in cases) >= 26
        for lang in CASES:
            for want in (0, 1):
                paired = [c for c in cases if c['lang'] == lang and c['phase'] == 'pair' and c['want'] == want]
                assert len(paired) == 2 and paired[0]['actual'] == paired[1]['actual']
        def phase(name):
            return [(c['actual'], c['status']) for c in cases if c['phase'] == name]
        assert phase('pair') == phase('restart')
