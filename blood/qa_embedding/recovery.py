"""Real SIGKILL and replacement tests. Separate root, PostgreSQL, provider and NanoBrain."""
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from cases import (FRAMEWORK_BLOCK, Project, index_files, inventory, lines, record,
                   search, snapshot, typed_rows)
from release import release
from server import audit


def publication(fx, pkg):
    data={'binary':pkg['native-bin/conductor-install']}
    def save(k,v):
        return record(data,k,v)
    with fx.initial():
        for mode in ('temp','published'):
            project=Project(fx,mode)
            base=json.loads((project.fx/'ledger-record.json').read_text())
            batch=[dict(base,schema_version=1,dispatch=f'record-{i}',item=i,
                        run_id=f'1881c001-0000-4000-8000-{i:012d}') for i in range(12)]
            lines(project.ledger,batch)
            before=snapshot(project.state)
            save(mode+'_kill',project.call(interrupt=mode))
            save(mode+'_partial',dict(**inventory(project),
                state_preserved=before==snapshot(project.state),
                original_link=(project.base/'toolkit').resolve()==fx.old,
                temp_files=len(list(project.index.glob('.vector-*'))),
                hardlinks=sum(f.stat().st_nlink>1 for f in index_files(project))))
            save(mode+'_status',project.call('plan','--status',use_port=False))
            save(mode+'_retry',project.call())
            save(mode+'_recovered',audit(project))
            save(mode+'_repeat',project.call())
            save(mode+'_verify',project.call('verify',use_port=False))
            save(mode+'_leftovers',len(list(project.index.glob('.vector-*'))))
            assert before==snapshot(project.state)
        t=Project(fx,'edits')
        rows=typed_rows(t)
        save('install',t.call())
        docs=t.docs()
        before=snapshot(t.index)
        save('model_denied',t.call(block=FRAMEWORK_BLOCK))
        assert before==snapshot(t.index) and t.docs()==docs
        index_files(t)[0].unlink()
        save('missing_status',t.call('plan','--status',use_port=False))
        save('missing_verify',t.call('verify',use_port=False))
        save('repair',t.call())
        assert before==snapshot(t.index) and t.docs()==docs
        lines(t.state/'outcomes.jsonl',rows[1:]+[dict(rows[0],fact='failed')])
        save('edit_status',t.call('plan','--status',use_port=False))
        save('edit_install',t.call())
        save('edit_audit',audit(t))
        save('edit_visible',dict(queries=search(t,'storage'),
            summaries=[d['content'] for d in t.docs() if 'storage' in d['content'].lower()]))
        save('repeat',t.call())
    return data


if __name__=='__main__':
    with release() as (fx,pkg):
        result=publication(fx,pkg)
    print(json.dumps(result,indent=2))
