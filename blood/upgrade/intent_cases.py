"""Synthetic query controls. No account, network service or live project dependencies."""
import hashlib,json,os,socket,sys,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from run import Trial,digest,row,snapshot
from retrieval import raw
from outage import restartable,until

GROUPS={
  'contrast':dict(titles=['Collect wild mushrooms','Do not collect ripe berries'],queries=[
      ('collect wild mushrooms, not ripe berries',1),('not ripe berries, but collect wild mushrooms',1),
      ('collect wild mushrooms instead of ripe berries',1),('collect wild mushrooms',1),
      ('do not collect ripe berries',2),('do not collect wild mushrooms',None),('collect rare stamps',None)]),
  'contrast2':dict(titles=['Tune a piano','Clean a fireplace'],queries=[
      ('clean a fireplace, not tune a piano',2),('not tune a piano but clean a fireplace',2),
      ('adjust piano strings',1),('chimney cleaning',2),('tune a car engine',None),('measure wind direction',None)]),
  'long':dict(titles=['Wash the windows','Do not wash the roof'],queries=[
      ('wash the windows in the morning before the afternoon meeting, not the roof',1),
      ('not the roof, wash the windows in the morning',1),('wash the windows, not the windows',None),
      ('wash the floor',None)]),
  'vi':dict(titles=['Sửa bánh xe đạp', 'Thay kính cửa sổ'],queries=[
      ('sửa bánh xe đạp, không phải cửa sổ',1),('thay kính cửa sổ',2),
      ('sửa bicycle wheel',1),('đặt bàn ăn tối',None)])}

def exercise(pg,kit,groups):
    binary=kit/'libexec/conductor-memory'
    results=[]
    with restartable(pg,binary) as (n,proc,ok):
        t=Trial(n,binary,package=kit)
        projects=[]
        def check(phase,name,order,p,ids):
            ws=hashlib.sha256(os.fsencode(p)).hexdigest()
            mark=p/'.conductor-orca'
            before=snapshot(p)
            for j,(q,want) in enumerate(groups[name]['queries']):
                start=time.monotonic()
                ranks=raw(t,ws,q)
                raw_ms=1000*(time.monotonic()-start)
                out=t.call(t.cmd,'plan','--target',p,'--recall',q,readonly=True)['memory']
                cli_ms=t.ms
                f=t.tmp/'test.json'
                f.write_text(json.dumps(dict(task=q),ensure_ascii=False))
                text=t.call(mark/'bin/context-pack','personal','local','--task',f,'--max-bytes','4096',
                            raw=True,readonly=True)
                cli=ids[out['nearest']['source']] if out['nearest'] else None
                pack=next((v for uri,v in ids.items() if uri in text),None)
                assert cli==pack and text.count('session://')==int(cli is not None)
                results.append(dict(group=name,phase=phase,order=order,index=j,want=want,cli=cli,pack=pack,
                                reason=out['recall_status'],raw_ms=raw_ms,cli_ms=cli_ms,pack_ms=t.ms,
                                raw=[[ids[x['source_path']],x['score']] for x in ranks]))
            assert snapshot(p)==before
        for name,case in groups.items():
            seq=list(range(1,len(case['titles'])+1))
            for order in [seq,seq[::-1]] if len(seq)>1 else [seq]:
                p=t.tmp/(name+'-'+str(order[0]))
                ws=hashlib.sha256(os.fsencode(p)).hexdigest()
                root=t.tmp/(p.name+'-policy')
                t.git('clone','--no-local','-q',t.main,root)
                policy=root/'tests/fixtures/policy'
                profile=policy/'profiles/personal.json'
                config=json.loads(profile.read_text())
                config['repos']=[dict(name='local',nano_brain_workspace=ws)]
                profile.write_text(json.dumps(config))
                t.git('init','-q',p)
                t.call(t.main/'bin/conductor-install','install','--target',p,'--policy-dir',policy,
                       '--omp-config',t.main/'tests/fixtures/omp.yml',native=False,offline=True)
                t.git('-C',t.main,'update-index','--force-write-index','--refresh')
                mark=p/'.conductor-orca'
                ids={}
                for i in order:
                    rec=dict(row(i),role='implement',task=case['titles'][i-1],dispatch=f'ctx_{i}',outcome='accepted')
                    if case.get('documents'):
                        (mark/'state').mkdir(mode=0o700,exist_ok=True)
                        with (mark/'state/documents.jsonl').open('a') as f:
                            f.write(json.dumps(case['titles'][i-1])+'\n')
                    elif not ids:t.call(mark/'bin/ledger-append','-',native=False,data=json.dumps(rec,ensure_ascii=False))
                    else:
                        with (mark/'state/orca-ledger.jsonl').open('a') as f:f.write(json.dumps(rec,ensure_ascii=False)+'\n')
                    state=snapshot(mark/'state')
                    assert t.call(t.cmd,'install','--upgrade-from',t.main,'--target',p)['memory']['embedded']==len(ids)+1
                    assert snapshot(mark/'state')==state
                    hit,=[x for x in raw(t,ws,'information') if x['source_path'] not in ids]
                    ids[hit['source_path']]=i
                projects.append((name,order,p,ids))
                check('initial',*projects[-1])
        proc.stdin.write('pause\n');proc.stdin.flush()
        assert until(lambda:(n/'stopped').exists())
        proc.stdin.write('resume\n');proc.stdin.flush()
        def live():
            with socket.socket() as sock:
                sock.settimeout(.3)
                return ok() and sock.connect_ex(('127.0.0.1',t.port))==0
        assert until(live)
        for case in projects:check('restart',*case)
    return dict(binary=digest(binary),results=results)

if __name__=='__main__':
    report=exercise(*map(Path,sys.argv[1:3]),GROUPS)
    print(json.dumps(report,indent=2),flush=True)
    if '--baseline' not in sys.argv:
        seen={}
        for c in report['results']:
            key=(c['group'],c['index'])
            assert c['cli']==seen.setdefault(key,c['cli'])
            assert c['cli'] in (None,c['want']),key
        assert all(seen['contrast',j]==1 for j in (0,1,2))
        assert all(seen['contrast2',j]==2 for j in (0,1))
