"""Eight versus nine rows. One deliberate fault per fresh, isolated workspace."""
import sys
from helpers import main,call,make,server,snapshot,index_files
from runner import sha

TITLES=['Restore a painting','Plant an olive grove','Bake a cherry pie','Tune an accordion',
        'Repair a mountain bicycle','Sew a raincoat','Read a business forecast','Translate a novel',
        'Practice competitive swimming']
QUERY='tune an accordion'


def observe(p):
    return {'recall':call(p,'plan','--recall',QUERY,port=False),
            'status':call(p,'plan','--status',port=False),'verify':call(p,'verify',port=False)}


def run(fx):
    data={}
    with fx.initial():
        for n,fault in ((8,'unselected'),(9,'unselected'),(9,'selected'),(9,'local')):
            name=f'{n}-{fault}'
            p=make(fx,name,TITLES[:n])
            assert p.call()['rc']==0
            rows=server.persisted(p)
            assert len(rows)==n
            selected,=[r for r in rows if 'accordion' in r['content']]
            other,=[r for r in rows if 'cherry' in r['content']]
            before=call(p,'plan','--recall',QUERY,port=False)
            winner=selected['source_path'].split('/')[-1]
            assert before['memory']['nearest']['key']==winner
            if fault=='local':
                key=other['source_path'].rsplit('/',1)[1]
                file=p.index/sha(('apple-en-512-r1\n'+p.ws+'\n'+key).encode())
                file.rename(fx.root/'retained-checkpoint')
            else:
                target=selected if fault=='selected' else other
                assert fx.sql(f"delete from embeddings where id='{target['mapping']}'")=='DELETE 1'
            local=snapshot(p.base)
            live=server.persisted(p)
            result=dict(before=before,expected_key=winner,local_count=len(index_files(p)),
                        server_count=sum(bool(r['mapping']) for r in live),**observe(p))
            result['unchanged']=snapshot(p.base)==local and live==server.persisted(p)
            data[name]=result
            print(name,result['recall']['rc'],result['status']['rc'],result['verify']['rc'],flush=True,file=sys.stderr)
    return data


if __name__=='__main__':
    main(run)
