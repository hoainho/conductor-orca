"""Queue isolation. Keep the private service down beyond all automatic retries."""
import json
from pathlib import Path
import socket
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cases import Project, index_files, inventory, record, validate_vectors
from isolated import private, sha


def exercise(lab, pkg):
    data = {}
    def save(key, value):
        return record(data, key, value)
    save('binary',pkg['native-bin/conductor-install'])
    with lab.running() as version:
        save('service',version)
        project = Project(lab,'two distinct tasks')
        template = json.loads((project.fx/'ledger-record.json').read_text())
        for i, (role, task) in enumerate([('implement', 'Pay a restaurant bill'),
                                          ('fix', 'Harvest fruit from orchard')], start=1):
            project.append(dict(template, item=i, dispatch=f'task-{i}', role=role,
                        run_id=f'1881c001-0000-4000-8000-{i:012d}', task=task))
        save('two_install',project.call())
        save('two_inventory',validate_vectors(project))
        vectors = [json.loads(f.read_text())['vector'] for f in index_files(project)]
        hits = {}
        for q in ('payment reimbursement','apple farming'):
            reply = project.call('plan','--recall',q,use_port=False)
            hit = reply['memory']['nearest']
            hits[q] = hit['source']
            save(q, reply)
        save('collision',dict(distinct_paths=len(set(d['source_path'] for d in project.docs())),
          distinct_vectors=len({sha(json.dumps(v).encode()) for v in vectors}),
          distinct_winners=len(set(hits.values()))))
        save('before',project.call('verify',use_port=False))
    with socket.socket() as guard:
        guard.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        guard.bind(('127.0.0.1',lab.port))
        project.append(dict(template,item=3,dispatch='task-3',outcome='failed'))
        start = time.monotonic()
        save('offline',project.call('verify',use_port=False))
        # Four bounded attempts plus retry delays. Keep the address reserved throughout.
        time.sleep(max(0, 17 - (time.monotonic()-start)))
    with lab.running():
        save('at_restart',dict(**inventory(project),ledger_rows=len(project.ledger.read_text().splitlines())))
        save('pending_status',project.call('plan','--status',use_port=False))
        save('pending_verify',project.call('verify',use_port=False))
        save('after_verify',inventory(project))
        save('repair',project.call(use_port=False))
        save('recovered_status',project.call('plan','--status',use_port=False))
        save('recovered_verify',project.call('verify',use_port=False))
        save('recovered',validate_vectors(project))
    return data


if __name__ == '__main__':
    with private(*map(Path,sys.argv[1:])) as (lab, package):
        result = exercise(lab,package)
    print(json.dumps(result,indent=2))
