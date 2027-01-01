"""Same isolated inputs for scoped backend and process-per-query retrieval."""
from pathlib import Path
import sys,json,hashlib,http.client,os
sys.path.insert(0,str(Path(__file__).resolve().parent))
from run import Trial,row,digest,snapshot
from controls import proof

def raw(t,ws,query,mode='vsearch'):
    conn=http.client.HTTPConnection('127.0.0.1',t.port,timeout=10)
    try:
        req=dict(workspace=ws,scope='workspace',query=query,tags=['conductor_summary'],max_results=5)
        conn.request('POST',f'/api/v1/{mode}',json.dumps(req),{'Content-Type':'application/json'})
        r=conn.getresponse()
        assert r.status==200,(mode,r.status)
        hits=json.loads(r.read())['results']
        assert all(x['workspace_hash']==ws and x['collection']=='conductor_summary' for x in hits)
        return hits
    finally:conn.close()

def exercise(t,n,lang,pairs,extra):
    project=t.tmp/'cases'/lang
    project.parent.mkdir(exist_ok=True)
    t.old_install(t.main,project)
    t.git('-C',t.main,'update-index','--force-write-index','--refresh')
    ws=hashlib.sha256(os.fsencode(project)).hexdigest()
    mark=project/'.conductor-orca'
    ledger=mark/'bin/ledger-append'
    def act(sub,*args,**kw):return t.call(t.cmd,sub,'--target',project,*args,**kw)
    order=list(reversed(range(len(pairs))))
    by_path={}
    summaries={}
    timing=[]
    for i in order:
        value=dict(row(100+i),dispatch=f'ctx_{i}',role='implement',task=pairs[i][0])
        if i==order[0]:
            t.call(ledger,'-',native=False,offline=True,data=json.dumps(value,ensure_ascii=False))
        else:
            # Rehearse adding a historical event without triggering the new async writer.
            with (mark/'state/orca-ledger.jsonl').open('a') as f:f.write(json.dumps(value,ensure_ascii=False)+'\n')
        before=snapshot(mark/'state')
        reply=act('install','--upgrade-from',t.main)
        timing.append(t.ms)
        assert reply['memory']['embedded']==len(by_path)+1
        assert snapshot(mark/'state')==before
        added=[x for x in raw(t,ws,'information') if x['source_path'] not in by_path]
        assert len(added)==1,added
        by_path[added[0]['source_path']]=i
        summaries[i]=added[0]['snippet']
    def probe(phrases):
        data=[]
        for i,q in enumerate(phrases):
            ranks=raw(t,ws,q)
            lexical=raw(t,ws,q,'search')
            report=act('plan','--recall',q,readonly=True,port=False)
            hit=report['memory']['nearest']
            result=by_path[hit['source']] if hit else None
            if hit:assert hit['summary']==summaries[result] and hit['trusted'] is False
            else:assert report['memory'].get('recall_status') in ('ambiguous','no_informative_match','unsupported')
            data.append(dict(expected=i,raw=[by_path[h['source_path']] for h in ranks],cli=result,
                   scores=[h['score'] for h in ranks],keyword=len(lexical),ms=t.ms))
        correct=lambda x:x['expected']==x['raw'][0]==x['cli'] and x['scores'][0]-x['scores'][1]>1e-6
        return dict(total=len(data),both_top1=sum(map(correct,data)),
            keyword_free=sum(correct(x) and not x['keyword'] for x in data),cases=data)
    result=dict(summaries=summaries,distinct=len(set(summaries.values())),postgres=proof(t,n,project),
        install_ms=timing,same_language=probe([x[1] for x in pairs]))
    if extra:result['cross_language']=probe([x[1] for x in extra])
    assert act('verify')['verdict']=='pass' and snapshot(mark/'state')==before
    return result

if __name__=='__main__':
    n=Path(sys.argv[1])
    trial=Trial(n,Path(sys.argv[2]))
    queries={
        'vi':[['Kiểm tra cánh quạt tua bin gió','Bảo trì rô to'],
              ['Xuất bản sách nấu món chay','Công thức không thịt'],
              ['Đặt lịch khám nha khoa','Kiểm tra răng'],
              ['Quan sát sao chổi qua kính thiên văn','Lớp thiên văn học']],
        'en':[['Inspect the wind turbine blades','rotor maintenance'],
              ['Publish a cookbook for vegetarians','meatless recipes'],
              ['Schedule a dental examination','check my teeth'],
              ['Observe a comet through a telescope','astronomy class']],
        'mix':[['Kiểm tra cánh quạt wind turbine','Bảo trì rotor'],
               ['Xuất bản cookbook cho người ăn chay','Công thức meatless'],
               ['Đặt lịch khám dental clinic','Kiểm tra teeth'],
               ['Quan sát sao chổi qua telescope','Lớp astronomy']],
        'review':[['Hoàn tiền giao dịch','hoàn phí'],['Khôi phục bản sao lưu','phục hồi dữ liệu']]
    }
    data=dict(binary=digest(Path(sys.argv[2])),corpus=hashlib.sha256(json.dumps(queries).encode()).hexdigest())
    for lang in queries:
        data[lang]=exercise(trial,n,lang,queries[lang],queries.get(dict(vi='en',en='vi').get(lang)))
        print(lang,data[lang]['distinct'],data[lang]['same_language']['both_top1'],file=sys.stderr,flush=True)
    print(json.dumps(data,ensure_ascii=False,indent=2))
