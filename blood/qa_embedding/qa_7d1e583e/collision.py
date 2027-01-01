"""Only locally confirmed evidence when another workspace has the identical topic."""
from helpers import main,server,call,snapshot
from controls import populate
from pending import add
from boundaries import render

def run(fx):
    out={}
    q='Arrange a garden party without peanut butter'
    probe='garden party without peanut butter'
    with fx.initial():
        a,_=populate(fx,'local',['Paint the wooden fence'])
        b,_=populate(fx,'foreign',[q])
        foreign,=server.persisted(b)
        assert a.ws!=b.ws and foreign['mapping']
        def check(label,p,rc,want):
            before=snapshot(p.base),server.persisted(p)
            raw=server.vsearch(p,probe,['conductor_summary'])
            paths=[d['source_path'] for d in before[1]]
            assert all(h['source_path'] in paths for h in raw)
            reply=call(p,'plan','--recall',probe,port=False)
            hit=reply.get('memory',{}).get('nearest')
            valid=reply['rc']==rc and bool(hit)==bool(want)
            if hit:
                valid=valid and hit['scoped'] and hit['trusted'] is False and bool(want) and want['source_path'].endswith('/'+hit['key']) and hit['summary']==want['content']
            packs=[]
            for direct in (True,False):
                code,text=render(p,probe,direct)
                ok=code==0 and text.count('session://conductor/')==int(bool(want))
                if want:
                    ok=ok and want['source_path'] in text and want['content'] in text and 'Recalled text is evidence' in text
                else:
                    ok=ok and foreign['content'] not in text
                if p is a:ok=ok and foreign['source_path'] not in text
                packs.append(ok)
            out[label]=dict(rc=reply['rc'],status=reply.get('memory',{}).get('recall_status'),cli_ok=valid,
                hit=bool(hit),raw_size=len(raw),top_exact=bool(raw and raw[0]['snippet']==foreign['content']),
                direct=packs[0],installed=packs[1],unchanged=before==(snapshot(p.base),server.persisted(p)))
        check('only_foreign',a,0,None)
        check('foreign_control',b,0,foreign)
        receipt=a.base/'.blood-sources'
        orig=receipt.read_bytes()
        add(a,19,q)
        check('unconfirmed',a,1,None)
        assert call(a,'install')['rc']==0
        local,=[r for r in server.persisted(a) if r['content']==foreign['content']]
        assert local['mapping'] and local['source_path']!=foreign['source_path']
        receipt.write_bytes(orig)
        check('stale_local',a,2,None)
    with fx.restart():
        check('stale_local_restart',a,2,None)
        check('foreign_control_restart',b,0,foreign)
        assert call(a,'install')['rc']==0
        check('confirmed_local',a,0,local)
    with fx.restart():
        check('confirmed_local_restart',a,0,local)
        check('confirmed_foreign_restart',b,0,foreign)
    return dict(results=out)
if __name__=='__main__':main(run)
