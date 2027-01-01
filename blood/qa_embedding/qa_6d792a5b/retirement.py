"""All Git membership changes are confined to test-created repositories under the private root."""
from helpers import main,call,server,snapshot
from pending import observe,add
from controls import populate
import json


def run(fx):
    data={}
    first='Water garden flowers'
    second='Replace the kitchen sink'
    with fx.initial():
        p,_=populate(fx,'branches',[first])
        orig,=server.persisted(p)
        docs={'original':orig}
        env=dict(fx.env,GIT_AUTHOR_NAME='Fixture',GIT_AUTHOR_EMAIL='test@example.invalid',
                 GIT_COMMITTER_NAME='Fixture',GIT_COMMITTER_EMAIL='test@example.invalid')
        def git(*args):
            fx.command('/usr/bin/git','-C',p.path,*args,env=env)
        git('commit','--allow-empty','-qm','synthetic project')
        link=fx.root/'temporary-linked'
        git('worktree','add','-q','--detach',link,'HEAD')
        add(p,27,second,link)
        data['active_install']=call(p,'install')
        linked,=[r for r in server.persisted(p) if r['source_path']!=orig['source_path']]
        docs['linked']=linked
        data['active']=observe(p,docs,second)
        base=snapshot(p.base),server.persisted(p)
        git('worktree','remove',link)
        data['retired']=observe(p,docs,second)
        data['retired_install']=call(p,'install')
        data['retired_unchanged']=base==(snapshot(p.base),server.persisted(p))
        git('init','-q',link)
        add(p,29,'Decorate chocolate cupcakes',link)
        data['reused']=call(p,'install')
        data['same_server']=server.persisted(p)==base[1]
        data['still_linked']=observe(p,docs,second)
        data['still_original']=observe(p,docs,first)
        data['foreign_omitted']=all('cupcake' not in r['content'] for r in server.persisted(p))
        lines=p.ledger.read_bytes().splitlines(keepends=True)
        saved=b''.join(lines)
        for action in ('changed','omitted'):
            edited=dict(json.loads(lines[1]),task='Track ocean currents')
            p.ledger.write_bytes(lines[0]+((json.dumps(edited)+'\n').encode() if action=='changed' else b'')+lines[2])
            initial=snapshot(p.base),server.persisted(p)
            data[action]=observe(p,docs,first)
            data[action]['install']=call(p,'install')['rc']
            data[action]['intact_after']=initial==(snapshot(p.base),server.persisted(p))
            p.ledger.write_bytes(saved)
    with fx.restart():
        data['recovered']=observe(p,docs,second)
        data['audit']=server.audit(p)
    return data


if __name__=='__main__':
    main(run)
