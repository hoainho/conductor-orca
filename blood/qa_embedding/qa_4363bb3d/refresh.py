"""Real v9 append gate, v1 upgrade and retained-index v2 refresh on one private port."""
import json
from pathlib import Path
import shutil
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from targeted import BINARY,PROFILE,setup,prepare,release,make,report,snapshot,server,index_files
from runner import isolated,PRIOR,OLD,sha


def test(fx,damaged=False):
    out={'binary':BINARY,'prior':OLD}
    v2=fx.kit
    with fx.initial():
        p=make(fx,'project',['Repair damaged clocks','Inspect concrete foundations','Document the itinerary' if damaged else 'Sửa đồng hồ cũ'])
        oldrows=p.ledger.read_bytes()
        original=snapshot(p.state)
        assert len(oldrows.splitlines())==3
    prior=fx.root/'previous'
    fx.command('/usr/bin/git','clone','-q','--no-local','--no-checkout','--no-tags',fx.old,prior)
    fx.command('/usr/bin/git','checkout','-q','--detach',isolated.REV,cwd=prior)
    manifest=isolated.copy_package(PRIOR,prior)
    assert manifest['native-bin/conductor-install']==manifest['libexec/conductor-memory']==OLD
    assert manifest['bin/conductor-install']==release.WRAPPER
    for name in ('docs/blood-upgrade.md','docs/install.md'):
        shutil.copy2(PRIOR/name,prior/name)
    fx.kit=prior
    with fx.restart():
        report(out,'prior_install',p.call())
        assert out['prior_install']['memory']['preprocessing']=='apple-lexical-en1-vi-hf1'
        assert out['prior_install']['memory']['server_embedded']==3
        ids={x['source_path'] for x in server.persisted(p)}
        checkpoints={x.name:sha(x.read_bytes()) for x in index_files(p)}
        removed=json.loads(fx.command(prior/'bin/conductor-install','uninstall','--target',p.path,
                                      extra=fx.client,cwd=p.path))
        assert removed['verdict']=='uninstalled' and original==snapshot(p.state)
        assert checkpoints=={x.name:sha(x.read_bytes()) for x in index_files(p)}
    p.old=False
    fx.kit=v2
    with fx.restart():
        if damaged:
            baseline=server.persisted(p)
            idx=next((s.split('=')[1] for s in sys.argv if s.startswith('--record=')),None)
            if idx:
                term={'1':'clock','2':'foundation','3':'itinerary'}[idx]
                candidate,=[r for r in baseline if term in r['content']]
                key=candidate['source_path'].rsplit('/',1)[-1]
                file=p.index/sha(('apple-en-512-r1\n'+p.ws+'\n'+key).encode())
                out['damaged_row']=int(idx)
            else:
                file=index_files(p)[0]
            saved=file.read_bytes()
            value=json.loads(saved)
            assert value['preprocessing']=='apple-lexical-en1-vi-hf1'
            value['vector'][0]+=0.1
            file.write_text(json.dumps(value))
            altered=snapshot(p.index)
            report(out,'damaged_preview',p.call('plan'))
            out['preview_local_unchanged']=altered==snapshot(p.index)
            out['preview_server_unchanged']=baseline==server.persisted(p)
            report(out,'damaged_install',p.call())
            rows=server.persisted(p)
            out['after_refusal']=dict(
                unchanged_corrupt_file=json.loads(file.read_bytes())==value,
                doc_v2=sum('Keywords v2' in r['content'] for r in rows),
                server_mappings=sum(bool(r['mapping']) for r in rows),
                sources_same={r['source_path'] for r in rows}==ids,
                local_v2=sum(json.loads(x.read_bytes())['preprocessing']==PROFILE for x in index_files(p)),
                retained_files=len(list(p.index.glob('.prior-*'))))
            out['state_intact']=original==snapshot(p.state)
            out['index_intact']=altered==snapshot(p.index)
            out['server_intact']=baseline==server.persisted(p)
            file.write_bytes(saved)
            report(out,'restored',p.call())
            out['recovered_audit']=server.audit(p)
            report(out,'after_restore_verify',p.call('verify',use_port=False))
            return out
        original_index=snapshot(p.index)
        report(out,'plan',p.call('plan'))
        out['read_only']=original_index==snapshot(p.index) and original==snapshot(p.state)
        report(out,'upgrade',p.call())
        refreshed=server.persisted(p)
        out['same_source_paths']=ids=={x['source_path'] for x in refreshed}
        out['same_index_names']=set(checkpoints)=={x.name for x in index_files(p)}
        out['ledger_intact']=snapshot(p.state)==original
        out['v2_profiles']=all(json.loads(x.read_bytes())['preprocessing']==PROFILE for x in index_files(p))
        out['prior_retained']=sorted(checkpoints.values())==sorted(sha(x.read_bytes()) for x in p.index.glob('.prior-*') if x.stat().st_mode&0o077==0)
        out['refreshed']=server.audit(p)
        report(out,'repeat',p.call())
        report(out,'verify',p.call('verify',use_port=False))
        # Reformat then replay an existing event, no new identity.
        lines=[json.dumps(dict(reversed(list(json.loads(line).items()))),ensure_ascii=False)
               for line in oldrows.splitlines()]
        p.ledger.write_text('\n'.join(lines+[lines[-1]])+'\n')
        report(out,'dedup',p.call())
        out['dedup_paths']=ids=={x['source_path'] for x in server.persisted(p)}
        first=p.ledger.read_bytes()
        row=json.loads(oldrows.splitlines()[0])
        p.append(dict(row,item=99,dispatch='append-new-99',task='Repair damaged clocks'))
        out['append']=server.wait_for_rows(p,4,20)
        out['preserved_prefix']=p.ledger.read_bytes().startswith(first)
    with fx.restart():
        report(out,'final_verify',p.call('verify',use_port=False))
        out['final_audit']=server.audit(p)
        report(out,'tie',p.call('plan','--recall','repair damaged clocks',use_port=False))
    return out


if __name__=='__main__':
    prepare()
    with release.release() as (fx,pkg):
        setup(fx)
        data=test(fx,damaged="--damaged" in sys.argv)
    print(json.dumps(data,indent=2))
