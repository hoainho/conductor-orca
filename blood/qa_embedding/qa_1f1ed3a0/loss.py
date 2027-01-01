"""Restore an independent duplicate at the canonical source path for every action."""
import shutil
from helpers import main,call,Project,make,server,index_files,snapshot

OMIT={'.blood-index','.blood-sources','orca-ledger.jsonl'}


def measure(p,rows,original):
    files=snapshot(p.base)
    live=server.persisted(p)
    return dict(ledger_lines=len(p.ledger.read_bytes().splitlines()) if p.ledger.exists() else None,
        has_index=p.index.exists(),vectors=len(index_files(p)),receipt=(p.base/'.blood-sources').exists(),
        server_documents=len(live),server_mappings=sum(bool(r['mapping']) for r in live),
        same_server_rows=live==rows,wrappers_manifest_preserved=all(files.get(k)==v for k,v in original.items()
         if k.startswith('bin/') or k in ('manifest.json','config.json','toolkit')))


def run(fx):
    data={}
    with fx.initial():
        empty=Project(fx,'empty',old=False)
        assert empty.call()['rc']==0
        data['empty']=dict(status=call(empty,'plan','--status',port=False),
            verify=call(empty,'verify',port=False),documents=len(empty.docs()))
        p=make(fx,'restored',['Tune a cello','Read a weather forecast'])
        assert p.call()['rc']==0
        rows=server.persisted(p)
        original=snapshot(p.base)
        assert len(rows)==2 and all(row['mapping'] for row in rows)
        data['populated']=measure(p,rows,original)
        assert data['populated']['receipt']
        archive=fx.root/'original-untouched'
        p.path.rename(archive)
        actions={'status':('plan','--status'),'verify':('verify',),'plan':('plan',),
                 'plain_install':('install',),'upgrade_retry':('install','--upgrade-from',fx.old)}
        for case,command in actions.items():
            # Only our own preserved synthetic Git tree is copied, at its original path.
            shutil.copytree(archive,p.path,symlinks=True,ignore=lambda path,names:OMIT.intersection(names))
            before=snapshot(p.base)
            record={'before':measure(p,rows,original)}
            assert record['before']['same_server_rows'] and record['before']['wrappers_manifest_preserved']
            assert not record['before']['receipt'] and not record['before']['has_index']
            assert record['before']['ledger_lines'] is None
            record['response']=call(p,*command,port=case not in ('status','verify'))
            record['after']=measure(p,rows,original)
            record['local_unchanged']=before==snapshot(p.base)
            if case.endswith(('install','retry')):
                record['retry']=call(p,*command)
                record['subsequent_status']=call(p,'plan','--status',port=False)
                record['subsequent_verify']=call(p,'verify',port=False)
                record['subsequent_recall']=call(p,'plan','--recall','tune a cello',port=False)
                record['final']=measure(p,rows,original)
            data[case]=record
            p.path.rename(fx.root/('preserved-'+case))
        shutil.copytree(archive,p.path,symlinks=True)
        assert snapshot(p.base)==original
        data['complete_restore']=dict(state=measure(p,rows,original),
            status=call(p,'plan','--status',port=False),verify=call(p,'verify',port=False),
            recall=call(p,'plan','--recall','tune a cello',port=False))
    return data


if __name__=='__main__':
    main(run)
