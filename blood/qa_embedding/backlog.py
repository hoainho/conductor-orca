"""Long outage beyond the detached retry budget. Only isolated synthetic data."""
import json
from pathlib import Path
import socket
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parent))
from release import release
from cases import Project, record, inventory, index_files, search
from server import audit, persisted, wait_for_rows, quality


def run(lab,pkg):
    data={'binary':pkg['native-bin/conductor-install']}
    def save(key,value):
        return record(data,key,value)
    with lab.initial():
        p=Project(lab,'long outage',old=False)
        save('fresh',p.call())
        row=json.loads((p.fx/'ledger-record.json').read_text())
        p.append(row)
        save('online',wait_for_rows(p,1))
        save('positive_keyword',search(p,'accepted'))
    with socket.socket() as guard:
        guard.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        guard.bind(('127.0.0.1',lab.port))
        p.append(dict(row,item=2,dispatch='long',outcome='failed'))
        start=time.monotonic()
        save('offline_verify',p.call('verify',use_port=False))
        # Longer than ten attempts of 3 x 800ms with backoff and 22.5s worker sleep.
        time.sleep(max(0,55-(time.monotonic()-start)))
        save('offline_counts',dict(seconds=round(time.monotonic()-start,2),
             rows=len(p.ledger.read_text().splitlines()), vectors=len(index_files(p))))
    with lab.restart():
        save('before_cli',wait_for_rows(p,2,5))
        save('status',p.call('plan','--status',use_port=False))
        save('verify',p.call('verify',use_port=False))
        save('after_checks',inventory(p))
        if not data['before_cli']['complete']:
            save('operator_retry',p.call(use_port=False))
        save('restored',audit(p))
        save('restored_verify',p.call('verify',use_port=False))
        # Simulate one missing database mapping, with the local vector and document intact.
        # No shared service or external DB can be addressed via lab.sql.
        mapping=persisted(p)[0]['mapping']
        assert lab.sql(f"delete from embeddings where id='{mapping}'")=='DELETE 1'
        save('missing_backend',inventory(p))
        save('missing_backend_status',p.call('plan','--status',use_port=False))
        save('missing_backend_verify',p.call('verify',use_port=False))
        save('missing_backend_reinstall',p.call(use_port=False))
        save('after_reinstall',inventory(p))
        extra=Project(lab,'holdout')
        for i,task in enumerate(['Diagnose noisy refrigerator fan','Book a train for vacation',
                                 'Check water purity'],1):
            extra.append(dict(row,dispatch=f'other-{i}',task=task,item=i))
        save('holdout_install',extra.call())
        save('holdout_audit',audit(extra))
        save('holdout',quality(extra,{'appliance repair':'refrigerator','rail travel':'train',
                                       'drinking quality':'water'}))
    return data


if __name__=='__main__':
    with release() as (lab,pkg):
        result=run(lab,pkg)
    print(json.dumps(result,indent=2))
