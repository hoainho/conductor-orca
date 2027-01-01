"""Test retained project memory across removal of current native and prior Python origins."""
from helpers import main,Project,call,server,snapshot
from pending import observe
import json,shutil,sys
BASE='844e5a0427026e605097df9c1ef7f3b1f6049fee'


def run(fx):
    live={}
    results={}
    old=fx.root/'synthetic-main'
    fx.command('/usr/bin/git','clone','--no-local','--no-tags','--no-checkout','-q',fx.kit,old)
    fx.command('/usr/bin/git','checkout','-q','--detach',BASE,cwd=old)
    assert fx.command('/usr/bin/git','rev-parse','HEAD',cwd=old)==BASE
    with fx.initial():
        for name,src in [('main',old),('v9',fx.old),('fresh',None),('empty_main',old)]:
            p=Project(fx,'removal-'+name,old=False)
            policy=fx.root/('policy-'+name)
            fx.command('/usr/bin/git','clone','--no-local','--no-tags','-q',old,policy)
            policy=policy/'tests/fixtures/policy'
            profile=policy/'profiles/personal.json'
            config=json.loads(profile.read_text())
            config['repos']=[dict(name='fixture',orca_repo='id:fixture',tests={},nano_brain_workspace=p.ws)]
            profile.write_text(json.dumps(config))
            p.params[1]=policy
            title='Repair wooden furniture'
            def row(i):
                item=dict(json.loads((p.fx/'ledger-record.json').read_text()),
                      item=str(i),dispatch=f'qa-removal-{i}',task=title if i==1 else 'Grow vegetable seedlings')
                if src==old:
                    item.update(run_id='short-note',event_type='note',dispatch='')
                return item
            r=results[name]={}
            if src:
                previous=json.loads(fx.command(src/'bin/conductor-install','install','--target',p.path,
                    *p.params,cwd=p.path))
                assert previous['verdict']=='installed'
                if name!='empty_main':
                    p.append(row(1))
                r['install']=call(p,'install','--upgrade-from',src)
            else:
                assert p.call()['rc']==0
                p.append(row(1))
                r['automatic']=server.wait_for_rows(p,1,18)
                r['install']=call(p,'install')
            print(name,r['install']['rc'],file=sys.stderr,flush=True)
            if r['install']['rc']:
                continue
            pre=server.persisted(p)
            state=snapshot(p.state)
            idx=snapshot(p.index)
            receipt=p.base/'.blood-sources'
            srcbytes=receipt.read_bytes()
            archive=p.base/'.blood-v1'
            previous=snapshot(archive) if archive.exists() else None
            r['before_verify']=call(p,'verify',port=False)['rc']
            before_manifest=snapshot(p.base)['manifest.json']
            r['remove']=call(p,'uninstall',port=False)
            retired=list(p.base.glob('.blood-retired-*'))
            r['archives']=len(retired)
            r['archive_same']=previous==snapshot(retired[0]) if retired else previous is None
            if retired:
                after=snapshot(retired[0])
                r['additional_entries']=sorted(set(after)-set(previous))
                r['original_files_intact']=all(after.get(k)==v for k,v in previous.items())
                r['journal_is_old_live_manifest']=after.get('removed-manifest')==before_manifest
            r['retained']=state==snapshot(p.state) and idx==snapshot(p.index) and pre==server.persisted(p) and receipt.read_bytes()==srcbytes
            r['wrappers_removed']=not (p.base/'bin/context-pack').exists() and not (p.base/'manifest.json').exists()
            proof=p.base/'.blood-main-origin'
            r['has_origin']=proof.is_file()
            if name=='main' and proof.exists():
                moved=fx.root/'origin-preserved'
                proof.rename(moved)
                baseline=snapshot(p.base),server.persisted(p)
                r['missing_origin']=call(p,'install',*p.params)
                r['refusal_unchanged']=baseline==(snapshot(p.base),server.persisted(p))
                moved.rename(proof)
            r['reinstall']=call(p,'install',*p.params)
            if r['reinstall']['rc']:
                continue
            assert server.persisted(p)==pre
            if name=='empty_main':
                p.append(row(1))
                r['first']=server.wait_for_rows(p,1,15)
            first,=server.persisted(p)
            docs={'first':first}
            r['active']=observe(p,docs,title)
            initial=p.ledger.read_bytes()
            p.append(row(2))
            r['appended']=server.wait_for_rows(p,2,15)
            r['prefix']=p.ledger.read_bytes().startswith(initial)
            live[name]=p,docs
    with fx.restart():
        for name,(p,docs) in live.items():
            results[name]['restart']=observe(p,docs,title)
            results[name]['audit']=server.audit(p)
    return dict(origins=results)


if __name__=='__main__':
    main(run)
