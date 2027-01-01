"""Refresh a retained project-local index across a synthetic data-preserving uninstall."""
from pathlib import Path
import json,hashlib,os,sys,time
sys.path.insert(0,str(Path(__file__).resolve().parent))
from run import Trial,row,digest,snapshot
from retrieval import raw
from controls import proof

def exercise(n,current,old):
    t=Trial(n,current/'native-bin/conductor-install',package=current,historical=False)
    target=t.tmp/'refresh'
    t.git('init','-q',target)
    mark=target/'.conductor-orca'
    ws=hashlib.sha256(os.fsencode(target)).hexdigest()
    fx=current/'tests/fixtures'
    inp=['--policy-dir',fx/'policy','--omp-config',fx/'omp.yml']
    def act(kit,command,*args,**kw):
        return t.call(kit/'bin/conductor-install',command,'--target',target,*args,**kw)
    assert act(old,'install',*inp)['verdict']=='installed'
    state=mark/'state'
    state.mkdir(mode=0o700)
    ledger=state/'orca-ledger.jsonl'
    # Synthetic history is built without launching the detached updater.
    items=[dict(row(30+i),task=title,dispatch=f'ctx_{i}',role='review') for i,title in enumerate(
        ['Inspect lifeboat equipment','Mở lớp học làm gốm','Build a new wooden bridge'])]
    ledger.write_text(''.join(json.dumps(item)+'\n' for item in items))
    before=snapshot(state)
    prior=act(old,'install',*inp)
    assert prior['memory']['embedded']==3
    originals={hit['source_path'] for hit in raw(t,ws,'learning')}
    assert act(old,'uninstall')['verdict']=='uninstalled' and snapshot(state)==before
    index=mark/'.blood-index'
    old_ids={p.name:digest(p) for p in index.glob('?'*64)}
    assert len(old_ids)==3
    preview=act(current,'plan',*inp,readonly=True)
    assert preview['memory']['pending']==3 and preview['memory']['nearest'] is None
    assert {p.name:digest(p) for p in index.glob('?'*64)}==old_ids
    new=act(current,'install',*inp)['memory']
    assert new['preprocessing']=='apple-lexical-en1-vi-hf2'
    assert new['embedded']==new['new_vectors']==3 and new['server_embedded']==3
    assert {digest(p) for p in index.glob('.prior-*')}==set(old_ids.values())
    assert {p.name for p in index.glob('?'*64)}==set(old_ids)
    assert originals=={hit['source_path'] for hit in raw(t,ws,'learning')}
    after=act(current,'install',*inp)
    assert after['memory']['new_vectors']==after['memory']['new_documents']==0
    assert act(current,'verify')['verdict']=='pass' and snapshot(state)==before
    counts=proof(t,n,target)
    assert counts[:3]==[3,0,3]
    return dict(old=digest(old/'libexec/conductor-memory'),new=digest(current/'libexec/conductor-memory'),
        rows=3,source_paths_preserved=True,private_prior_vectors=3,state_unchanged=True,
        preview_pending=3,memory=new,server_counts=counts,repeat_writes=0,verify=0)

if __name__=='__main__':
    print(json.dumps(exercise(Path(sys.argv[1]),Path(sys.argv[2]),Path(sys.argv[4])),indent=2))
