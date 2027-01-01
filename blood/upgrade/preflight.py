"""Exercise late checkpoint damage and supported v1 to v2 refresh on copies."""
import sys,json,hashlib,os
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent.resolve()))
from run import Trial,row,snapshot,digest
from controls import proof
from retrieval import raw
from restore import refresh_code

def exercise(n,kit,pg,old,baseline):
    t=Trial(n,kit/'libexec/conductor-memory',package=kit,historical=False)
    results=[]
    for position in range(3):
        target=t.tmp/str(position)
        t.git('init','-q',target)
        ws=hashlib.sha256(os.fsencode(target)).hexdigest()
        fx=kit/'tests/fixtures'
        inp=['--policy-dir',fx/'policy','--omp-config',fx/'omp.yml']
        mark=target/'.conductor-orca'
        index=mark/'.blood-index'
        def call(k,op,*args,**kw):return t.call(k/'bin/conductor-install',op,'--target',target,*args,**kw)
        def server():
            return {x['source_path'].split('/')[-1]:hashlib.sha256((x['document_id']+'\n'+x['snippet']).encode()).hexdigest()
                    for x in raw(t,ws,'information')}
        assert call(old,'install',*inp)['verdict']=='installed'
        state=mark/'state'
        state.mkdir(mode=0o700)
        ledger=state/'orca-ledger.jsonl'
        paths=[]
        for i,task in enumerate(['Repair beach umbrellas','Transport fresh vegetables','Prepare classroom materials']):
            with ledger.open('a') as f:f.write(json.dumps(dict(row(90+i),task=task))+'\n')
            assert call(old,'install',*inp)['memory']['embedded']==i+1
            path,=set(index.glob('?'*64))-set(paths)
            paths.append(path)
        original=snapshot(state)
        assert call(old,'uninstall')['verdict']=='uninstalled'
        damaged=paths[position]
        saved=damaged.read_bytes()
        damaged.write_text(json.dumps(dict(json.loads(saved),digest='0'*64)))
        before=snapshot(target)
        hashes=server()
        counts=proof(t,n,target,pg)
        assert len(hashes)==3 and counts[:3]==[3,0,3]
        assert call(kit,'plan',*inp,readonly=True,code=2)['verdict']=='refused'
        assert before==snapshot(target) and hashes==server()
        assert call(kit,'install',*inp,code=2)['verdict']=='refused'
        after=server()
        mutations=sum(before[str(f.relative_to(target))][1]!=digest(f) for f in paths)
        changed=sum(after.get(k)!=v for k,v in hashes.items())
        result=dict(position=position+1,plan=2,install=2,local_changes=mutations,server_changes=changed,
                    before=hashes,after=after,counts_before=counts,counts_after=proof(t,n,target,pg),
                    files_preserved=before==snapshot(target))
        assert snapshot(state)==original
        if baseline:
            assert changed==mutations==position,result
        else:
            assert not mutations and not changed and before==snapshot(target) and result['counts_after']==counts
            damaged.write_bytes(saved)
            r=call(kit,'install',*inp)
            assert r['memory']['embedded']==3 and set(server())==set(hashes)
            assert call(kit,'verify')['verdict']=='pass' and snapshot(state)==original
            result['restored']=proof(t,n,target,pg)
            # A typed change sorts ahead of all ledger rows. A missing
            # checkpoint proof later in the batch must block the worker too.
            doc=state/'documents.jsonl'
            doc.write_text(json.dumps(dict(kind='document',topic='storage',fact='policy',approved=True))+'\n')
            saved=damaged.read_bytes()
            damaged.write_text(json.dumps(dict(json.loads(saved),digest='f'*64)))
            stable=snapshot(target)
            same=server()
            worker=refresh_code(t,kit,target)
            assert worker.returncode==3 and not worker.stdout
            assert snapshot(target)==stable and server()==same and proof(t,n,target,pg)==result['restored']
            damaged.write_bytes(saved)
            assert refresh_code(t,kit,target).returncode==0 and call(kit,'verify')['verdict']=='pass'
            result['worker']=[3,0]
        results.append(result)
    return dict(binary=digest(kit/'libexec/conductor-memory'),prior=digest(old/'libexec/conductor-memory'),cases=results)

if __name__=='__main__':
    print(json.dumps(exercise(*map(Path,sys.argv[1:5]),sys.argv[5:]==['--baseline']),indent=2))
