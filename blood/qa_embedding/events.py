"""Identity probes keep a legitimate new event separate from JSON reformat and replay."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cases import Project, inventory, record
from isolated import private


def events(lab, save):
    p = Project(lab,'format')
    base = json.loads((p.fx/'ledger-record.json').read_text())
    # Both records have the same outcome, different dispatch, item and task, no run_id.
    for i, task in enumerate(('Pay the restaurant bill', 'Khôi phục bản sao lưu'),1):
        p.append(dict(base,item=i,dispatch=f'old-{i}',task=task))
    raw = p.ledger.read_text()
    rows = [json.loads(line) for line in raw.splitlines()]
    assert not any('run_id' in row for row in rows)
    save('no_id_install',p.call())
    save('no_id_before',inventory(p))
    before = {d['source_path'] for d in p.docs()}
    reformatted = ''.join(json.dumps(dict(reversed(list(row.items()))), ensure_ascii=False)
                          + '\n' for row in rows)
    assert reformatted != raw and list(map(json.loads,reformatted.splitlines())) == rows
    p.ledger.write_text(reformatted)
    save('format_status',p.call('plan','--status',use_port=False))
    save('format_install',p.call())
    save('format_after',inventory(p))
    save('stable_paths',before == {d['source_path'] for d in p.docs()})
    with p.ledger.open('a') as f:
        f.write(raw.splitlines()[1] + '\n')
    save('replay_install',p.call())
    save('replay_after',inventory(p))
    # The old append gate accepts separate run and update event_type for one run.
    pair = Project(lab,'events')
    rid = '1881c001-0000-4000-8000-000000000111'
    for event in ('run','update'):
        pair.append(dict(base,run_id=rid,event_type=event,outcome='pending',
                         dispatch='old-events',task='Verify scheduled work'))
    assert len(pair.ledger.read_text().splitlines()) == 2
    save('event_install',pair.call())
    save('event_inventory',inventory(pair))
    save('event_repeat',pair.call())
    return p,pair


if __name__ == '__main__':
    data = {}
    with private(*map(Path,sys.argv[1:])) as (lab, package):
        data['binary'] = package['native-bin/conductor-install']
        with lab.running():
            data['columns'] = lab.sql("""select table_name,column_name,udt_name
                from information_schema.columns where table_schema='public' and
                table_name in ('embeddings','embedding_vectors','chunks','workspace_ids')
                and column_name in ('id','workspace_hash','workspace_id','short_id','chunk_id',
                                    'embedding','vector_id') order by 1,2""").splitlines()
            events(lab, lambda k,v: record(data,k,v))
    print(json.dumps(data,indent=2))
