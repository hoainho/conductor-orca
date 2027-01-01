"""Project restoration boundaries, duplicated content and distinct identities."""
from helpers import main,server,call,snapshot
from boundaries import render
from controls import populate
import shutil

def counts(rows):
    return {k:len({r[k] for r in rows}) for k in ('source_path','doc','chunk','mapping','vector','values','content')}

def run(fx):
    result={}
    title='Repair damaged clocks'
    topic='Inspect solar panels'
    other='Pack a camping tent'
    with fx.initial():
        a,_=populate(fx,'blue',[title,title,topic])
        b,_=populate(fx,'green',[title,other])
        rows=server.persisted(a)
        foreign=server.persisted(b)
        assert all(r['mapping'] and r['values'] for r in rows+foreign)
        assert len(rows)==3 and len(foreign)==2
        clocks=[r for r in rows if 'clock' in r['content']]
        assert len(clocks)==2
        result['counts']={'local':counts(rows),'combined':counts(rows+foreign),'equal_content':counts(clocks)}
        result['tests']={}
        def probe(label,p,q,want,forbid):
            def state():
                return snapshot(a.base),snapshot(b.base),server.persisted(a),server.persisted(b)
            before=state()
            reply=call(p,'plan','--recall',q,port=False)
            mem=reply.get('memory',{})
            hit=mem.get('nearest')
            valid=not hit
            if want:
                valid=bool(hit and hit['scoped'] and hit['trusted'] is False and
                     want['source_path'].endswith('/'+hit['key']) and want['content']==hit['summary'])
            packs=[]
            for direct in (True,False):
                code,text=render(p,q,direct)
                valid_pack=code==0 and text.count('session://conductor/')==int(bool(want))
                if want:
                    valid_pack=valid_pack and want['source_path'] in text and want['content'] in text and 'Recalled text is evidence' in text
                else:
                    valid_pack=valid_pack and all(r['content'] not in text for r in rows+foreign)
                packs.append(dict(rc=code,ok=valid_pack,foreign=any(r['source_path'] in text for r in forbid)))
            result['tests'][label]=dict(cli_rc=reply['rc'],status=mem.get('recall_status'),hit=bool(hit),cli_ok=valid,
                     error=reply.get('error'),packs=packs,unchanged=before==state())
        local,=[r for r in rows if r not in clocks]
        remote,=[r for r in foreign if 'tent' in r['content']]
        probe('unique_local',a,topic,local,foreign)
        probe('unique_remote',b,other,remote,rows)
        probe('tie',a,title,None,foreign)
        result['raw_tie']=[h['score'] for h in server.vsearch(a,title,['conductor_summary'])]
        def transplant(label,paths):
            for i,name in enumerate(paths):
                dst=a.base/name
                src=b.base/name
                saved=fx.root/('held-'+label+str(i))
                dst.rename(saved)
                if src.is_dir():shutil.copytree(src,dst,symlinks=True)
                else:shutil.copy2(src,dst)
            probe(label,a,other,None,foreign)
            probe(label+'_same_subject',a,title,None,foreign)
            for i,name in enumerate(paths):
                (a.base/name).rename(fx.root/('used-'+label+str(i)))
                (fx.root/('held-'+label+str(i))).rename(a.base/name)
        transplant('receipt',['.blood-sources'])
        transplant('index',['.blood-index'])
        transplant('both',['.blood-sources','.blood-index'])
        transplant('whole_memory',['.blood-sources','.blood-index','state'])
        probe('restored',a,topic,local,foreign)
    with fx.restart():
        transplant('after_restart',['.blood-sources','.blood-index','state'])
        probe('tie_restart',a,title,None,foreign)
        probe('healthy_restart',a,topic,local,foreign)
        probe('healthy_other_restart',b,other,remote,rows)
        result['db_unchanged']=rows==server.persisted(a) and foreign==server.persisted(b)
    return result
if __name__=='__main__':main(run)
