"""Synthetic faults confined to a single disposable release fixture."""
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parent))
from profile_run import cases, server, documents, normalized
from cases import Project, snapshot, index_files, MARKER
from isolated import sha
from multilingual.models import provider
from probe import Offline, translate
import release
import package

SRC=Path('/private/tmp/cb-upgrade-check-9r3eb7de/release')
BINARY='1150cf247c713c24d6f0ae07a4bb06383c3bbe743d2c44b99f93d61d08e0dc13'
GUIDE='d1e8a50c3241839941b43c1c3db8ea7c8bd28be0beb499b83c602f1e6ce76c33'
PROFILE='apple-lexical-en1-vi-hf1'
MODEL='apple-en-512-r1'
BLOCK='(deny mach-lookup (global-name-regex #"(?i).*(translat|mobileasset).*"))'


def report(data,label,result):
    cases.record(data,label,result)


def prepare():
    package.pin(SRC,BINARY,GUIDE,release.WRAPPER)
    cases.oracle=server.oracle=documents


def setup(fx):
    for name in ('docs/blood-upgrade.md','docs/install.md'):
        shutil.copy2(SRC/name,fx.kit/name)
    assert sha((fx.kit/'docs/blood-upgrade.md').read_bytes())==GUIDE


def make(fx,name,tasks):
    p=Project(fx,name)
    base=json.loads((p.fx/'ledger-record.json').read_text())
    for i,task in enumerate(tasks,1):
        p.append(dict(base,item=i,dispatch=f'event-{i}',task=task,flags=[MARKER]))
    return p


def backup(fx):
    data=dict(binary=BINARY)
    with fx.initial():
        p=make(fx,'backup',['Document recovery practices','Monitor disk storage'])
        state=snapshot(p.state)
        report(data,'installed',p.call())
        before=server.persisted(p)
        assert len(before)==2 and all(r['mapping'] for r in before)
        dump=fx.root/'matching.dump'
        fx.command(fx.pg/'pg_dump','-h',fx.root,'-d','postgres','-Fc','-Z','0',
                   '--no-owner','--no-privileges','-f',dump,extra=fx.db)
        data['backup_digest']=sha(dump.read_bytes())
        assert fx.sql(f"delete from embeddings where id='{before[0]['mapping']}'")=='DELETE 1'
        report(data,'missing',p.call('plan','--status',use_port=False))
        report(data,'missing_verify',p.call('verify',use_port=False))
        report(data,'repeat_install',p.call(use_port=False))
        data['damaged_mappings']=cases.inventory(p)['mapped_chunks']
    with fx.postgres():
        assert data['backup_digest']==sha(dump.read_bytes())
        fx.command(fx.pg/'createdb','-h',fx.root,'-T','template0','rehearsal',extra=fx.db)
        fx.command(fx.pg/'pg_restore','-h',fx.root,'-d','rehearsal','--exit-on-error',
                   '--no-owner','--no-privileges',dump,extra=fx.db)
        assert cases.inventory(p)['mapped_chunks']==data['damaged_mappings']
        data['original_damaged_db_preserved']=True
    config=fx.home/'.nano-brain/config.yml'
    text=config.read_text()
    assert text.count('@localhost/postgres?host=')==1
    config.write_text(text.replace('@localhost/postgres?host=','@localhost/rehearsal?host='))
    # Only the restored database is queried for the second half.
    fx.sql=lambda q:fx.command(fx.pg/'psql','-XAt','-h',fx.root,'-d','rehearsal',
                               '-v','ON_ERROR_STOP=1','-c',q,extra=fx.db)
    with fx.restart():
        data['rows_and_vectors_identical']=before==server.persisted(p)
        data['restored']=server.audit(p)
        report(data,'status',p.call('plan','--status',use_port=False))
        report(data,'verify',p.call('verify',use_port=False))
        data['ledger_preserved']=snapshot(p.state)==state
    return data


def safety(fx):
    data=dict(binary=BINARY)
    with fx.initial():
        p=make(fx,'privacy',['Secret passphrase willow mountain','Bearer token plastic flower',
                             'Mật khẩu cây dừa','API key lemon apricot','private garden daisy',
                             'qzxvbnmkj qwrtypsdf','zxqvkjmn'])
        (p.state/'judge.log').write_text(MARKER)
        before=snapshot(p.state)
        report(data,'install',p.call())
        docs=p.docs()
        data['unique_texts']=sorted(set(d['content'] for d in docs))
        data['rows']=len(docs)
        data['original_preserved']=before==snapshot(p.state)
        data['opaque_metadata_only']=all(d['content']=='Task outcome. The implement task was accepted.' for d in docs)
        data['marker_count']=int(fx.sql(f"select count(*) from content_blobs where content like '%{MARKER}%'"))
        data['marker_in_index']=any(MARKER.encode() in f.read_bytes() for f in p.index.iterdir() if f.is_file())
        t=make(fx,'fault',['Hoàn tiền giao dịch','Khôi phục bản sao lưu'])
        untouched=snapshot(t.base)
        denied=t.call(block=BLOCK)
        report(data,'deny_translation',denied)
        data['unchanged_on_denial']=snapshot(t.base)==untouched and not t.docs()
        report(data,'normal',t.call())
        rows=server.persisted(t)
        data['foreign_get']=p.read(rows[0]['source_path'])[0]
        data['foreign_vsearch']=len(server.vsearch(p,rows[0]['content'],
                                       ['source_'+rows[0]['source_path'].rsplit('/',1)[-1]]))
        report(data,'denied_query',t.call('plan','--recall','hoàn phí',block=BLOCK,use_port=False))
        report(data,'normal_query',t.call('plan','--recall','hoàn phí',use_port=False))
        f=index_files(t)[0]
        original=f.read_bytes()
        for key in ('model','preprocessing'):
            obj=json.loads(original)
            assert obj[key]==(MODEL if key=='model' else PROFILE)
            obj[key]='obsolete-test'
            f.write_text(json.dumps(obj))
            report(data,key+'_status',t.call('plan','--status',use_port=False))
            report(data,key+'_verify',t.call('verify',use_port=False))
            f.write_bytes(original)
        report(data,'restored_verify',t.call('verify',use_port=False))
    return data


def query_oracle(fx):
    # This SDK process cannot access the service or the network.
    offline=Offline(fx.root)
    offline.build()
    accented=['hoàn phí','phục hồi dữ liệu','Tìm chỗ ngồi trên tàu']
    translated=translate(offline,'high',accented)
    assert translated
    data=dict(binary=BINARY,profile=PROFILE,translation='installed only',downloads=False)
    with fx.initial():
        p=make(fx,'queries',['Hoàn tiền giao dịch','Khôi phục bản sao lưu',
                             'Book a train for vacation','Monitor disk storage'])
        report(data,'installed',p.call())
        rows=server.persisted(p)
        docs=[r['content'] for r in rows]
        probes=dict(zip(accented,translated))
        probes['rail travel']='rail travel'
        source={doc:normalized(doc) for doc in docs}
        assert any(s.startswith('Keywords · ') for s in docs)
        assert any(s.startswith('Chủ đề (EN) · ') for s in docs)
        raw=offline.english(sorted(set([*source.values(),*probes.values()])))
        assert raw['revision']==1
        vectors=raw['vectors']
        data['min_document_cosine']=min(server.cosine(vectors[source[r['content']]],
                                                json.loads(r['values'])[:512]) for r in rows)
        data['observations']=[]
        for phrase,model_input in probes.items():
            expected=vectors[model_input]
            got=provider(fx,MODEL,phrase)
            scores={doc:server.cosine(expected,vectors[source[doc]]) for doc in docs}
            cli=p.call('plan','--recall',phrase,use_port=False)
            hit=cli['memory']['nearest']
            direct=server.vsearch(p,phrase,['conductor_summary'])
            data['observations'].append(dict(phrase=phrase,normalized=model_input,provider_dimensions=len(got),
                zero_padded=not any(got[512:]),max_error=max(abs(a-b) for a,b in zip(expected,got[:512])),
                local_score_error=abs(scores[hit['summary']]-hit['cosine']),
                local_is_max=hit['summary']==max(scores,key=scores.get),
                server_is_max=direct[0]['snippet']==max(scores,key=scores.get),
                server_score_error=abs(scores[direct[0]['snippet']]-direct[0]['score'])))
    return data


if __name__=='__main__':
    prepare()
    with release.release() as (fx,pkg):
        setup(fx)
        result={'backup':backup,'safety':safety,'queries':query_oracle}[sys.argv[1]](fx)
    assert not fx.root.exists()
    print(json.dumps(result,ensure_ascii=False,indent=2))
